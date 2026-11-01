"""Resolve typed scenes and publish independently observed Capture materializations."""

from __future__ import annotations

import shutil
from dataclasses import replace as replaced
from pathlib import Path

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
    definitions = {
        symbol.id: symbol
        for symbol in (
            resolve_symbol(graph, table(item), owner)
            for item in sequence(document.get("symbols", ()))
        )
    }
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
        value = from_data(root, pages=pages, symbols=symbols)
    else:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Select a Schematic or standalone Page.")
    compile_connectivity(value)
    document = data(value)
    return Resolved(value, document, digest(document), graph.snapshot(), ())


def _page_assets(page: Page, owner: Path, assets: Path) -> Page:
    return replaced(
        page,
        instances=tuple(
            replaced(
                instance,
                definition=replaced(
                    instance.definition,
                    views=tuple(
                        replaced(
                            view,
                            images=tuple(
                                publish_image(image, owner, assets) for image in view.images
                            ),
                        )
                        for view in instance.definition.views
                    ),
                ),
            )
            if isinstance(instance.definition, Unit)
            else instance
            for instance in page.instances
        ),
        images=tuple(publish_image(image, owner, assets) for image in page.images),
    )


def write_source(value: Schematic, path: Path) -> Path:
    """Use one inline Page for a small design; split Pages and private definitions otherwise."""
    path.parent.mkdir(parents=True, exist_ok=True)
    storage = layout(path)
    assets = storage.child("assets")
    if len(value.pages) <= 1 and not value.definitions:
        pages = tuple(_page_assets(page, path, assets) for page in value.pages)
        path.write_text(
            dumps(source_data(replaced(value, pages=pages))), encoding="utf-8", newline="\n"
        )
        return path
    page_directory, symbol_directory = storage.child("pages"), storage.child("symbols")
    page_directory.mkdir(parents=True, exist_ok=True)
    if value.definitions:
        symbol_directory.mkdir(parents=True, exist_ok=True)
    symbol_paths: dict[str, str] = {}
    names = filenames(tuple((symbol.id, symbol.name) for symbol in value.definitions))
    for symbol in value.definitions:
        selected = symbol_directory / names[symbol.id]
        symbol_paths[symbol.id] = selected.relative_to(path.parent).as_posix()
        write_symbol_source(symbol, selected)
    page_refs: list[Table] = []
    names = filenames(tuple((page.id, page.name) for page in value.pages))
    for page in value.pages:
        page_path = page_directory / names[page.id]
        page = _page_assets(page, page_path, assets)
        document = page_source_data(page).without("symbols")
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
        for symbol in value.definitions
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
) -> Path:
    native = native.resolve()
    if native.suffix.lower() != ".dsn" or not native.is_file():
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an existing DSN.", str(native))
    with Publication(
        destination,
        state,
        replace=replace,
        inputs=((native, content_digest(native)),),
        keep_previous=keep_previous,
    ) as publication:
        isolated = publication.directory / "observe"
        isolated.mkdir()
        copied = isolated / native.name
        shutil.copyfile(native, copied)
        observed = capture.observe_schematic(copied, isolated / "observation")
        value = observed.value
        capture.verify_topology(value, observed)
        capture.verify_flat(value, copied, isolated / "flat")
        source = write_sources(value, publication.staged)
        loaded = load(source)
        if schematic_state(loaded.value) != schematic_state(value):
            raise PlainEDAError(
                "CANONICAL_ROUNDTRIP_MISMATCH", "Schematic source serialization changed state."
            )
        publication.commit(lambda candidate: load(candidate / "schematic.toml"))
    return destination / "schematic.toml"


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
        destination, state, replace=replace, inputs=resolved.snapshot.publication_inputs
    ) as publication:
        staging = publication.directory / "materialize"
        staging.mkdir()
        planned_xml, native = staging / "plan.xml", staging / "design.dsn"
        planned = capture.plan_schematic(resolved.value, planned_xml)
        if schematic_state(planned, expected=resolved.value) != schematic_state(resolved.value):
            raise PlainEDAError(
                "BUILD_PLAN_MISMATCH", "The native plan changed authored Schematic state."
            )
        capture.materialize_schematic(resolved.value, planned_xml, native, staging)
        observed = capture.observe_schematic(native, staging / "observer")
        actual = observed.value
        capture.verify_topology(resolved.value, observed)
        capture.verify_flat(resolved.value, native, staging / "flat")
        if schematic_state(actual, expected=planned) != schematic_state(planned):
            raise PlainEDAError(
                "NATIVE_SEMANTIC_MISMATCH",
                "Reopened DSN differs from authored Schematic state.",
                str(native),
            )
        resolved.snapshot.verify()
        shutil.copyfile(native, publication.staged)
        publication.commit(lambda candidate: content_digest(candidate))
    return destination
