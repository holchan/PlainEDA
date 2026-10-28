"""Encode editable Symbol sources separately from the fully normalized model."""

from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, sequence, table, text
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.geometry import drawing_from_data, geometry_source_data
from plaineda.core.package_layout import PackageLayout
from plaineda.core.source_clone import Relocate, Rewritten, Visit
from plaineda.core.source_encoding import omit
from plaineda.symbol.images import AssetProvider
from plaineda.symbol.model import (
    UNIT_SCHEMA,
    Symbol,
    Unit,
    View,
    data,
    unit_from_data,
    view_data,
    view_from_data,
)


def layout(path: Path) -> PackageLayout:
    return PackageLayout.source(path)


def presentation(document: Table) -> Table:
    """Compact known presentation records without visiting arbitrary user properties."""
    geometry = document.get("geometry")
    if isinstance(geometry, Table):
        selected = drawing_from_data(geometry)
        if isinstance(selected, GeometryPath):
            document = document.with_field("geometry", geometry_source_data(selected))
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
        style="solid",
        width=0,
        fill="hollow",
        hatch=0,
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
