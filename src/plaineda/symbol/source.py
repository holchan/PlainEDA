"""Resolve and encode authored Symbol sources and their declared representations."""

from dataclasses import replace
from pathlib import Path

from plaineda.capture.defaults import effective as effective_defaults
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, dumps, sequence, table, text
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.geometry import drawing_from_data, geometry_source_data
from plaineda.core.package_layout import PackageLayout
from plaineda.core.source_clone import Relocate, Rewritten, Visit
from plaineda.core.source_encoding import filenames, omit
from plaineda.core.source_graph import File, Ref, Resolved, SourceGraph, source
from plaineda.symbol.contracts import COLLECTION
from plaineda.symbol.images import AssetProvider
from plaineda.symbol.images import provider as asset_provider
from plaineda.symbol.images import publish as publish_image
from plaineda.symbol.model import (
    SCHEMA,
    UNIT_SCHEMA,
    Library,
    Symbol,
    Unit,
    View,
    data,
    from_data,
    unit_from_data,
    view_data,
    view_from_data,
)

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
        replace(
            unit,
            views=tuple(
                replace(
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
    document = source_data(replace(value, units=units))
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
            Table(
                (
                    ("file", selected.relative_to(path.parent).as_posix()),
                    ("schema", SCHEMA),
                )
            )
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


def layout(path: Path) -> PackageLayout:
    return PackageLayout.source(path)


def presentation(document: Table) -> Table:
    """Compact known presentation records without visiting arbitrary user properties."""
    geometry = document.get("geometry")
    if isinstance(geometry, Table):
        selected = drawing_from_data(geometry)
        if isinstance(selected, GeometryPath):
            document = document.with_field("geometry", geometry_source_data(selected))
        document = omit(document, style="solid", width=0, fill="hollow", hatch=0)
    font = document.get("font")
    if isinstance(font, Table):
        font = omit(
            font,
            name="Arial",
            height=-10,
            width=0,
            weight=400,
            italic=False,
            charset=0,
            orientation=0,
            escapement=0,
            default=False,
        )
        document = document.with_field("font", font)
    for collection in ("displays", "graphics", "labels"):
        if document.get(collection) is not None:
            document = document.with_field(
                collection,
                tuple(presentation(table(row)) for row in sequence(document.get(collection))),
            )
    return omit(
        document,
        rotation=0,
        justification=0,
        color=48,
        font=Table(),
        mode=1,
        value_if_present=False,
        properties=Table(),
        displays=(),
        locked=False,
        arc_bounds=(),
    )


def pin(document: Table) -> Table:
    return omit(
        presentation(document),
        electrical="passive",
        bus=False,
        visible=True,
        long=True,
        clock=False,
        dot=False,
        left_pointing=False,
        right_pointing=False,
        net_style=False,
        no_connect=False,
        number_visible=True,
        **{"global": False},
    )


def view(document: Table) -> Table:
    document = presentation(document)
    document = document.with_field(
        "pins", tuple(pin(table(row)) for row in sequence(document.get("pins", ())))
    )
    if document.get("groups"):
        document = document.with_field(
            "groups",
            tuple(presentation(table(row)) for row in sequence(document.get("groups"))),
        )
    return omit(
        document,
        pins=(),
        graphics=(),
        labels=(),
        images=(),
        groups=(),
        bounds=((0, 0), (0, 0)),
        numbers_visible=True,
        names_visible=True,
        names_rotated=True,
        value="",
        reference="U",
        contents="",
        contents_library="",
        contents_type=5,
    )


def unit_document(document: Table) -> Table:
    views = sequence(document.require("views"))
    # Inline single-view units stay small. Multi-view model transport is split by
    # the package writer, never interpreted from a filename.
    if len(views) == 1:
        selected = table(views[0])
        result = (
            view(selected)
            .without("name")
            .with_field("schema", UNIT_SCHEMA)
            .with_field("id", document.require("id"))
        )
        return (
            result.with_field("convert", True) if selected.require("name") == "convert" else result
        )
    return document.with_field("views", tuple(view(table(row)) for row in views))


def document(value: Table) -> Table:
    value = value.with_field(
        "units",
        tuple(unit_document(table(row)) for row in sequence(value.require("units"))),
    )
    if value.get("mappings"):
        value = value.with_field(
            "mappings",
            tuple(
                omit(table(row), designator="", numbers=(), swaps=(), excluded=())
                for row in sequence(value.get("mappings"))
            ),
        )
    return omit(
        value,
        role="normal",
        reference="U",
        footprint="",
        footprint_library="",
        homogeneous=True,
        numbering=2,
        aliases=(),
        properties=Table(),
        mappings=(),
    )


def source_data(value: Symbol) -> Table:
    return document(data(value))


def unit_source_data(value: Unit, *, convert: bool = False) -> Table:
    selected = next(
        (item for item in value.views if item.name == ("convert" if convert else "normal")), None
    )
    if selected is None:
        raise PlainEDAError("INVALID_UNIT", "The selected Unit representation is absent.")
    return representation_source_data(value.id, selected)


def representation_source_data(identity: str, selected: View) -> Table:
    result = (
        view(view_data(selected))
        .without("name")
        .with_field("schema", UNIT_SCHEMA)
        .with_field("id", identity)
    )
    return result.with_field("convert", True) if selected.name == "convert" else result


def source_views(document: Table) -> tuple[Table, ...]:
    """Return actual authored scene tables so provenance stays attached to fields."""
    if document.get("views") is not None:
        return tuple(table(row) for row in sequence(document.require("views")))
    return (document,)


def representation_views(document: Table, assets: AssetProvider | None = None) -> tuple[View, ...]:
    """Decode a flat representation or the legacy combined Unit transport."""
    if document.get("views") is not None:
        return unit_from_data(document, assets).views
    if document.get("schema") != UNIT_SCHEMA:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected a Symbol Unit.")
    from plaineda.symbol.contracts import UNIT

    UNIT.check_fields(document)
    convert = document.get("convert", False)
    if not isinstance(convert, bool):
        raise PlainEDAError("INVALID_UNIT", "convert requires a boolean.")
    selected = view_from_data(
        document.without("schema", "id", "convert").with_field(
            "name", "convert" if convert else "normal"
        ),
        assets,
    )
    # Validate the key using the unchanged domain Unit contract.
    Unit(text(document.require("id")))
    return (selected,)


def unit_source_state(document: Table, assets: AssetProvider | None = None) -> Table:
    return Table(
        (
            ("id", document.require("id")),
            ("schema", UNIT_SCHEMA),
            ("views", tuple(view_data(view) for view in representation_views(document, assets))),
        )
    )


def clone_document(value: Table, relocate: Relocate, _visit: Visit) -> Rewritten:
    """A bitmap asset belongs to its declaring source, including in Schematics."""
    if value.get("convert_file") is not None:
        normal = value.without("convert_file")
        from plaineda.core.source_graph import File, Ref, source

        selected = source(normal)
        if not isinstance(selected, File | Ref):
            raise PlainEDAError(
                "INVALID_SOURCE", "convert_file requires a declared Unit file or ref."
            )
        kind = "file" if isinstance(selected, File) else "ref"
        return Rewritten(
            value.with_field(kind, relocate(text(value.require(kind)), kind)).with_field(
                "convert_file", relocate(text(value.require("convert_file")), "file")
            ),
            frozenset({kind, "convert_file"}),
        )
    if {key for key, _ in value.entries} == {
        "ref",
        "sha256",
        "media_type",
    } and value.get("media_type") == "image/bmp":
        value = value.with_field("ref", relocate(text(value.require("ref")), "asset"))
    return Rewritten(value)
