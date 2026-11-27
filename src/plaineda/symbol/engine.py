"""Resolve declared Symbol sources and atomically publish verified native libraries."""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import replace as replaced
from pathlib import Path
from typing import Literal

from plaineda.capture.defaults import effective as effective_defaults
from plaineda.capture.defaults import sparse as sparse_defaults
from plaineda.capture.report import CaptureExtractionReport
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, dumps, sequence, table, text
from plaineda.core.source_encoding import filenames, omit
from plaineda.core.source_graph import File, Ref, Resolved, SourceGraph, source
from plaineda.core.transactions import Publication, content_digest
from plaineda.native.capture.port import CapturePort, symbol_state
from plaineda.symbol.contracts import COLLECTION
from plaineda.symbol.images import provider as asset_provider
from plaineda.symbol.images import publish as publish_image
from plaineda.symbol.model import (
    SCHEMA,
    UNIT_SCHEMA,
    Library,
    Symbol,
    Unit,
    data,
    from_data,
)
from plaineda.symbol.source import layout, representation_views, source_data, unit_source_data

COLLECTION_SCHEMA = COLLECTION.schema


def unit_documents(relationship: Table, graph: SourceGraph, owner: Path) -> tuple[Table, ...]:
    """Resolve explicitly declared representations; filenames never select a view."""
    context = graph.owner(relationship, owner)
    normal = graph.resolve_table(
        source(relationship.without("convert_file")), owner=context, expected_schema=UNIT_SCHEMA
    )
    convert_file = relationship.get("convert_file")
    if convert_file is None:
        return (normal,)
    if not isinstance(source(relationship.without("convert_file")), File | Ref):
        raise PlainEDAError("INVALID_UNIT", "convert_file requires a Unit file or ref.")
    alternate = graph.resolve_table(
        File(text(convert_file), text(normal.require("id")), UNIT_SCHEMA),
        owner=graph.field_owner(relationship, "convert_file", context),
    )
    return normal, alternate


def resolve_unit(relationship: Table, graph: SourceGraph, owner: Path) -> Unit:
    documents = unit_documents(relationship, graph, owner)
    views = tuple(
        representation_views(document, asset_provider(graph, graph.owner(document, owner)))
        for document in documents
    )
    normal = Unit(text(documents[0].require("id")), views[0])
    if len(views) == 1:
        return normal
    alternate = views[1]
    if len(normal.views) != 1 or len(alternate) != 1 or alternate[0].name != "convert":
        raise PlainEDAError(
            "INVALID_UNIT", "Declare one Normal source and a source with convert = true."
        )
    return Unit(normal.id, (normal.views[0], alternate[0]))


def resolve_document(root: Table, graph: SourceGraph, path: Path) -> Symbol:
    units = tuple(
        resolve_unit(table(item), graph, path) for item in sequence(root.require("units"))
    )
    return from_data(root, units=units)


def load(path: Path, graph: SourceGraph | None = None) -> Resolved[Symbol]:
    graph = graph or SourceGraph()
    path = path.resolve()
    root = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    value = resolve_document(root, graph, path)
    canonical = data(value)
    return Resolved(value, canonical, digest(canonical), graph.snapshot(), ())


def load_collection(path: Path, graph: SourceGraph | None = None) -> Resolved[Library]:
    graph = graph or SourceGraph()
    path = path.resolve()
    root = graph.resolve_table(path, allow_compose=False)
    if root.get("schema") == SCHEMA:
        symbol = load(path, graph)
        value = Library((symbol.value,))
        return Resolved(
            value, symbol.document, symbol.semantic_digest, symbol.snapshot, symbol.origins
        )
    if root.get("schema") != COLLECTION_SCHEMA or root.get("domain") != "symbol":
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected a Symbol or Symbol collection.")
    COLLECTION.check_fields(root)
    symbols: list[Symbol] = []
    for item in sequence(root.require("symbols")):
        document = graph.resolve_table(
            source(table(item)),
            owner=graph.owner(table(item), path),
            expected_schema=SCHEMA,
            allow_compose=False,
        )
        symbols.append(resolve_document(document, graph, path))
    value = Library(tuple(symbols), table(root.get("defaults", COLLECTION.default("defaults"))))
    # Fail before native planning when authored collection defaults select an
    # ambiguous or profile-unknown indexed slot.
    try:
        effective_defaults(value.defaults, "symbol")
    except PlainEDAError as exc:
        diagnostic = exc.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            f"{graph.owner(root, path)}: {diagnostic.location}",
            diagnostic.remedy,
            diagnostic.report_path,
        ) from exc
    identities = [(str(symbol.role), symbol.name) for symbol in value.symbols]
    if len(set(identities)) != len(identities):
        raise PlainEDAError("DUPLICATE_SYMBOL", "A collection cannot select a Symbol twice.")
    canonical = collection_data(value)
    return Resolved(value, canonical, digest(canonical), graph.snapshot(), ())


def collection_data(value: Library) -> Table:
    return Table(
        (
            ("defaults", value.defaults),
            ("domain", "symbol"),
            ("schema", COLLECTION_SCHEMA),
            ("symbols", tuple(data(symbol) for symbol in value.symbols)),
        )
    )


def semantic_state(value: Library, *, expected: Library | None = None) -> Table:
    # Native collection ordering is not semantic; Unit and pin mappings preserve their order.
    defaults = sparse_defaults(effective_defaults(value.defaults, "symbol"), "symbol")
    expected_symbols = (
        {(str(symbol.role), symbol.name): symbol for symbol in expected.symbols}
        if expected is not None
        else {}
    )
    return Table(
        (
            ("defaults", defaults),
            (
                "symbols",
                tuple(
                    symbol_state(
                        symbol,
                        expected=expected_symbols.get((str(symbol.role), symbol.name)),
                    )
                    for symbol in sorted(
                        value.symbols, key=lambda item: (str(item.role), item.name)
                    )
                ),
            ),
        )
    )


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "-", name).strip(".-")
    return cleaned[:80] or "symbol"


def write_source(value: Symbol, path: Path, assets: Path | None = None) -> None:
    split = len(value.units) > 1 or any(len(unit.views) > 1 for unit in value.units)
    storage = layout(path)
    assets = assets if assets is not None else storage.child("assets")
    unit_directory = storage.child("units")
    path.parent.mkdir(parents=True, exist_ok=True)
    names = filenames(
        tuple(
            (unit.id + ":" + view.name, unit.id + (".convert" if view.name == "convert" else ""))
            for unit in value.units
            for view in unit.views
        )
    )
    units = tuple(
        replaced(
            unit,
            views=tuple(
                replaced(
                    view,
                    images=tuple(
                        publish_image(
                            image,
                            unit_directory / names[unit.id + ":" + view.name] if split else path,
                            assets,
                        )
                        for image in view.images
                    ),
                )
                for view in unit.views
            ),
        )
        for unit in value.units
    )
    document = source_data(replaced(value, units=units))
    if split:
        unit_directory.mkdir(parents=True, exist_ok=True)
        references: list[Table] = []
        for unit in units:
            selected = unit_directory / names[unit.id + ":normal"]
            selected.write_text(dumps(unit_source_data(unit)), encoding="utf-8", newline="\n")
            relationship = Table(
                (
                    ("file", selected.relative_to(path.parent).as_posix()),
                    ("id", unit.id),
                    ("schema", UNIT_SCHEMA),
                )
            )
            if len(unit.views) > 1:
                alternate = unit_directory / names[unit.id + ":convert"]
                alternate.write_text(
                    dumps(unit_source_data(unit, convert=True)), encoding="utf-8", newline="\n"
                )
                relationship = relationship.with_field(
                    "convert_file", alternate.relative_to(path.parent).as_posix()
                )
            references.append(relationship)
        document = document.with_field("units", tuple(references))
    path.write_text(dumps(document), encoding="utf-8", newline="\n")


def write_collection(value: Library, path: Path) -> Path:
    """Write an owned collection with the same per-artifact layout as standalone sources."""
    identities = [(str(symbol.role), symbol.name) for symbol in value.symbols]
    if len(set(identities)) != len(identities):
        raise PlainEDAError("DUPLICATE_SYMBOL", "A collection cannot select a Symbol twice.")
    path.parent.mkdir(parents=True, exist_ok=True)
    sources = layout(path).child("symbols")
    names = filenames(
        tuple((f"{symbol.role}:{symbol.name}", symbol.name) for symbol in value.symbols)
    )
    references: list[Table] = []
    for symbol in value.symbols:
        selected = sources / names[f"{symbol.role}:{symbol.name}"]
        write_source(symbol, selected)
        references.append(
            Table((("file", selected.relative_to(path.parent).as_posix()), ("schema", SCHEMA)))
        )
    document = Table(
        (
            ("defaults", value.defaults),
            ("domain", "symbol"),
            ("schema", COLLECTION_SCHEMA),
            ("symbols", tuple(references)),
        )
    )
    path.write_text(dumps(omit(document, defaults=Table())), encoding="utf-8", newline="\n")
    return path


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
        "symbol",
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
        if native.suffix.lower() != ".olb" or not native.is_file():
            raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an existing OLB.", str(native))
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
            copy = isolated / "source.olb"
            shutil.copyfile(native, copy)
            report.begin("native_observation")
            library = capture.observe_symbols(copy, isolated / "observation")
            report.value(
                "observed_counts",
                {
                    "symbols": len(library.symbols),
                    "units": sum(len(symbol.units) for symbol in library.symbols),
                    "views": sum(
                        len(unit.views) for symbol in library.symbols for unit in symbol.units
                    ),
                    "pins": sum(
                        len(view.pins)
                        for symbol in library.symbols
                        for unit in symbol.units
                        for view in unit.views
                    ),
                    "graphics": sum(
                        len(view.graphics)
                        for symbol in library.symbols
                        for unit in symbol.units
                        for view in unit.views
                    ),
                    "labels": sum(
                        len(view.labels)
                        for symbol in library.symbols
                        for unit in symbol.units
                        for view in unit.views
                    ),
                },
            )
            report.complete("native_observation")
            publication.staged.mkdir()
            report.begin("canonical_source_serialization")
            write_collection(library, publication.staged / "collection.toml")
            report.complete("canonical_source_serialization")
            report.begin("canonical_source_validation")
            reconstructed = load_collection(publication.staged / "collection.toml")
            if semantic_state(reconstructed.value, expected=library) != semantic_state(library):
                raise PlainEDAError(
                    "CANONICAL_ROUNDTRIP_MISMATCH",
                    "Symbol source serialization changed semantic state.",
                )
            report.complete("canonical_source_validation")

            if mode == "debug":
                proof = publication.directory / "debug-proof"
                proof.mkdir()
                source_0 = publication.staged / "collection.toml"
                generation_1 = proof / "generation-1.olb"
                report.begin("generation_1_source_only_build_reopen")
                _build_native(
                    load_collection(source_0),
                    generation_1,
                    proof / "generation-1-build",
                    capture,
                )
                report.complete("generation_1_source_only_build_reopen")

                report.begin("generation_1_independent_extract")
                library_1, source_1 = _extract_candidate(
                    generation_1,
                    proof / "generation-1-source",
                    proof / "generation-1-extract",
                    capture,
                )
                report.complete("generation_1_independent_extract")
                report.begin("generation_1_source_comparison")
                if semantic_state(library_1, expected=library) != semantic_state(library):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_1_MISMATCH",
                        "Generation one extracted source differs from the original observation.",
                    )
                report.complete("generation_1_source_comparison")

                generation_2 = proof / "generation-2.olb"
                report.begin("generation_2_source_only_build_reopen")
                _build_native(
                    load_collection(source_1),
                    generation_2,
                    proof / "generation-2-build",
                    capture,
                )
                report.complete("generation_2_source_only_build_reopen")
                report.begin("generation_2_independent_extract")
                library_2, _ = _extract_candidate(
                    generation_2,
                    proof / "generation-2-source",
                    proof / "generation-2-extract",
                    capture,
                )
                report.complete("generation_2_independent_extract")
                report.begin("generation_2_source_comparison")
                if semantic_state(library_2, expected=library_1) != semantic_state(library_1):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_2_MISMATCH",
                        "Generation two extracted source differs from generation one.",
                    )
                report.complete("generation_2_source_comparison")

            report.begin("input_integrity")
            input_after = _raw_file_sha256(native)
            if input_after != report.fields["input_sha256_before"]:
                raise PlainEDAError(
                    "INPUT_CHANGED", "The original OLB changed during extraction.", str(native)
                )
            report.complete("input_integrity")
            report.begin("canonical_source_publication")
            publication.commit(lambda candidate: load_collection(candidate / "collection.toml"))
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
    return destination / "collection.toml"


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
    resolved = load_collection(artifact, graph)
    if destination.suffix.lower() != ".olb":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Symbol build output must be an .olb file.")
    with Publication(
        destination,
        state,
        replace=replace,
        inputs=resolved.snapshot.publication_inputs,
        input_guard=resolved.snapshot.verify_bindings,
    ) as publication:
        staging = publication.directory / "materialize"
        native = publication.directory / "library.olb"
        _build_native(resolved, native, staging, capture)
        shutil.copyfile(native, publication.staged)
        publication.commit(lambda candidate: content_digest(candidate))
    return destination


def _build_native(
    resolved: Resolved[Library],
    destination: Path,
    staging: Path,
    capture: CapturePort,
) -> None:
    """Run the production plan, materialize, independent reopen and semantic compare."""
    if destination.suffix.lower() != ".olb":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Symbol build output must be an .olb file.")
    staging.mkdir(parents=True, exist_ok=True)
    planned_xml = staging / "input.xml"
    native = staging / "library.olb"
    planned = capture.plan_symbols(resolved.value, planned_xml)
    planned_state = semantic_state(planned, expected=resolved.value)
    if planned_state != semantic_state(resolved.value):
        raise PlainEDAError("BUILD_PLAN_MISMATCH", "The native plan changed Symbol state.")
    capture.materialize_symbols(resolved.value, planned_xml, native, staging)
    observed = capture.observe_symbols(native, staging / "observer")
    if planned_state != semantic_state(observed, expected=resolved.value):
        raise PlainEDAError(
            "NATIVE_SEMANTIC_MISMATCH",
            "Reopened OLB differs from resolved Symbol semantics.",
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
) -> tuple[Library, Path]:
    """Observe a native generation and write/validate its canonical source package."""
    staging.mkdir(parents=True, exist_ok=True)
    isolated = staging / "observe"
    isolated.mkdir()
    copied = isolated / "source.olb"
    shutil.copyfile(native, copied)
    library = capture.observe_symbols(copied, isolated / "observation")
    destination.mkdir(parents=True, exist_ok=True)
    source_path = write_collection(library, destination / "collection.toml")
    reconstructed = load_collection(source_path).value
    if semantic_state(reconstructed, expected=library) != semantic_state(library):
        raise PlainEDAError(
            "CANONICAL_ROUNDTRIP_MISMATCH", "Symbol source serialization changed semantic state."
        )
    return library, source_path
