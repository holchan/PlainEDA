"""Resolve typed scenes and publish independently observed Capture materializations."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import replace as replaced
from pathlib import Path
from typing import Literal

from plaineda.capture.report import CaptureExtractionReport
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, dumps, sequence, table
from plaineda.core.source_encoding import filenames
from plaineda.core.source_graph import Resolved, SourceGraph, source
from plaineda.core.transactions import Publication, content_digest
from plaineda.native.capture.port import CapturePort, schematic_state
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.model import (
    PAGE_SCHEMA,
    SCHEMA,
    Page,
    Schematic,
    data,
    from_data,
    page_data,
    page_from_data,
    validate_definitions,
)
from plaineda.schematic.source import layout, page_source_data, source_data
from plaineda.symbol.engine import resolve_document, resolve_unit
from plaineda.symbol.engine import write_source as write_symbol_source
from plaineda.symbol.images import provider as asset_provider
from plaineda.symbol.images import publish as publish_image
from plaineda.symbol.model import (
    SCHEMA as SYMBOL_SCHEMA,
)
from plaineda.symbol.model import (
    UNIT_SCHEMA,
    Symbol,
    Unit,
    unit_data,
)


def resolve_symbol(graph: SourceGraph, relationship: Table, owner: Path) -> Symbol:
    document = graph.resolve_table(
        source(relationship),
        owner=graph.owner(relationship, owner),
        expected_schema=SYMBOL_SCHEMA,
        allow_compose=False,
    )
    return resolve_document(document, graph, owner)


def resolve_page(graph: SourceGraph, relationship: Table, owner: Path) -> Page:
    document = graph.resolve_table(
        source(relationship), owner=graph.owner(relationship, owner), expected_schema=PAGE_SCHEMA
    )
    definitions: dict[str, Symbol] = {}
    for item in sequence(document.get("symbols", ())):
        symbol = resolve_symbol(graph, table(item), owner)
        if symbol.id in definitions:
            raise PlainEDAError(
                "DUPLICATE_ID",
                "A Page cannot declare duplicate Symbol identities.",
                symbol.id,
            )
        definitions[symbol.id] = symbol
    for collection in ("instances", "connections"):
        rows: list[Table] = []
        for raw in sequence(document.get(collection, ())):
            row = table(raw)
            definition_source = row.require("definition")
            if isinstance(definition_source, Table):
                selected = graph.resolve_table(
                    source(definition_source), owner=graph.owner(definition_source, owner)
                )
                if collection == "instances" and selected.get("schema") == UNIT_SCHEMA:
                    local = resolve_unit(definition_source, graph, owner)
                    rows.append(row.with_field("definition", unit_data(local)))
                    continue
                symbol = resolve_symbol(graph, definition_source, graph.owner(row, owner))
                previous = definitions.get(symbol.id)
                if previous is not None and previous != symbol:
                    raise PlainEDAError(
                        "REFERENCE_AMBIGUOUS", "A Page selects conflicting Symbols.", symbol.id
                    )
                definitions[symbol.id] = symbol
                row = row.with_field("definition", symbol.id)
            rows.append(row)
        document = document.with_field(collection, tuple(rows))
    return page_from_data(
        document,
        asset_provider(graph, owner),
        symbols=tuple(definitions.values()),
    )


def load_page(path: Path, graph: SourceGraph | None = None) -> Resolved[Page]:
    graph = graph or SourceGraph()
    root = graph.resolve_table(path, expected_schema=PAGE_SCHEMA)
    value = resolve_page(graph, root, path.resolve())
    try:
        validate_definitions(value, value.symbols)
    except PlainEDAError as exc:
        raise PlainEDAError(
            exc.diagnostic.code,
            exc.diagnostic.message,
            f"{path}: {exc.diagnostic.location}",
            "Open the containing Schematic source, or declare definitions in this standalone Page.",
        ) from exc
    document = page_data(value)
    return Resolved(value, document, digest(document), graph.snapshot(), ())


def load(path: Path, graph: SourceGraph | None = None) -> Resolved[Schematic]:
    graph = graph or SourceGraph()
    path = path.resolve()
    root = graph.resolve_table(path, allow_compose=False)
    if root.get("schema") == PAGE_SCHEMA:
        page = resolve_page(graph, root, path)
        value = Schematic(page.id, page.name, (page,))
    elif root.get("schema") == SCHEMA:
        pages = tuple(
            resolve_page(graph, table(item), path) for item in sequence(root.require("pages"))
        )
        symbols = tuple(
            resolve_symbol(graph, table(item), path) for item in sequence(root.get("symbols", ()))
        )
        try:
            value = from_data(root, pages=pages, symbols=symbols)
        except PlainEDAError as exc:
            diagnostic = exc.diagnostic
            if not diagnostic.location.startswith(("scenes[", "schematic.defaults")):
                raise
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                f"{graph.owner(root, path)}: {diagnostic.location}",
                diagnostic.remedy,
                diagnostic.report_path,
            ) from exc
    else:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Select a Schematic or standalone Page.")
    compile_connectivity(value)
    document = data(value)
    return Resolved(value, document, digest(document), graph.snapshot(), ())


def _page_assets(page: Page, owner: Path, assets: Path) -> Page:
    def publish_unit(unit: Unit) -> Unit:
        return replaced(
            unit,
            views=tuple(
                replaced(
                    view,
                    images=tuple(publish_image(image, owner, assets) for image in view.images),
                )
                for view in unit.views
            ),
        )

    return replaced(
        page,
        instances=tuple(
            replaced(
                instance,
                definition=publish_unit(instance.definition),
            )
            if isinstance(instance.definition, Unit)
            else instance
            for instance in page.instances
        ),
        symbols=tuple(
            replaced(symbol, units=tuple(publish_unit(unit) for unit in symbol.units))
            for symbol in page.symbols
        ),
        images=tuple(publish_image(image, owner, assets) for image in page.images),
    )


def _require_valid_connection_interfaces(value: Schematic) -> None:
    from plaineda.schematic.model import ConnectionRole

    for page in value.pages:
        defs = {symbol.id: symbol for symbol in value.page_definitions(page)}
        for index, connection in enumerate(page.connections):
            if connection.role not in {
                ConnectionRole.GLOBAL,
                ConnectionRole.OFFPAGE,
                ConnectionRole.PORT,
            }:
                continue
            definition = defs[connection.definition]
            if len(definition.units[0].views[0].pins) != 1:
                raise PlainEDAError(
                    "CONNECTION_INTERFACE_UNSUPPORTED",
                    "An electrical connection Symbol must declare exactly one pin.",
                    f"{page.id}/connections[{index}]",
                )


def write_source(value: Schematic, path: Path) -> Path:
    """Use one inline Page for a small design; split Pages and private definitions otherwise."""
    _require_valid_connection_interfaces(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    storage = layout(path)
    assets = storage.child("assets")
    if len(value.pages) <= 1 and not value.symbols:
        pages = tuple(_page_assets(page, path, assets) for page in value.pages)
        path.write_text(
            dumps(source_data(replaced(value, pages=pages))), encoding="utf-8", newline="\n"
        )
        return path
    page_directory, symbol_directory = storage.child("pages"), storage.child("symbols")
    page_directory.mkdir(parents=True, exist_ok=True)
    if value.symbols:
        symbol_directory.mkdir(parents=True, exist_ok=True)
    symbol_paths: dict[str, str] = {}
    names = filenames(tuple((symbol.id, symbol.name) for symbol in value.symbols))
    for symbol in value.symbols:
        selected = symbol_directory / names[symbol.id]
        symbol_paths[symbol.id] = selected.relative_to(path.parent).as_posix()
        write_symbol_source(symbol, selected)
    page_refs: list[Table] = []
    names = filenames(tuple((page.id, page.name) for page in value.pages))
    for page in value.pages:
        page_path = page_directory / names[page.id]
        page = _page_assets(page, page_path, assets)
        document = page_source_data(page)
        page_path.write_text(dumps(document), encoding="utf-8", newline="\n")
        page_refs.append(
            Table(
                (
                    ("file", page_path.relative_to(path.parent).as_posix()),
                    ("id", page.id),
                    ("schema", PAGE_SCHEMA),
                )
            )
        )
    selected_symbols = tuple(
        Table((("file", symbol_paths[symbol.id]), ("id", symbol.id), ("schema", SYMBOL_SCHEMA)))
        for symbol in value.symbols
    )
    root = source_data(value).with_field("pages", tuple(page_refs))
    if selected_symbols:
        root = root.with_field("symbols", selected_symbols)
    path.write_text(dumps(root), encoding="utf-8", newline="\n")
    return path


def write_sources(value: Schematic, destination: Path) -> Path:
    """Create a dedicated package using the same source layout as standalone creation."""
    destination.mkdir(parents=True, exist_ok=False)
    return write_source(value, destination / "schematic.toml")


def extract(
    native: Path,
    destination: Path,
    state: Path,
    capture: CapturePort,
    *,
    replace: bool = False,
    keep_previous: bool = False,
    mode: Literal["normal", "debug"] = "normal",
    report_output: Path | None = None,
) -> Path:
    native = native.resolve()
    report = CaptureExtractionReport(
        report_output or CaptureExtractionReport.path_for(state),
        native,
        destination,
        "schematic",
        mode,
        replace=replace,
        keep_previous=keep_previous,
    )
    report.write()
    try:
        destination_before = content_digest(destination)
    except (OSError, PlainEDAError):
        destination_before = "unavailable"
    try:
        report.begin("capture_runtime_resolution")
        report.complete("capture_runtime_resolution")
        report.begin("native_input_validation")
        if native.suffix.lower() != ".dsn" or not native.is_file():
            raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an existing DSN.", str(native))
        input_digest = content_digest(native)
        report.complete("native_input_validation")
        with Publication(
            destination,
            state,
            replace=replace,
            inputs=((native, input_digest),),
            keep_previous=keep_previous,
        ) as publication:
            isolated = publication.directory / "observe"
            isolated.mkdir()
            copied = isolated / native.name
            shutil.copyfile(native, copied)
            report.begin("native_observation")
            observed = capture.observe_schematic(copied, isolated / "observation")
            value = observed.value
            report.value(
                "observed_counts",
                {
                    "pages": len(value.pages),
                    "symbol_definitions": len(value.definitions),
                    "instances": sum(len(page.instances) for page in value.pages),
                    "wires": sum(len(page.wires) for page in value.pages),
                    "connections": sum(len(page.connections) for page in value.pages),
                    "bus_entries": sum(len(page.bus_entries) for page in value.pages),
                },
            )
            report.complete("native_observation")
            report.begin("native_topology_verification")
            capture.verify_topology(value, observed)
            report.complete("native_topology_verification")
            report.begin("native_flat_verification")
            capture.verify_flat(value, copied, isolated / "flat")
            report.complete("native_flat_verification")
            report.begin("canonical_source_serialization")
            source = write_sources(value, publication.staged)
            report.complete("canonical_source_serialization")
            report.begin("canonical_source_validation")
            loaded = load(source)
            if schematic_state(loaded.value) != schematic_state(value):
                raise PlainEDAError(
                    "CANONICAL_ROUNDTRIP_MISMATCH", "Schematic source serialization changed state."
                )
            report.complete("canonical_source_validation")

            if mode == "debug":
                proof = publication.directory / "debug-proof"
                proof.mkdir()
                source_0 = publication.staged / "schematic.toml"
                generation_1 = proof / "generation-1.dsn"
                report.begin("generation_1_source_only_build_reopen")
                _build_native(
                    load(source_0),
                    generation_1,
                    proof / "generation-1-build",
                    capture,
                )
                report.complete("generation_1_source_only_build_reopen")

                report.begin("generation_1_independent_extract")
                schematic_1, source_1 = _extract_candidate(
                    generation_1,
                    proof / "generation-1-source",
                    proof / "generation-1-extract",
                    capture,
                )
                report.complete("generation_1_independent_extract")
                report.begin("generation_1_source_comparison")
                if schematic_state(schematic_1) != schematic_state(value):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_1_MISMATCH",
                        "Generation one extracted source differs from the original observation.",
                    )
                report.complete("generation_1_source_comparison")

                generation_2 = proof / "generation-2.dsn"
                report.begin("generation_2_source_only_build_reopen")
                _build_native(
                    load(source_1),
                    generation_2,
                    proof / "generation-2-build",
                    capture,
                )
                report.complete("generation_2_source_only_build_reopen")
                report.begin("generation_2_independent_extract")
                schematic_2, _ = _extract_candidate(
                    generation_2,
                    proof / "generation-2-source",
                    proof / "generation-2-extract",
                    capture,
                )
                report.complete("generation_2_independent_extract")
                report.begin("generation_2_source_comparison")
                if schematic_state(schematic_2) != schematic_state(schematic_1):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_2_MISMATCH",
                        "Generation two extracted source differs from generation one.",
                    )
                report.complete("generation_2_source_comparison")

            report.begin("input_integrity")
            input_after = _raw_file_sha256(native)
            if input_after != report.fields["input_sha256_before"]:
                raise PlainEDAError(
                    "INPUT_CHANGED", "The original DSN changed during extraction.", str(native)
                )
            report.complete("input_integrity")
            report.begin("canonical_source_publication")
            publication.commit(lambda candidate: load(candidate / "schematic.toml"))
            report.complete("canonical_source_publication")
        report.finish(
            input_after=_raw_file_sha256(native),
            destination_digest=content_digest(destination),
        )
    except BaseException as error:
        try:
            input_after = _raw_file_sha256(native)
        except OSError:
            input_after = "unavailable"
        try:
            destination_after = content_digest(destination)
        except (OSError, PlainEDAError):
            destination_after = "unavailable"
        report.fail(
            error,
            input_after=input_after,
            destination_before=destination_before,
            destination_after=destination_after,
        )
        if isinstance(error, PlainEDAError):
            diagnostic = error.diagnostic
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                diagnostic.location,
                diagnostic.remedy,
                str(report.path),
            ) from error
        raise
    return destination / "schematic.toml"


def _raw_file_sha256(path: Path) -> str:
    digest_value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest_value.update(chunk)
    return digest_value.hexdigest()


def build(
    artifact: Path,
    destination: Path,
    state: Path,
    capture: CapturePort,
    *,
    replace: bool = False,
    graph: SourceGraph | None = None,
) -> Path:
    resolved = load(artifact, graph)
    if destination.suffix.lower() != ".dsn":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Schematic build output must be a DSN.")
    with Publication(
        destination,
        state,
        replace=replace,
        inputs=resolved.snapshot.publication_inputs,
        input_guard=resolved.snapshot.verify_bindings,
    ) as publication:
        staging = publication.directory / "materialize"
        native = publication.directory / "design.dsn"
        _build_native(resolved, native, staging, capture)
        shutil.copyfile(native, publication.staged)
        publication.commit(lambda candidate: content_digest(candidate))
    return destination


def _build_native(
    resolved: Resolved[Schematic],
    destination: Path,
    staging: Path,
    capture: CapturePort,
) -> None:
    """Run the production plan, materialize, independent reopen and topology checks."""
    if destination.suffix.lower() != ".dsn":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Schematic build output must be a DSN.")
    staging.mkdir(parents=True, exist_ok=True)
    planned_xml, native = staging / "plan.xml", staging / "design.dsn"
    planned = capture.plan_schematic(resolved.value, planned_xml)
    if schematic_state(planned, expected=resolved.value) != schematic_state(resolved.value):
        raise PlainEDAError(
            "BUILD_PLAN_MISMATCH", "The native plan changed authored Schematic state."
        )
    capture.materialize_schematic(resolved.value, planned_xml, native, staging)
    observed = capture.observe_schematic(native, staging / "observer")
    capture.verify_topology(resolved.value, observed)
    capture.verify_flat(resolved.value, native, staging / "flat")
    if schematic_state(observed.value, expected=planned) != schematic_state(planned):
        raise PlainEDAError(
            "NATIVE_SEMANTIC_MISMATCH",
            "Reopened DSN differs from authored Schematic state.",
            str(native),
        )
    resolved.snapshot.verify()
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(native, destination)


def _extract_candidate(
    native: Path,
    destination: Path,
    staging: Path,
    capture: CapturePort,
) -> tuple[Schematic, Path]:
    """Observe native topology, serialize sources and validate their semantic fixed point."""
    staging.mkdir(parents=True, exist_ok=True)
    isolated = staging / "observe"
    isolated.mkdir()
    copied = isolated / native.name
    shutil.copyfile(native, copied)
    observed = capture.observe_schematic(copied, isolated / "observation")
    value = observed.value
    capture.verify_topology(value, observed)
    capture.verify_flat(value, copied, isolated / "flat")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_path = write_sources(value, destination)
    loaded = load(source_path)
    if schematic_state(loaded.value) != schematic_state(value):
        raise PlainEDAError(
            "CANONICAL_ROUNDTRIP_MISMATCH", "Schematic source serialization changed state."
        )
    return value, source_path
