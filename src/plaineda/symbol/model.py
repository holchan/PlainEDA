"""Immutable authored Symbol semantics, independent of Capture XML and dbids."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table, text
from plaineda.core.geometry import DrawingGeometry, Point, drawing_data, drawing_from_data
from plaineda.core.values import number
from plaineda.symbol.contracts import LEGACY_UNIT as UNIT
from plaineda.symbol.contracts import SYMBOL
from plaineda.symbol.images import AssetProvider, Image
from plaineda.symbol.images import data as image_data
from plaineda.symbol.images import from_data as image_from_data

SCHEMA = SYMBOL.schema
UNIT_SCHEMA = UNIT.schema


def fields(document: Table, allowed: set[str], location: str = "") -> None:
    extra = {key for key, _ in document.entries} - allowed
    if extra:
        raise PlainEDAError("UNKNOWN_AUTHORED_FIELD", ", ".join(sorted(extra)), location)


def point(value: Value | None) -> Point:
    items = sequence(value)
    if len(items) != 2:
        raise PlainEDAError("INVALID_POINT", "A point requires two coordinates.")
    return Point(number(items[0]), number(items[1]))


def pair(value: Point) -> list[Decimal]:
    return [value.x, value.y]


def integer(value: Value | None, location: str = "") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlainEDAError("EXPECTED_INTEGER", "Expected an integer.", location)
    return value


def boolean(value: Value | None, location: str = "") -> bool:
    if not isinstance(value, bool):
        raise PlainEDAError("EXPECTED_BOOLEAN", "Expected a boolean.", location)
    return value


def key(value: str, location: str = "") -> str:
    if not value or any(ord(char) < 32 for char in value):
        raise PlainEDAError("INVALID_ID", "A semantic key must be nonempty text.", location)
    return value


def unique(values: tuple[str, ...], location: str = "") -> None:
    if len(set(values)) != len(values):
        raise PlainEDAError("DUPLICATE_ID", "Semantic keys must be unique.", location)


QUARTER_TURNS = (0, 90, 180, 270)
VIEW_NAMES = ("normal", "convert")
DISPLAY_MODES = tuple(range(5))


class Role(StrEnum):
    NORMAL = "normal"
    GLOBAL = "global"
    OFFPAGE = "offpage"
    PORT = "port"
    TITLEBLOCK = "titleblock"
    ERC = "erc"
    BOOKMARK = "bookmark"
    PIN_SHAPE = "pin-shape"


class ElectricalType(StrEnum):
    INPUT = "input"
    BIDIRECTIONAL = "bidirectional"
    OUTPUT = "output"
    OPEN_COLLECTOR = "open-collector"
    PASSIVE = "passive"
    HIGH_IMPEDANCE = "high-impedance"
    OPEN_EMITTER = "open-emitter"
    POWER = "power"


@dataclass(frozen=True)
class Font:
    name: str = "Arial"
    height: int = -10
    width: int = 0
    weight: int = 400
    italic: bool = False
    charset: int = 0
    orientation: int = 0
    escapement: int = 0
    default: bool = False

    def __post_init__(self) -> None:
        integer(self.weight)
        if self.default or not self.name:
            object.__setattr__(self, "default", True)
            for field, value in (
                ("name", ""),
                ("height", 8),
                ("width", 0),
                ("weight", 400),
                ("italic", False),
                ("charset", 0),
                ("orientation", 0),
                ("escapement", 0),
            ):
                object.__setattr__(self, field, value)


def font_data(value: Font) -> Table:
    return table(
        freeze(
            {
                "name": value.name,
                "height": value.height,
                "width": value.width,
                "weight": value.weight,
                "italic": value.italic,
                "charset": value.charset,
                "orientation": value.orientation,
                "escapement": value.escapement,
                "default": value.default,
            }
        )
    )


def font_from_data(value: Table) -> Font:
    fields(
        value,
        {
            "name",
            "height",
            "width",
            "weight",
            "italic",
            "charset",
            "orientation",
            "escapement",
            "default",
        },
    )
    return Font(
        text(value.get("name", "Arial")),
        integer(value.get("height", -10)),
        integer(value.get("width", 0)),
        integer(value.get("weight", 400)),
        boolean(value.get("italic", False)),
        integer(value.get("charset", 0)),
        integer(value.get("orientation", 0)),
        integer(value.get("escapement", 0)),
        boolean(value.get("default", False)),
    )


@dataclass(frozen=True)
class Display:
    property: str
    at: Point
    rotation: int = 0
    justification: int = 0
    font: Font = Font()
    color: int = 48
    mode: int = 1
    value_if_present: bool = False
    locked: bool = False

    def __post_init__(self) -> None:
        key(self.property)
        integer(self.color)
        if self.rotation not in QUARTER_TURNS:
            raise PlainEDAError("INVALID_ROTATION", "Display rotation is a quarter turn.")
        if self.mode not in DISPLAY_MODES:
            raise PlainEDAError("INVALID_DISPLAY", "Unknown property display mode.")


def display_data(value: Display) -> Table:
    return table(
        freeze(
            {
                "property": value.property,
                "at": pair(value.at),
                "rotation": value.rotation,
                "justification": value.justification,
                "font": dict(font_data(value.font).entries),
                "color": value.color,
                "mode": value.mode,
                "value_if_present": value.value_if_present,
                "locked": value.locked,
            }
        )
    )


def display_from_data(value: Table) -> Display:
    fields(
        value,
        {
            "property",
            "at",
            "rotation",
            "justification",
            "font",
            "color",
            "mode",
            "value_if_present",
            "locked",
        },
    )
    return Display(
        text(value.require("property")),
        point(value.require("at")),
        integer(value.get("rotation", 0)),
        integer(value.get("justification", 0)),
        font_from_data(table(value.get("font", Table()))),
        integer(value.get("color", 48)),
        integer(value.get("mode", 1)),
        boolean(value.get("value_if_present", False)),
        boolean(value.get("locked", False)),
    )


LINE_STYLES = ("solid", "dash", "dot", "dash-dot", "dash-dot-dot", "default", "unspecified")


@dataclass(frozen=True)
class Stroke:
    style: str = "solid"
    width: int | Decimal = 0
    fill: str = "hollow"
    hatch: int = 0

    def __post_init__(self) -> None:
        if type(self.width) not in (int, Decimal) or self.width % 1 != 0:
            raise PlainEDAError("EXPECTED_INTEGER", "Expected an integer.")
        if self.style not in LINE_STYLES:
            raise PlainEDAError("INVALID_LINE_STYLE", "Unknown Capture line style.")
        if self.fill not in ("solid", "hollow", "hatched") or self.width < 0:
            raise PlainEDAError("INVALID_GRAPHIC_STYLE", "Invalid fill or line width.")


@dataclass(frozen=True)
class Graphic:
    geometry: DrawingGeometry
    stroke: Stroke = Stroke()
    arc_bounds: tuple[Point, Point] | None = None
    at: Point = Point(Decimal(0), Decimal(0))
    rotation: int = 0
    name: str = ""
    color: int = 48
    locked: bool = False

    def __post_init__(self) -> None:
        integer(self.color)
        if self.rotation not in QUARTER_TURNS:
            raise PlainEDAError("INVALID_ROTATION", "Drawing placement requires quarter turns.")
        if self.arc_bounds is not None:
            from plaineda.core.geometry import Arc, Path

            if (
                not isinstance(self.geometry, Path)
                or len(self.geometry.segments) != 1
                or not isinstance(self.geometry.segments[0], Arc)
            ):
                raise PlainEDAError(
                    "INVALID_ARC_BOUNDS", "An arc frame belongs to one arc primitive."
                )
            first, last = self.arc_bounds
            if (
                first.x >= last.x
                or first.y >= last.y
                or first.midpoint(last) != self.geometry.segments[0].center
            ):
                raise PlainEDAError(
                    "INVALID_ARC_BOUNDS", "Arc frame must have positive extent around its center."
                )


def graphic_data(value: Graphic) -> Table:
    result = Table(
        tuple(
            sorted(
                (
                    ("geometry", drawing_data(value.geometry)),
                    ("style", value.stroke.style),
                    ("width", value.stroke.width),
                    ("fill", value.stroke.fill),
                    ("hatch", value.stroke.hatch),
                    (
                        "arc_bounds",
                        tuple(tuple(pair(point)) for point in value.arc_bounds)
                        if value.arc_bounds
                        else (),
                    ),
                )
            )
        )
    )
    for name, selected, default in (
        ("at", tuple(pair(value.at)), (Decimal(0), Decimal(0))),
        ("rotation", value.rotation, 0),
        ("name", value.name, ""),
        ("color", value.color, 48),
        ("locked", value.locked, False),
    ):
        if selected != default:
            result = result.with_field(name, selected)
    return result


def graphic_from_data(value: Table) -> Graphic:
    fields(
        value,
        {
            "id",
            "geometry",
            "style",
            "width",
            "fill",
            "hatch",
            "arc_bounds",
            "at",
            "rotation",
            "name",
            "color",
            "locked",
        },
    )
    if value.get("id") is not None:
        key(text(value.require("id")))
    bounds = sequence(value.get("arc_bounds", ()))
    if bounds and len(bounds) != 2:
        raise PlainEDAError("INVALID_ARC_BOUNDS", "Arc bounds require two points.")
    return Graphic(
        drawing_from_data(table(value.require("geometry"))),
        Stroke(
            text(value.get("style", "solid")),
            integer(value.get("width", 0)),
            text(value.get("fill", "hollow")),
            integer(value.get("hatch", 0)),
        ),
        (point(bounds[0]), point(bounds[1])) if bounds else None,
        point(value.get("at", (0, 0))),
        integer(value.get("rotation", 0)),
        text(value.get("name", "")),
        integer(value.get("color", 48)),
        boolean(value.get("locked", False)),
    )


@dataclass(frozen=True)
class GraphicGroup:
    """A named, placed collection whose members retain their local geometry."""

    name: str
    at: Point
    graphics: tuple[Graphic, ...] = ()
    labels: tuple[Label, ...] = ()


def group_data(value: GraphicGroup) -> Table:
    result = Table(
        (
            ("at", tuple(pair(value.at))),
            ("graphics", tuple(graphic_data(item) for item in value.graphics)),
            ("name", value.name),
        )
    )
    return (
        result.with_field("labels", tuple(label_data(item) for item in value.labels))
        if value.labels
        else result
    )


def group_from_data(value: Table) -> GraphicGroup:
    fields(value, {"id", "name", "at", "graphics", "labels"})
    if value.get("id") is not None:
        key(text(value.require("id")))
    return GraphicGroup(
        text(value.require("name")),
        point(value.get("at", (0, 0))),
        tuple(graphic_from_data(table(item)) for item in sequence(value.get("graphics", ()))),
        tuple(label_from_data(table(item)) for item in sequence(value.get("labels", ()))),
    )


@dataclass(frozen=True)
class Label:
    content: str
    at: Point
    rotation: int = 0
    justification: int = 0
    font: Font = Font()
    color: int = 48
    bounds: tuple[Point, Point] | None = None

    def __post_init__(self) -> None:
        integer(self.color)


def label_data(value: Label) -> Table:
    result = Table(
        tuple(
            sorted(
                (
                    ("content", value.content),
                    ("at", tuple(pair(value.at))),
                    ("rotation", value.rotation),
                    ("justification", value.justification),
                    ("font", font_data(value.font)),
                    ("color", value.color),
                )
            )
        )
    )
    if value.bounds is not None:
        result = result.with_field("bounds", tuple(tuple(pair(p)) for p in value.bounds))
    return result


def label_from_data(value: Table) -> Label:
    fields(value, {"id", "content", "at", "rotation", "justification", "font", "color", "bounds"})
    if value.get("id") is not None:
        key(text(value.require("id")))
    bounds = sequence(value.require("bounds")) if value.get("bounds") is not None else ()
    if bounds and len(bounds) != 2:
        raise PlainEDAError("INVALID_BOUNDS", "Text bounds require two points.")
    return Label(
        text(value.require("content")),
        point(value.require("at")),
        integer(value.get("rotation", 0)),
        integer(value.get("justification", 0)),
        font_from_data(table(value.get("font", Table()))),
        integer(value.get("color", 48)),
        (point(bounds[0]), point(bounds[1])) if bounds else None,
    )


@dataclass(frozen=True)
class Pin:
    id: str
    name: str
    position: int
    start: Point
    hotspot: Point
    electrical: ElectricalType = ElectricalType.PASSIVE
    bus: bool = False
    visible: bool = True
    long: bool = True
    clock: bool = False
    dot: bool = False
    left_pointing: bool = False
    right_pointing: bool = False
    net_style: bool = False
    no_connect: bool = False
    global_: bool = False
    number_visible: bool = True
    properties: Table = Table()
    displays: tuple[Display, ...] = ()

    def __post_init__(self) -> None:
        key(self.id)
        integer(self.position)
        if self.position < 0:
            raise PlainEDAError("INVALID_PIN", "Pin position must be nonnegative.")
        boolean(self.bus)
        properties(self.properties)


def properties(value: Table) -> Table:
    for name, item in value.entries:
        key(name)
        text(item, name)
    return value


def pin_data(value: Pin) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("id", value.id),
                    ("name", value.name),
                    ("position", value.position),
                    ("start", tuple(pair(value.start))),
                    ("hotspot", tuple(pair(value.hotspot))),
                    ("electrical", str(value.electrical)),
                    ("bus", value.bus),
                    ("visible", value.visible),
                    ("long", value.long),
                    ("clock", value.clock),
                    ("dot", value.dot),
                    ("left_pointing", value.left_pointing),
                    ("right_pointing", value.right_pointing),
                    ("net_style", value.net_style),
                    ("no_connect", value.no_connect),
                    ("global", value.global_),
                    ("number_visible", value.number_visible),
                    ("properties", value.properties),
                    ("displays", tuple(display_data(v) for v in value.displays)),
                )
            )
        )
    )


def pin_from_data(value: Table) -> Pin:
    fields(
        value,
        {
            "id",
            "name",
            "position",
            "start",
            "hotspot",
            "electrical",
            "bus",
            "visible",
            "long",
            "clock",
            "dot",
            "left_pointing",
            "right_pointing",
            "net_style",
            "no_connect",
            "global",
            "number_visible",
            "properties",
            "displays",
        },
    )
    try:
        electrical = ElectricalType(text(value.get("electrical", "passive")))
    except ValueError as exc:
        raise PlainEDAError("INVALID_PIN", "Unknown electrical pin type.") from exc
    return Pin(
        text(value.require("id")),
        text(value.require("name")),
        integer(value.require("position")),
        point(value.require("start")),
        point(value.require("hotspot")),
        electrical,
        bus=boolean(value.get("bus", False)),
        visible=boolean(value.get("visible", True)),
        long=boolean(value.get("long", True)),
        clock=boolean(value.get("clock", False)),
        dot=boolean(value.get("dot", False)),
        left_pointing=boolean(value.get("left_pointing", False)),
        right_pointing=boolean(value.get("right_pointing", False)),
        net_style=boolean(value.get("net_style", False)),
        no_connect=boolean(value.get("no_connect", False)),
        global_=boolean(value.get("global", False)),
        number_visible=boolean(value.get("number_visible", True)),
        properties=properties(table(value.get("properties", Table()))),
        displays=tuple(display_from_data(table(v)) for v in sequence(value.get("displays", ()))),
    )


@dataclass(frozen=True)
class View:
    name: str
    pins: tuple[Pin, ...] = ()
    graphics: tuple[Graphic, ...] = ()
    labels: tuple[Label, ...] = ()
    properties: Table = Table()
    displays: tuple[Display, ...] = ()
    color: int = 48
    bounds: tuple[Point, Point] = (Point(Decimal(0), Decimal(0)), Point(Decimal(0), Decimal(0)))
    numbers_visible: bool = True
    names_visible: bool = True
    names_rotated: bool = True
    value: str = ""
    reference: str = "U"
    contents: str = ""
    contents_library: str = ""
    contents_type: int = 5
    images: tuple[Image, ...] = ()
    groups: tuple[GraphicGroup, ...] = ()

    def __post_init__(self) -> None:
        if self.name not in VIEW_NAMES:
            raise PlainEDAError("INVALID_VIEW", "Select normal or convert.")
        unique(tuple(v.id for v in self.pins), "pins")
        unique(tuple(str(v.position) for v in self.pins), "pin positions")
        # Capture observes native pins in position order. Preserve each position
        # while accepting equivalent ordering in authored view rows.
        object.__setattr__(self, "pins", tuple(sorted(self.pins, key=lambda pin: pin.position)))

        properties(self.properties)


def view_data(value: View) -> Table:
    result = Table(
        tuple(
            sorted(
                (
                    ("name", value.name),
                    ("pins", tuple(pin_data(v) for v in value.pins)),
                    ("graphics", tuple(graphic_data(v) for v in value.graphics)),
                    ("labels", tuple(label_data(v) for v in value.labels)),
                    ("properties", value.properties),
                    ("displays", tuple(display_data(v) for v in value.displays)),
                    ("color", value.color),
                    ("bounds", tuple(tuple(pair(p)) for p in value.bounds)),
                    ("numbers_visible", value.numbers_visible),
                    ("names_visible", value.names_visible),
                    ("names_rotated", value.names_rotated),
                    ("value", value.value),
                    ("reference", value.reference),
                    ("contents", value.contents),
                    ("contents_library", value.contents_library),
                    ("contents_type", value.contents_type),
                    ("images", tuple(image_data(image) for image in value.images)),
                )
            )
        )
    )
    return (
        result.with_field("groups", tuple(group_data(group) for group in value.groups))
        if value.groups
        else result
    )


def view_from_data(value: Table, assets: AssetProvider | None = None) -> View:
    fields(
        value,
        {
            "name",
            "pins",
            "graphics",
            "labels",
            "properties",
            "displays",
            "color",
            "bounds",
            "numbers_visible",
            "names_visible",
            "names_rotated",
            "value",
            "reference",
            "contents",
            "contents_library",
            "contents_type",
            "images",
            "groups",
        },
    )
    bounds = sequence(value.get("bounds", ((0, 0), (0, 0))))
    if len(bounds) != 2:
        raise PlainEDAError("INVALID_BOUNDS", "Bounds require two points.")
    return View(
        text(value.require("name")),
        tuple(pin_from_data(table(v)) for v in sequence(value.get("pins", ()))),
        tuple(graphic_from_data(table(v)) for v in sequence(value.get("graphics", ()))),
        tuple(label_from_data(table(v)) for v in sequence(value.get("labels", ()))),
        properties(table(value.get("properties", Table()))),
        tuple(display_from_data(table(v)) for v in sequence(value.get("displays", ()))),
        integer(value.get("color", 48)),
        (point(bounds[0]), point(bounds[1])),
        boolean(value.get("numbers_visible", True)),
        boolean(value.get("names_visible", True)),
        boolean(value.get("names_rotated", True)),
        text(value.get("value", "")),
        text(value.get("reference", "U")),
        text(value.get("contents", "")),
        text(value.get("contents_library", "")),
        integer(value.get("contents_type", 5)),
        tuple(image_from_data(table(image), assets) for image in sequence(value.get("images", ()))),
        tuple(group_from_data(table(group)) for group in sequence(value.get("groups", ()))),
    )


@dataclass(frozen=True)
class Unit:
    id: str
    views: tuple[View, ...] = (View("normal"),)

    def __post_init__(self) -> None:
        key(self.id)
        unique(tuple(view.name for view in self.views), "views")
        if not self.views or self.views[0].name != "normal":
            raise PlainEDAError("INVALID_UNIT", "A Unit requires its normal view first.")

    @property
    def positions(self) -> frozenset[int]:
        """Mappings address declared positions; each view retains its actual pin scene."""
        return frozenset(pin.position for view in self.views for pin in view.pins)


def unit_data(value: Unit) -> Table:
    return Table(
        (
            ("id", value.id),
            ("schema", UNIT_SCHEMA),
            ("views", tuple(view_data(v) for v in value.views)),
        )
    )


def unit_from_data(value: Table, assets: AssetProvider | None = None) -> Unit:
    if value.get("views") is None:
        from plaineda.symbol.source import representation_views

        return Unit(text(value.require("id")), representation_views(value, assets))
    UNIT.check_fields(value)
    if value.get("schema") != UNIT_SCHEMA:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected a Symbol Unit.")
    return Unit(
        text(value.require("id")),
        tuple(view_from_data(table(v), assets) for v in sequence(value.require("views"))),
    )


@dataclass(frozen=True)
class PhysicalMapping:
    unit: str
    numbers: tuple[tuple[int, str], ...] = ()
    designator: str = ""
    swaps: tuple[tuple[int, int], ...] = ()
    excluded: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        key(self.unit)
        if any(type(position) is not int for position, _ in self.numbers):
            raise PlainEDAError(
                "INVALID_PHYSICAL_MAPPING", "Pin numbers require integer logical positions."
            )
        if any(
            type(position) is not int or type(group) is not int for position, group in self.swaps
        ):
            raise PlainEDAError(
                "INVALID_PIN_SWAP", "Pin swaps require integer positions and groups."
            )
        unique(tuple(str(position) for position, _ in self.numbers), "physical mapping")
        unique(tuple(str(position) for position, _ in self.swaps), "pin swaps")
        unique(tuple(str(position) for position in self.excluded), "excluded pins")
        if any(type(position) is not int or position < 0 for position in self.excluded):
            raise PlainEDAError(
                "INVALID_PHYSICAL_MAPPING", "Excluded pins require nonnegative logical positions."
            )
        object.__setattr__(self, "excluded", tuple(sorted(self.excluded)))
        if any(position < 0 for position, _ in self.numbers):
            raise PlainEDAError(
                "INVALID_PHYSICAL_MAPPING",
                "Pin numbers require a nonnegative logical position.",
            )
        # These are keyed relations, not ordered pin lists. Capture's reader
        # enumerates the native rows by logical position, so normalize authored
        # tuple order before source serialization and semantic comparison.
        object.__setattr__(self, "numbers", tuple(sorted(self.numbers)))
        if any(position < 0 or group < 0 for position, group in self.swaps):
            raise PlainEDAError(
                "INVALID_PIN_SWAP", "Swap positions and groups must be nonnegative."
            )
        object.__setattr__(self, "swaps", tuple(sorted(self.swaps)))


def positional_designator(index: int, count: int, numbering: int) -> str:
    """Return the package's default key for an authored mapping position."""
    if count <= 1 or type(numbering) is not int:
        return ""
    if numbering == 0:
        return str(index + 1)
    if numbering == 1:
        value = index + 1
        result = ""
        while value:
            value, digit = divmod(value - 1, 26)
            result = chr(65 + digit) + result
        return result
    return ""


@dataclass(frozen=True)
class Symbol:
    id: str
    name: str
    units: tuple[Unit, ...] = (Unit("main"),)
    role: Role = Role.NORMAL
    mappings: tuple[PhysicalMapping, ...] = ()
    reference: str = "U"
    footprint: str = ""
    footprint_library: str = ""
    homogeneous: bool = True
    numbering: int = 2
    aliases: tuple[str, ...] = ()
    properties: Table = Table()

    def __post_init__(self) -> None:
        key(self.id)
        key(self.name)
        properties(self.properties)
        unique(self.aliases, "symbol aliases")
        # Alternative lookup names form a keyed set; Dbo does not retain their iteration order.
        object.__setattr__(self, "aliases", tuple(sorted(self.aliases)))
        unique(tuple(unit.id for unit in self.units), "units")
        if not self.units:
            raise PlainEDAError("INVALID_SYMBOL", "A Symbol requires a Unit.")
        seen_designators: dict[str, PhysicalMapping] = {}
        for index, mapping in enumerate(self.mappings):
            designator = mapping.designator or positional_designator(
                index, len(self.mappings), self.numbering
            )
            if not designator:
                continue
            previous = seen_designators.get(designator)
            if previous is not None:
                raise PlainEDAError(
                    "DUPLICATE_ID",
                    f"Effective device designator {designator!r} maps both Unit "
                    f"{previous.unit!r} and Unit {mapping.unit!r}.",
                    f"mappings[index={index}]",
                )
            seen_designators[designator] = mapping
        mapping_counts = {
            unit.id: sum(mapping.unit == unit.id for mapping in self.mappings)
            for unit in self.units
        }
        if any(
            mapping_counts.get(mapping.unit, 0) > 1 and not mapping.designator
            for mapping in self.mappings
        ):
            raise PlainEDAError(
                "INVALID_PHYSICAL_MAPPING",
                "Multiple device mappings for one Unit require explicit designators.",
            )
        if len(self.units) > 1 and {mapping.unit for mapping in self.mappings} != {
            unit.id for unit in self.units
        }:
            raise PlainEDAError(
                "INVALID_PHYSICAL_MAPPING",
                "Each logical part in a multipart Symbol requires a physical mapping.",
            )
        for mapping in self.mappings:
            unit = next((v for v in self.units if v.id == mapping.unit), None)
            if unit is None:
                raise PlainEDAError("REFERENCE_NOT_FOUND", "Unknown mapped Unit.", mapping.unit)
            positions = unit.positions
            if any(
                position not in positions for position, _ in (*mapping.numbers, *mapping.swaps)
            ) or any(position not in positions for position in mapping.excluded):
                raise PlainEDAError(
                    "REFERENCE_NOT_FOUND", "Physical mapping targets an unknown pin.", mapping.unit
                )


def select_mapping(
    symbol: Symbol,
    unit: str,
    designator: str = "",
    *,
    allow_single_fallback: bool = False,
) -> PhysicalMapping | None:
    """Resolve a Unit's physical mapping, requiring a selector when it has variants."""
    candidates = tuple(mapping for mapping in symbol.mappings if mapping.unit == unit)
    if designator:
        designators = effective_designators(symbol)
        selected = next(
            (
                mapping
                for mapping, effective in zip(symbol.mappings, designators, strict=True)
                if mapping.unit == unit and effective == designator
            ),
            None,
        )
        if selected is not None:
            return selected
        if candidates:
            if allow_single_fallback and len(candidates) == 1:
                return candidates[0]
            raise PlainEDAError(
                "INVALID_PHYSICAL_MAPPING",
                "Selected device does not map to the logical Unit.",
                f"{unit}/{designator}",
            )
        return None
    if len(candidates) > 1:
        raise PlainEDAError(
            "PHYSICAL_MAPPING_AMBIGUOUS",
            "Select a device mapping for the logical Unit.",
            unit,
        )
    return candidates[0] if candidates else None


def effective_designators(symbol: Symbol) -> tuple[str, ...]:
    """Bind each mapping to its effective key in authored declaration order."""
    return tuple(
        mapping.designator
        or positional_designator(index, len(symbol.mappings), symbol.numbering)
        for index, mapping in enumerate(symbol.mappings)
    )


def effective_designator_for(symbol: Symbol, mapping: PhysicalMapping) -> str:
    """Return the effective key bound to one authored mapping object."""
    for index, candidate in enumerate(symbol.mappings):
        if candidate is mapping:
            return effective_designators(symbol)[index]
    return mapping.designator


def data(value: Symbol) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("schema", SCHEMA),
                    ("id", value.id),
                    ("name", value.name),
                    ("role", str(value.role)),
                    ("units", tuple(unit_data(v) for v in value.units)),
                    ("reference", value.reference),
                    ("footprint", value.footprint),
                    ("footprint_library", value.footprint_library),
                    ("homogeneous", value.homogeneous),
                    ("numbering", value.numbering),
                    ("aliases", value.aliases),
                    ("properties", value.properties),
                    (
                        "mappings",
                        tuple(
                            table(
                                freeze(
                                    {
                                        "unit": v.unit,
                                        "designator": v.designator,
                                        "numbers": [
                                            {"position": p, "number": n} for p, n in v.numbers
                                        ],
                                        "swaps": [
                                            {"position": p, "group": group} for p, group in v.swaps
                                        ],
                                        "excluded": list(v.excluded),
                                    }
                                )
                            )
                            for v in value.mappings
                        ),
                    ),
                )
            )
        )
    )


def from_data(
    value: Table, assets: AssetProvider | None = None, *, units: tuple[Unit, ...] | None = None
) -> Symbol:
    SYMBOL.check_fields(value)
    if value.get("schema") != SCHEMA:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected a Symbol source.")
    mappings: list[PhysicalMapping] = []
    for item in sequence(value.get("mappings", SYMBOL.default("mappings"))):
        row = table(item)
        fields(row, {"unit", "designator", "numbers", "swaps", "excluded"})
        numbers: list[tuple[int, str]] = []
        for item2 in sequence(row.get("numbers", ())):
            number_row = table(item2)
            fields(number_row, {"position", "number"})
            numbers.append(
                (integer(number_row.require("position")), text(number_row.require("number")))
            )
        swaps: list[tuple[int, int]] = []
        for raw in sequence(row.get("swaps", ())):
            swap = table(raw)
            fields(swap, {"position", "group"})
            swaps.append((integer(swap.require("position")), integer(swap.require("group"))))
        excluded = tuple(integer(raw) for raw in sequence(row.get("excluded", ())))
        mappings.append(
            PhysicalMapping(
                text(row.require("unit")),
                tuple(numbers),
                text(row.get("designator", "")),
                tuple(swaps),
                excluded,
            )
        )
    try:
        role = Role(text(value.get("role", SYMBOL.default("role"))))
    except ValueError as exc:
        raise PlainEDAError("INVALID_SYMBOL_ROLE", "Unknown Symbol role.") from exc
    return Symbol(
        text(value.require("id")),
        text(value.require("name")),
        units
        if units is not None
        else tuple(unit_from_data(table(v), assets) for v in sequence(value.require("units"))),
        role,
        tuple(mappings),
        text(value.get("reference", SYMBOL.default("reference"))),
        text(value.get("footprint", SYMBOL.default("footprint"))),
        text(value.get("footprint_library", SYMBOL.default("footprint_library"))),
        boolean(value.get("homogeneous", SYMBOL.default("homogeneous"))),
        integer(value.get("numbering", SYMBOL.default("numbering"))),
        tuple(text(v) for v in sequence(value.get("aliases", SYMBOL.default("aliases")))),
        properties(table(value.get("properties", SYMBOL.default("properties")))),
    )


def blank(name: str) -> Symbol:
    return Symbol(name, name)


@dataclass(frozen=True)
class Library:
    """A typed collection of Symbols and their authored collection defaults."""

    symbols: tuple[Symbol, ...]
    defaults: Table = Table()
