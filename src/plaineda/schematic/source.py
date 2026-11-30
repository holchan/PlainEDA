"""Resolve and encode Schematic sources with their declared dependencies."""

from dataclasses import replace as replaced
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, dumps, sequence, table
from plaineda.core.package_layout import PackageLayout
from plaineda.core.source_encoding import filenames, omit
from plaineda.core.source_graph import Resolved, SourceGraph, source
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
from plaineda.symbol.images import provider as asset_provider
from plaineda.symbol.images import publish as publish_image
from plaineda.symbol.model import SCHEMA as SYMBOL_SCHEMA
from plaineda.symbol.model import UNIT_SCHEMA, Symbol, Unit
from plaineda.symbol.source import document as symbol_document
from plaineda.symbol.source import presentation, resolve_document, resolve_unit, unit_document
from plaineda.symbol.source import write_source as write_symbol_source


def layout(path: Path) -> PackageLayout:
    return PackageLayout.source(path)


def page_document(value: Table) -> Table:
    instances: list[Table] = []
    for raw in sequence(value.get("instances", ())):
        row = presentation(table(raw))
        definition = row.require("definition")
        if isinstance(definition, Table) and definition.get("views") is not None:
            row = row.with_field("definition", unit_document(definition))
        # Do not prune explicit false/empty pin overrides: absence means inheritance.
        row = omit(
            row,
            view="normal",
            mirror=False,
            primitive=True,
            contents="",
            device="",
            pins=(),
            power_pins_visible=False,
            name="",
            reference_fixed=False,
        )
        instances.append(row)
    value = value.with_field("instances", tuple(instances))
    wires: list[Table] = []
    for raw in sequence(value.get("wires", ())):
        row = presentation(table(raw))
        row = omit(row, bus=False, name="", aliases=(), junctions=(), style="default", width=3)
        wires.append(row)
    value = value.with_field("wires", tuple(wires))
    for collection in ("graphics", "labels", "bus_entries", "connections"):
        rows = tuple(presentation(table(row)) for row in sequence(value.get(collection, ())))
        if collection == "connections":
            rows = tuple(
                omit(
                    row,
                    mirror=False,
                    electrical="passive",
                    keep_lower_right=False,
                    page_count=0,
                    page_number=0,
                    detail="",
                    error="",
                    strlocation="",
                )
                for row in rows
            )
        value = value.with_field(collection, rows)
    if value.get("symbols"):
        value = value.with_field(
            "symbols", tuple(symbol_document(table(row)) for row in sequence(value.get("symbols")))
        )
    return omit(
        value,
        instances=(),
        wires=(),
        connections=(),
        graphics=(),
        labels=(),
        bus_entries=(),
        settings=Table(),
        properties=Table(),
        symbols=(),
        images=(),
    )


def document(value: Table) -> Table:
    value = value.with_field(
        "pages", tuple(page_document(table(row)) for row in sequence(value.require("pages")))
    )
    if value.get("symbols"):
        value = value.with_field(
            "symbols", tuple(symbol_document(table(row)) for row in sequence(value.get("symbols")))
        )
    if value.get("occurrence_overrides"):
        overrides = tuple(
            omit(table(row), titleblocks=()) for row in sequence(value.get("occurrence_overrides"))
        )
        value = value.with_field("occurrence_overrides", overrides)
    # Explicit occurrence values and selectors are kept, including false, zero and empty strings.
    return omit(
        value,
        root="main",
        defaults=Table(),
        properties=Table(),
        symbols=(),
        occurrence_overrides=(),
    )


def source_data(value: Schematic) -> Table:
    result = document(data(value))
    if not value.scenes:
        result = result.without("scenes")
    return result


def page_source_data(value: Page) -> Table:
    return page_document(page_data(value))


def resolve_symbol(graph: SourceGraph, relationship: Table, owner: Path) -> Symbol:
    document = graph.resolve_table(
        source(relationship),
        owner=graph.owner(relationship, owner),
        expected_schema=SYMBOL_SCHEMA,
        allow_compose=False,
    )
    return resolve_document(document, graph, owner)


def resolve_page(
    graph: SourceGraph,
    relationship: Table,
    owner: Path,
    *,
    definitions: tuple[Symbol, ...] | None = None,
) -> Page:
    document = graph.resolve_table(
        source(relationship), owner=graph.owner(relationship, owner), expected_schema=PAGE_SCHEMA
    )
    page_owner = graph.owner(document, owner)
    connection_owners = tuple(
        graph.owner(table(row), page_owner) for row in sequence(document.get("connections", ()))
    )
    local_definitions: dict[str, Symbol] = {}
    for item in sequence(document.get("symbols", ())):
        symbol = resolve_symbol(graph, table(item), owner)
        if symbol.id in local_definitions:
            raise PlainEDAError(
                "DUPLICATE_ID",
                "A Page cannot declare duplicate Symbol identities.",
                symbol.id,
            )
        local_definitions[symbol.id] = symbol
    local_units: dict[int, Unit] = {}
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
                    local_units[len(rows)] = local
                    rows.append(row.with_field("definition", local.id))
                    continue
                symbol = resolve_symbol(graph, definition_source, graph.owner(row, owner))
                previous = local_definitions.get(symbol.id)
                if previous is not None and previous != symbol:
                    raise PlainEDAError(
                        "REFERENCE_AMBIGUOUS", "A Page selects conflicting Symbols.", symbol.id
                    )
                local_definitions[symbol.id] = symbol
                row = row.with_field("definition", symbol.id)
            rows.append(row)
        document = document.with_field(collection, tuple(rows))
    page = page_from_data(
        document,
        asset_provider(graph, page_owner),
        symbols=tuple(local_definitions.values()),
    )
    page = replaced(
        page,
        instances=tuple(
            replaced(instance, definition=local_units[index]) if index in local_units else instance
            for index, instance in enumerate(page.instances)
        ),
    )
    if definitions is not None:
        try:
            validate_definitions(page, (*definitions, *page.symbols))
        except PlainEDAError as exc:
            diagnostic = exc.diagnostic
            declaring = next(
                (
                    declaring
                    for index, declaring in enumerate(connection_owners)
                    if diagnostic.location == f"{page.id}/connections[{index}]"
                ),
                page_owner,
            )
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                f"{declaring}: {diagnostic.location}",
                diagnostic.remedy
                or (
                    "Open the containing Schematic source, or declare definitions in this "
                    "standalone Page."
                    if diagnostic.code == "REFERENCE_NOT_FOUND" and not definitions
                    else ""
                ),
                diagnostic.report_path,
            ) from exc
    return page


def load_page(path: Path, graph: SourceGraph | None = None) -> Resolved[Page]:
    graph = graph or SourceGraph()
    root = graph.resolve_table(path, expected_schema=PAGE_SCHEMA)
    value = resolve_page(graph, root, path.resolve(), definitions=())
    document = page_data(value)
    return Resolved(value, document, digest(document), graph.snapshot(), ())


def load(path: Path, graph: SourceGraph | None = None) -> Resolved[Schematic]:
    graph = graph or SourceGraph()
    path = path.resolve()
    root = graph.resolve_table(path, allow_compose=False)
    if root.get("schema") == PAGE_SCHEMA:
        page = resolve_page(graph, root, path, definitions=())
        value = Schematic(page.id, page.name, (page,))
    elif root.get("schema") == SCHEMA:
        symbols = tuple(
            resolve_symbol(graph, table(item), path) for item in sequence(root.get("symbols", ()))
        )
        pages = tuple(
            resolve_page(graph, table(item), path, definitions=symbols)
            for item in sequence(root.require("pages"))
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
            replaced(instance, definition=publish_unit(instance.definition))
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


def write_source(value: Schematic, path: Path) -> Path:
    """Use one inline Page for a small design; split Pages and private definitions otherwise."""
    for page in value.pages:
        validate_definitions(page, value.page_definitions(page))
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
        Table(
            (
                ("file", symbol_paths[symbol.id]),
                ("id", symbol.id),
                ("schema", SYMBOL_SCHEMA),
            )
        )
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
