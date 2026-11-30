"""Schematic authoring state. Nets, pin geometry and occurrence trees are derived."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction

from plaineda.capture.defaults import effective as effective_defaults
from plaineda.capture.defaults import validate_page_settings
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, sequence, table, text
from plaineda.core.geometry import Point
from plaineda.schematic.contracts import PAGE, SCHEMATIC
from plaineda.symbol.images import AssetProvider, Image
from plaineda.symbol.images import data as image_data
from plaineda.symbol.images import from_data as image_from_data
from plaineda.symbol.model import (
    LINE_STYLES,
    QUARTER_TURNS,
    VIEW_NAMES,
    Display,
    ElectricalType,
    Font,
    Graphic,
    Label,
    Pin,
    Role,
    Symbol,
    Unit,
    View,
    boolean,
    display_data,
    display_from_data,
    fields,
    font_data,
    font_from_data,
    graphic_data,
    graphic_from_data,
    integer,
    key,
    label_data,
    label_from_data,
    pair,
    point,
    properties,
    select_mapping,
    unique,
    unit_data,
    unit_from_data,
)
from plaineda.symbol.model import (
    data as symbol_data,
)
from plaineda.symbol.model import (
    from_data as symbol_from_data,
)

SCHEMA = SCHEMATIC.schema
PAGE_SCHEMA = PAGE.schema
_BUS_EXPRESSION = re.compile(r"([^\[\]\s]+)\[(?:(-?\d+)(?::|\.\.)(-?\d+)|(\d+)-(\d+))\]")


@dataclass(frozen=True)
class Bus:
    """Authored bus expression and ordered member expansion, never inferred thickness."""

    name: str
    base: str
    indices: tuple[int, ...]

    @property
    def members(self) -> tuple[str, ...]:
        return tuple(f"{self.base}{index}" for index in self.indices)

    @classmethod
    def recognize(cls, name: str) -> Bus | None:
        if _BUS_EXPRESSION.fullmatch(name) is None:
            return None
        return cls.parse(name)

    @classmethod
    def parse(cls, name: str) -> Bus:
        match = _BUS_EXPRESSION.fullmatch(name)
        if match is None:
            raise PlainEDAError(
                "INVALID_BUS_EXPRESSION", "Use an ordered range such as DATA[7..0].", name
            )
        base = match[1]
        first_text, last_text = (
            (match[2], match[3]) if match[2] is not None else (match[4], match[5])
        )
        first_clean = first_text.lstrip("-").lstrip("0")
        last_clean = last_text.lstrip("-").lstrip("0")
        if len(first_clean) > 5 or len(last_clean) > 5:
            raise PlainEDAError("BUS_LIMIT", "A bus may contain at most 65,536 members.", name)
        try:
            first, last = int(first_text), int(last_text)
        except ValueError:
            raise PlainEDAError("BUS_LIMIT", "A bus index exceeds numeric bounds.", name) from None
        if abs(first - last) > 65535:
            raise PlainEDAError("BUS_LIMIT", "A bus may contain at most 65,536 members.", name)
        return cls(
            name,
            base,
            tuple(range(first, last + (1 if last >= first else -1), 1 if last >= first else -1)),
        )


@dataclass(frozen=True)
class PinOverride:
    pin: str
    no_connect: bool | None = None
    name: str | None = None
    number: str | None = None
    properties: Table = Table()
    displays: tuple[Display, ...] = ()

    def __post_init__(self) -> None:
        key(self.pin)
        if self.no_connect is not None:
            boolean(self.no_connect)
        properties(self.properties)
        if {name for name, _ in self.properties.entries} & {"Name", "Number"}:
            raise PlainEDAError("DUPLICATE_PROPERTY", "Use the terminal name/number selections.")


def override_data(value: PinOverride) -> Table:
    values: list[tuple[str, Value]] = [
        ("pin", value.pin),
        ("properties", value.properties),
        ("displays", tuple(display_data(item) for item in value.displays)),
    ]
    if value.no_connect is not None:
        values.append(("no_connect", value.no_connect))
    if value.name is not None:
        values.append(("name", value.name))
    if value.number is not None:
        values.append(("number", value.number))
    return Table(tuple(sorted(values)))


def override_from_data(value: Table) -> PinOverride:
    if any(name == "visible" for name, _ in value.entries):
        raise PlainEDAError(
            "CAPTURE_PIN_VISIBILITY_UNSUPPORTED",
            "A placed PortInst cannot own an independent visibility "
            "override; use the PartInst power-pin setting for global power pins.",
            "PinOverride.visible",
        )
    fields(value, {"pin", "no_connect", "name", "number", "properties", "displays"})
    return PinOverride(
        text(value.require("pin")),
        boolean(value.require("no_connect")) if value.get("no_connect") is not None else None,
        text(value.require("name")) if value.get("name") is not None else None,
        text(value.require("number")) if value.get("number") is not None else None,
        properties(table(value.get("properties", Table()))),
        tuple(display_from_data(table(item)) for item in sequence(value.get("displays", ()))),
    )


@dataclass(frozen=True)
class Instance:
    reference: str
    definition: str | Unit
    unit: str
    at: Point
    view: str = "normal"
    rotation: int = 0
    mirror: bool = False
    primitive: bool | None = True
    contents: str = ""
    device: str = ""
    properties: Table = Table()
    displays: tuple[Display, ...] = ()
    pins: tuple[PinOverride, ...] = ()
    color: int = 48
    power_pins_visible: bool = False
    name: str = ""
    reference_fixed: bool = False

    @property
    def key(self) -> str:
        """A physical package reference may have several explicitly selected devices."""
        if "." in self.reference or "." in self.device or self.reference.startswith("#"):
            return f"#{len(self.reference)}:{self.reference}.{self.device}"
        return self.reference + ("." + self.device if self.device else "")

    def __post_init__(self) -> None:
        key(self.reference)
        boolean(self.mirror)
        if isinstance(self.definition, str):
            key(self.definition)
        elif self.unit != self.definition.id:
            raise PlainEDAError("REFERENCE_NOT_FOUND", "Instance selects a different local Unit.")
        key(self.unit)
        if self.rotation not in QUARTER_TURNS or self.view not in VIEW_NAMES:
            raise PlainEDAError(
                "INVALID_INSTANCE", "Select a quarter turn and normal/convert view."
            )
        unique(tuple(pin.pin for pin in self.pins), "pin overrides")
        properties(self.properties)


def instance_data(value: Instance) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("reference", value.reference),
                    (
                        "definition",
                        value.definition
                        if isinstance(value.definition, str)
                        else unit_data(value.definition),
                    ),
                    ("unit", value.unit),
                    ("at", tuple(pair(value.at))),
                    ("view", value.view),
                    ("rotation", value.rotation),
                    ("mirror", value.mirror),
                    ("primitive", value.primitive if value.primitive is not None else "default"),
                    ("contents", value.contents),
                    ("device", value.device),
                    ("properties", value.properties),
                    ("displays", tuple(display_data(item) for item in value.displays)),
                    ("pins", tuple(override_data(item) for item in value.pins)),
                    ("color", value.color),
                    ("power_pins_visible", value.power_pins_visible),
                    ("name", value.name),
                    ("reference_fixed", value.reference_fixed),
                )
            )
        )
    )


def instance_from_data(value: Table) -> Instance:
    fields(
        value,
        {
            "reference",
            "definition",
            "unit",
            "at",
            "view",
            "rotation",
            "mirror",
            "primitive",
            "contents",
            "device",
            "properties",
            "displays",
            "pins",
            "color",
            "power_pins_visible",
            "name",
            "reference_fixed",
        },
    )
    return Instance(
        text(value.require("reference")),
        text(value.require("definition"))
        if isinstance(value.require("definition"), str)
        else unit_from_data(table(value.require("definition"))),
        text(value.require("unit")),
        point(value.require("at")),
        text(value.get("view", "normal")),
        integer(value.get("rotation", 0)),
        boolean(value.get("mirror", False)),
        None if value.get("primitive") == "default" else boolean(value.get("primitive", True)),
        text(value.get("contents", "")),
        text(value.get("device", "")),
        properties(table(value.get("properties", Table()))),
        tuple(display_from_data(table(item)) for item in sequence(value.get("displays", ()))),
        tuple(override_from_data(table(item)) for item in sequence(value.get("pins", ()))),
        integer(value.get("color", 48)),
        boolean(value.get("power_pins_visible", False)),
        text(value.get("name", "")),
        boolean(value.get("reference_fixed", False)),
    )


@dataclass(frozen=True)
class Alias:
    name: str
    at: Point
    rotation: int = 0
    color: int = 48
    font: Font = Font()


def alias_data(value: Alias) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("name", value.name),
                    ("at", tuple(pair(value.at))),
                    ("rotation", value.rotation),
                    ("color", value.color),
                    ("font", font_data(value.font)),
                )
            )
        )
    )


def alias_from_data(value: Table) -> Alias:
    fields(value, {"name", "at", "rotation", "color", "font"})
    return Alias(
        text(value.require("name")),
        point(value.require("at")),
        integer(value.get("rotation", 0)),
        integer(value.get("color", 48)),
        font_from_data(table(value.get("font", Table()))),
    )


@dataclass(frozen=True)
class Wire:
    points: tuple[Point, ...]
    bus: bool = False
    name: str = ""
    aliases: tuple[Alias, ...] = ()
    junctions: tuple[Point, ...] = ()
    properties: Table = Table()
    displays: tuple[Display, ...] = ()
    color: int = 48
    style: str = "default"
    width: int = 3

    def __post_init__(self) -> None:
        boolean(self.bus)
        integer(self.color)
        integer(self.width)
        if len(self.points) < 2 or any(
            a == b for a, b in zip(self.points, self.points[1:], strict=False)
        ):
            raise PlainEDAError(
                "INVALID_WIRE", "An electrical wire requires distinct adjacent vertices."
            )
        if self.style not in LINE_STYLES or self.width not in range(4):
            raise PlainEDAError("INVALID_WIRE_STYLE", "Unknown native wire presentation.")
        for j in self.junctions:
            on_wire = any(
                (Fraction(p2.x) - Fraction(p1.x)) * (Fraction(j.y) - Fraction(p1.y))
                == (Fraction(p2.y) - Fraction(p1.y)) * (Fraction(j.x) - Fraction(p1.x))
                and min(p1.x, p2.x) <= j.x <= max(p1.x, p2.x)
                and min(p1.y, p2.y) <= j.y <= max(p1.y, p2.y)
                for p1, p2 in zip(self.points, self.points[1:], strict=False)
            )
            if not on_wire:
                raise PlainEDAError(
                    "INVALID_WIRE_JUNCTION",
                    f"Wire junction {j} does not lie on any wire segment.",
                )
        properties(self.properties)


def wire_selector(index: int) -> str:
    """Locate a wire in the current Page; never store the position as authored identity."""
    return f"wires[{index}]"


def wire_data(value: Wire) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("points", tuple(tuple(pair(p)) for p in value.points)),
                    ("bus", value.bus),
                    ("name", value.name),
                    ("aliases", tuple(alias_data(item) for item in value.aliases)),
                    ("junctions", tuple(tuple(pair(p)) for p in value.junctions)),
                    ("properties", value.properties),
                    ("displays", tuple(display_data(item) for item in value.displays)),
                    ("color", value.color),
                    ("style", value.style),
                    ("width", value.width),
                )
            )
        )
    )


def wire_from_data(value: Table) -> Wire:
    fields(
        value,
        {
            "id",
            "points",
            "bus",
            "name",
            "aliases",
            "junctions",
            "properties",
            "displays",
            "color",
            "style",
            "width",
        },
    )
    if value.get("id") is not None:
        key(text(value.require("id")))
    return Wire(
        tuple(point(item) for item in sequence(value.require("points"))),
        boolean(value.get("bus", False)),
        text(value.get("name", "")),
        tuple(alias_from_data(table(item)) for item in sequence(value.get("aliases", ()))),
        tuple(point(item) for item in sequence(value.get("junctions", ()))),
        properties(table(value.get("properties", Table()))),
        tuple(display_from_data(table(item)) for item in sequence(value.get("displays", ()))),
        integer(value.get("color", 48)),
        text(value.get("style", "default")),
        integer(value.get("width", 3)),
    )


class ConnectionRole(StrEnum):
    GLOBAL = "global"
    OFFPAGE = "offpage"
    PORT = "port"
    ERC = "erc"
    BOOKMARK = "bookmark"
    TITLEBLOCK = "titleblock"


_CONNECTION_SYMBOL_ROLES = {
    ConnectionRole.GLOBAL: Role.GLOBAL,
    ConnectionRole.OFFPAGE: Role.OFFPAGE,
    ConnectionRole.PORT: Role.PORT,
    ConnectionRole.ERC: Role.ERC,
    ConnectionRole.BOOKMARK: Role.BOOKMARK,
    ConnectionRole.TITLEBLOCK: Role.TITLEBLOCK,
}


@dataclass(frozen=True)
class Connection:
    role: ConnectionRole
    name: str
    definition: str
    at: Point
    rotation: int = 0
    mirror: bool = False
    properties: Table = Table()
    displays: tuple[Display, ...] = ()
    color: int = 48
    electrical: ElectricalType = ElectricalType.PASSIVE
    keep_lower_right: bool = False
    page_count: int = 0
    page_number: int = 0
    detail: str = ""
    error: str = ""
    strlocation: str = ""

    def __post_init__(self) -> None:
        key(self.definition)
        if self.rotation not in QUARTER_TURNS:
            raise PlainEDAError("INVALID_ROTATION", "Connection object rotation is a quarter turn.")
        properties(self.properties)
        if (
            self.keep_lower_right or self.page_count or self.page_number
        ) and self.role != ConnectionRole.TITLEBLOCK:
            raise PlainEDAError("INVALID_CONNECTION", "Page presentation belongs to a TitleBlock.")
        if (self.detail or self.error or self.strlocation) and self.role != ConnectionRole.ERC:
            raise PlainEDAError("INVALID_CONNECTION", "ERC diagnostic fields belong to an ERC.")


def connection_data(value: Connection) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("role", str(value.role)),
                    ("name", value.name),
                    ("definition", value.definition),
                    ("at", tuple(pair(value.at))),
                    ("rotation", value.rotation),
                    ("mirror", value.mirror),
                    ("properties", value.properties),
                    ("displays", tuple(display_data(item) for item in value.displays)),
                    ("color", value.color),
                    ("electrical", str(value.electrical)),
                    ("keep_lower_right", value.keep_lower_right),
                    ("page_count", value.page_count),
                    ("page_number", value.page_number),
                    *(
                        (
                            ("detail", value.detail),
                            ("error", value.error),
                            ("strlocation", value.strlocation),
                        )
                        if (value.detail or value.error or value.strlocation)
                        else ()
                    ),
                )
            )
        )
    )


def connection_from_data(value: Table) -> Connection:
    fields(
        value,
        {
            "id",
            "role",
            "name",
            "definition",
            "at",
            "rotation",
            "mirror",
            "properties",
            "displays",
            "color",
            "electrical",
            "keep_lower_right",
            "page_count",
            "page_number",
            "detail",
            "error",
            "strlocation",
        },
    )
    if value.get("id") is not None:
        key(text(value.require("id")))
    try:
        role = ConnectionRole(text(value.require("role")))
    except ValueError as exc:
        raise PlainEDAError("INVALID_CONNECTION_ROLE", "Unknown semantic connection role.") from exc
    raw_electrical = text(value.get("electrical", "passive"))
    try:
        electrical = ElectricalType(raw_electrical)
    except ValueError as exc:
        raise PlainEDAError(
            "INVALID_ELECTRICAL_TYPE", f"Unknown electrical type '{raw_electrical}'."
        ) from exc
    return Connection(
        role,
        text(value.require("name")),
        text(value.require("definition")),
        point(value.require("at")),
        integer(value.get("rotation", 0)),
        boolean(value.get("mirror", False)),
        properties(table(value.get("properties", Table()))),
        tuple(display_from_data(table(item)) for item in sequence(value.get("displays", ()))),
        integer(value.get("color", 48)),
        electrical,
        boolean(value.get("keep_lower_right", False)),
        integer(value.get("page_count", 0)),
        integer(value.get("page_number", 0)),
        text(value.get("detail", "")),
        text(value.get("error", "")),
        text(value.get("strlocation", "")),
    )


@dataclass(frozen=True)
class BusEntry:
    start: Point
    end: Point
    properties: Table = Table()
    displays: tuple[Display, ...] = ()

    def __post_init__(self) -> None:
        if self.start == self.end:
            raise PlainEDAError("INVALID_BUS_ENTRY", "BusEntry requires distinct endpoints.")
        properties(self.properties)


@dataclass(frozen=True)
class Page:
    id: str
    name: str
    instances: tuple[Instance, ...] = ()
    wires: tuple[Wire, ...] = ()
    connections: tuple[Connection, ...] = ()
    graphics: tuple[Graphic, ...] = ()
    labels: tuple[Label, ...] = ()
    bus_entries: tuple[BusEntry, ...] = ()
    settings: Table = Table()
    properties: Table = Table()
    symbols: tuple[Symbol, ...] = ()
    images: tuple[Image, ...] = ()

    def __post_init__(self) -> None:
        key(self.id)
        key(self.name)
        validate_page_settings(self.settings)
        unique(tuple(instance.key for instance in self.instances), "instances")
        properties(self.properties)
        unique(tuple(symbol.id for symbol in self.symbols), "local Symbols")


def page_data(value: Page) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("schema", PAGE_SCHEMA),
                    ("id", value.id),
                    ("name", value.name),
                    ("instances", tuple(instance_data(item) for item in value.instances)),
                    ("wires", tuple(wire_data(item) for item in value.wires)),
                    ("connections", tuple(connection_data(item) for item in value.connections)),
                    ("graphics", tuple(graphic_data(item) for item in value.graphics)),
                    ("labels", tuple(label_data(item) for item in value.labels)),
                    (
                        "bus_entries",
                        tuple(
                            Table(
                                tuple(
                                    sorted(
                                        (
                                            ("start", tuple(pair(item.start))),
                                            ("end", tuple(pair(item.end))),
                                            ("properties", item.properties),
                                            (
                                                "displays",
                                                tuple(display_data(p) for p in item.displays),
                                            ),
                                        )
                                    )
                                )
                            )
                            for item in value.bus_entries
                        ),
                    ),
                    ("settings", value.settings),
                    ("properties", value.properties),
                    ("symbols", tuple(symbol_data(symbol) for symbol in value.symbols)),
                    ("images", tuple(image_data(image) for image in value.images)),
                )
            )
        )
    )


def page_from_data(
    value: Table, assets: AssetProvider | None = None, *, symbols: tuple[Symbol, ...] | None = None
) -> Page:
    PAGE.check_fields(value)
    if value.get("schema") != PAGE_SCHEMA:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected a Schematic Page.")
    entries: list[BusEntry] = []
    for item in sequence(value.get("bus_entries", PAGE.default("bus_entries"))):
        row = table(item)
        fields(row, {"id", "start", "end", "properties", "displays"})
        if row.get("id") is not None:
            key(text(row.require("id")))
        entries.append(
            BusEntry(
                point(row.require("start")),
                point(row.require("end")),
                properties(table(row.get("properties", Table()))),
                tuple(display_from_data(table(p)) for p in sequence(row.get("displays", ()))),
            )
        )
    return Page(
        text(value.require("id")),
        text(value.require("name")),
        tuple(
            instance_from_data(table(item))
            for item in sequence(value.get("instances", PAGE.default("instances")))
        ),
        tuple(
            wire_from_data(table(item))
            for item in sequence(value.get("wires", PAGE.default("wires")))
        ),
        tuple(
            connection_from_data(table(item))
            for item in sequence(value.get("connections", PAGE.default("connections")))
        ),
        tuple(
            graphic_from_data(table(item))
            for item in sequence(value.get("graphics", PAGE.default("graphics")))
        ),
        tuple(
            label_from_data(table(item))
            for item in sequence(value.get("labels", PAGE.default("labels")))
        ),
        tuple(entries),
        table(value.get("settings", PAGE.default("settings"))),
        properties(table(value.get("properties", PAGE.default("properties")))),
        symbols
        if symbols is not None
        else tuple(
            symbol_from_data(table(item), assets)
            for item in sequence(value.get("symbols", PAGE.default("symbols")))
        ),
        tuple(
            image_from_data(table(item), assets)
            for item in sequence(value.get("images", PAGE.default("images")))
        ),
    )


@dataclass(frozen=True)
class Scene:
    name: str
    pages: tuple[str, ...]

    def __post_init__(self) -> None:
        key(self.name)
        unique(self.pages, "scene pages")


@dataclass(frozen=True)
class TerminalOccurrenceOverride:
    """Sparse leaf/interface terminal state owned by one hierarchy occurrence."""

    pin: str
    properties: Table = Table()
    member: int | None = None
    name: str | None = None
    number: str | None = None

    def __post_init__(self) -> None:
        key(self.pin)
        properties(self.properties)
        if self.member is not None and self.member < 0:
            raise PlainEDAError("INVALID_BUS_MEMBER", "A member selector is a nonnegative ordinal.")
        if {name for name, _ in self.properties.entries} & {"Name", "Number"}:
            raise PlainEDAError("DUPLICATE_PROPERTY", "Use the terminal name/number selections.")


def terminal_occurrence_data(value: TerminalOccurrenceOverride) -> Table:
    rows: list[tuple[str, Value]] = [("pin", value.pin), ("properties", value.properties)]
    for name, selected in (
        ("member", value.member),
        ("name", value.name),
        ("number", value.number),
    ):
        if selected is not None:
            rows.append((name, selected))
    return Table(tuple(sorted(rows)))


def terminal_occurrence_from_data(value: Table) -> TerminalOccurrenceOverride:
    fields(value, {"pin", "properties", "member", "name", "number"})
    return TerminalOccurrenceOverride(
        text(value.require("pin")),
        properties(table(value.get("properties", Table()))),
        integer(value.require("member")) if value.get("member") is not None else None,
        text(value.require("name")) if value.get("name") is not None else None,
        text(value.require("number")) if value.get("number") is not None else None,
    )


@dataclass(frozen=True)
class TitleBlockOccurrenceOverride:
    """Sparse TitleBlock properties owned by one hierarchy occurrence."""

    page: str
    index: int = 0
    properties: Table = Table()

    def __post_init__(self) -> None:
        key(self.page)
        if self.index < 0:
            raise PlainEDAError(
                "INVALID_TITLEBLOCK_INDEX", "A TitleBlock selector is nonnegative."
            )
        properties(self.properties)


def titleblock_occurrence_data(value: TitleBlockOccurrenceOverride) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("index", value.index),
                    ("page", value.page),
                    ("properties", value.properties),
                )
            )
        )
    )


def titleblock_occurrence_from_data(value: Table) -> TitleBlockOccurrenceOverride:
    fields(value, {"page", "index", "properties"})
    return TitleBlockOccurrenceOverride(
        text(value.require("page")),
        integer(value.get("index", 0)),
        properties(table(value.get("properties", Table()))),
    )


@dataclass(frozen=True)
class OccurrenceOverride:
    """Sparse properties selected by an explicit hierarchy path of Page/instance keys."""

    path: tuple[str, ...]
    properties: Table = Table()
    pins: tuple[TerminalOccurrenceOverride, ...] = ()
    reference: str | None = None
    value: str | None = None
    titleblocks: tuple[TitleBlockOccurrenceOverride, ...] = ()

    def __post_init__(self) -> None:
        if len(self.path) % 2:
            raise PlainEDAError("INVALID_OCCURRENCE_PATH", "Use Page/instance key pairs.")
        for item in self.path:
            key(item)
        if self.reference is not None:
            key(self.reference)
        properties(self.properties)
        if {name for name, _ in self.properties.entries} & {
            "Part Reference",
            "Reference",
            "Value",
        }:
            raise PlainEDAError(
                "DUPLICATE_PROPERTY", "Use the occurrence reference/value selections."
            )
        unique(
            tuple(f"{pin.pin}/{pin.member}" for pin in self.pins), "occurrence terminal overrides"
        )
        unique(
            tuple(f"{tb.page}/{tb.index}" for tb in self.titleblocks),
            "occurrence titleblock overrides",
        )


def occurrence_data(value: OccurrenceOverride) -> Table:
    rows: list[tuple[str, Value]] = [
        ("path", value.path),
        ("pins", tuple(terminal_occurrence_data(pin) for pin in value.pins)),
        ("properties", value.properties),
        ("titleblocks", tuple(titleblock_occurrence_data(tb) for tb in value.titleblocks)),
    ]
    for name, selected in (("reference", value.reference), ("value", value.value)):
        if selected is not None:
            rows.append((name, selected))
    return Table(tuple(sorted(rows)))


def occurrence_from_data(value: Table) -> OccurrenceOverride:
    fields(value, {"path", "properties", "pins", "reference", "value", "titleblocks"})
    return OccurrenceOverride(
        tuple(text(item) for item in sequence(value.require("path"))),
        properties(table(value.get("properties", Table()))),
        tuple(terminal_occurrence_from_data(table(row)) for row in sequence(value.get("pins", ()))),
        text(value.require("reference")) if value.get("reference") is not None else None,
        text(value.require("value")) if value.get("value") is not None else None,
        tuple(
            titleblock_occurrence_from_data(table(row))
            for row in sequence(value.get("titleblocks", ()))
        ),
    )


@dataclass(frozen=True)
class Schematic:
    id: str
    name: str
    pages: tuple[Page, ...]
    symbols: tuple[Symbol, ...] = ()
    root: str = "main"
    defaults: Table = Table()
    properties: Table = Table()
    occurrence_overrides: tuple[OccurrenceOverride, ...] = ()
    scenes: tuple[Scene, ...] = ()

    @property
    def definitions(self) -> tuple[Symbol, ...]:
        result: dict[str, Symbol] = {}
        for symbol in (*self.symbols, *(symbol for page in self.pages for symbol in page.symbols)):
            previous = result.get(symbol.id)
            if previous is not None and previous != symbol:
                raise PlainEDAError(
                    "REFERENCE_AMBIGUOUS", "Symbol identity has different definitions.", symbol.id
                )
            result[symbol.id] = symbol
        return tuple(result.values())

    def page_definitions(self, page: Page) -> tuple[Symbol, ...]:
        """Return root Symbols visible to `page` plus `page`'s own private Symbols."""
        return (*self.symbols, *page.symbols)

    def instance_definitions(self, instance: Instance) -> tuple[Symbol, ...]:
        """Return definitions visible to the Page owning `instance`."""
        owner = next(
            (page for page in self.pages if any(item is instance for item in page.instances)),
            None,
        )
        if owner is None:
            owner = next((page for page in self.pages if instance in page.instances), None)
        return self.page_definitions(owner) if owner is not None else self.symbols

    @property
    def memberships(self) -> tuple[Scene, ...]:
        return self.scenes or (Scene(self.root, tuple(page.id for page in self.pages)),)

    def __post_init__(self) -> None:
        key(self.id)
        key(self.name)
        effective_defaults(self.defaults, "schematic")
        unique(tuple(page.id for page in self.pages), "pages")
        unique(tuple(symbol.id for symbol in self.symbols), "symbols")
        unique(tuple(scene.name for scene in self.memberships), "scenes")
        for scene in self.memberships:
            if any(page not in {page.id for page in self.pages} for page in scene.pages):
                raise PlainEDAError(
                    "REFERENCE_NOT_FOUND", "A scene references an unknown Page.", scene.name
                )
        if self.root not in {scene.name for scene in self.memberships}:
            raise PlainEDAError("REFERENCE_NOT_FOUND", "The root scene is missing.", self.root)
        page_scenes: dict[str, str] = {}
        for scene in self.memberships:
            for page in scene.pages:
                previous = page_scenes.get(page)
                if previous is not None:
                    raise PlainEDAError(
                        "REFERENCE_AMBIGUOUS",
                        "A Page must belong to exactly one scene.",
                        f"{page}: {previous}, {scene.name}",
                    )
                page_scenes[page] = scene.name
        for page in self.pages:
            if page.id not in page_scenes:
                raise PlainEDAError(
                    "REFERENCE_NOT_FOUND",
                    "A Page is not assigned to a scene.",
                    page.id,
                )
        scoped_names = [(page_scenes[page.id], page.name) for page in self.pages]
        if len(set(scoped_names)) != len(scoped_names):
            raise PlainEDAError(
                "DUPLICATE_ID",
                "Pages within the same scene must have distinct names.",
                "pages",
            )
        # Root Symbols are visible to every Page, while a Page's own local
        # Symbols remain owned by that Page. Aggregating all Page-local
        # definitions here would make a sibling's private source an implicit
        # dependency based only on its presence elsewhere in the Schematic.
        root_symbols = {symbol.id: symbol for symbol in self.symbols}
        for page in self.pages:
            for symbol in page.symbols:
                root_symbol = root_symbols.get(symbol.id)
                if root_symbol is not None and root_symbol != symbol:
                    raise PlainEDAError(
                        "REFERENCE_AMBIGUOUS",
                        "Page-private Symbol id conflicts with a root Symbol definition.",
                        symbol.id,
                    )
            validate_definitions(page, (*self.symbols, *page.symbols))
        properties(self.properties)
        occurrence_paths = tuple(item.path for item in self.occurrence_overrides)
        if len(set(occurrence_paths)) != len(occurrence_paths):
            raise PlainEDAError(
                "DUPLICATE_ID", "Semantic keys must be unique.", "occurrence overrides"
            )


def validate_definitions(page: Page, definitions: tuple[Symbol, ...]) -> None:
    """Check textual definition, Unit, view and pin references in an explicit scope."""
    for instance in page.instances:
        definition = symbol_for(instance, definitions)
        unit = next((unit for unit in definition.units if unit.id == instance.unit), None)
        if unit is None or instance.view not in {view.name for view in unit.views}:
            raise PlainEDAError("REFERENCE_NOT_FOUND", "Missing Unit/view.", instance.reference)
        view = next(view for view in unit.views if view.name == instance.view)
        if any(override.pin not in {pin.id for pin in view.pins} for override in instance.pins):
            raise PlainEDAError(
                "REFERENCE_NOT_FOUND",
                "Pin override targets an unknown pin.",
                instance.reference,
            )
        # Resolve an explicit selector exactly, even when this Unit has only one
        # physical mapping. Otherwise source validation and connectivity can
        # accept a device that the native writer later rejects.
        select_mapping(definition, unit.id, instance.device)
    for index, connection in enumerate(page.connections):
        connection_interface(connection, definitions, f"{page.id}/connections[{index}]")


def connection_interface(
    connection: Connection, definitions: tuple[Symbol, ...], location: str
) -> tuple[Pin, View] | None:
    """Resolve the selected role and the electrical interface in its owning scope."""
    definition = next(
        (symbol for symbol in definitions if symbol.id == connection.definition), None
    )
    if definition is None:
        raise PlainEDAError("REFERENCE_NOT_FOUND", "Missing connection Symbol.", location)
    if definition.role != _CONNECTION_SYMBOL_ROLES[connection.role]:
        raise PlainEDAError(
            "CONNECTION_SYMBOL_ROLE_MISMATCH",
            "A connection must reference a Symbol with its matching special role.",
            location,
        )
    if connection.role not in {
        ConnectionRole.GLOBAL,
        ConnectionRole.OFFPAGE,
        ConnectionRole.PORT,
    }:
        return None
    view = definition.units[0].views[0]
    if len(view.pins) != 1:
        raise PlainEDAError(
            "CONNECTION_INTERFACE_UNSUPPORTED",
            f"Connection Symbol {definition.id!r} has {len(view.pins)} pins in its "
            "first Unit's Normal view; exactly one is required.",
            location,
            "Declare exactly one pin in the first Unit's Normal view of the selected "
            "Symbol, with a bus flag matching the connector name.",
        )
    pin = view.pins[0]
    if (Bus.recognize(connection.name) is not None) != pin.bus:
        raise PlainEDAError(
            "CONNECTION_BUS_SCALAR_MISMATCH",
            "A bus-named connection requires a matching bus Symbol pin.",
            location,
        )
    return pin, view


def symbol_for(instance: Instance, symbols: tuple[Symbol, ...]) -> Symbol:
    """Resolve a selected library Symbol or the Unit owned by this Instance."""
    if isinstance(instance.definition, Unit):
        return Symbol(instance.definition.id, instance.definition.id, (instance.definition,))
    definition = next((s for s in symbols if s.id == instance.definition), None)
    if definition is None:
        raise PlainEDAError("REFERENCE_NOT_FOUND", "Missing instance Symbol.", instance.reference)
    return definition


def contents_for(instance: Instance, symbols: tuple[Symbol, ...]) -> str:
    symbol = symbol_for(instance, symbols)
    view = next(
        v for u in symbol.units if u.id == instance.unit for v in u.views if v.name == instance.view
    )
    return instance.contents or view.contents


def primitive_for(instance: Instance, schematic: Schematic) -> bool:
    """Explicit authored primitivity wins; otherwise empty Contents remains primitive."""
    if instance.primitive is not None:
        return instance.primitive
    if not contents_for(instance, schematic.instance_definitions(instance)):
        return True
    local = isinstance(instance.definition, Unit)
    return boolean(
        schematic.defaults.get("drawn_primitive" if local else "placed_primitive", not local)
    )


def data(value: Schematic) -> Table:
    return Table(
        tuple(
            sorted(
                (
                    ("schema", SCHEMA),
                    ("id", value.id),
                    ("name", value.name),
                    ("pages", tuple(page_data(item) for item in value.pages)),
                    ("symbols", tuple(symbol_data(item) for item in value.symbols)),
                    ("root", value.root),
                    ("defaults", value.defaults),
                    ("properties", value.properties),
                    (
                        "occurrence_overrides",
                        tuple(occurrence_data(item) for item in value.occurrence_overrides),
                    ),
                    (
                        "scenes",
                        tuple(
                            Table((("name", scene.name), ("pages", scene.pages)))
                            for scene in value.memberships
                        ),
                    ),
                )
            )
        )
    )


def from_data(
    value: Table,
    assets: AssetProvider | None = None,
    *,
    pages: tuple[Page, ...] | None = None,
    symbols: tuple[Symbol, ...] | None = None,
) -> Schematic:
    SCHEMATIC.check_fields(value)
    if value.get("schema") != SCHEMA:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected a Schematic source.")
    scenes: list[Scene] = []
    for index, item in enumerate(sequence(value.get("scenes", SCHEMATIC.default("scenes")))):
        location = f"scenes[{index}]"
        scene = table(item, location)
        fields(scene, {"name", "pages"}, location)
        scenes.append(
            Scene(
                text(scene.require("name"), f"{location}.name"),
                tuple(
                    text(page, f"{location}.pages[{page_index}]")
                    for page_index, page in enumerate(
                        sequence(scene.require("pages"), f"{location}.pages")
                    )
                ),
            )
        )
    return Schematic(
        text(value.require("id")),
        text(value.require("name")),
        pages
        if pages is not None
        else tuple(
            page_from_data(table(item), assets) for item in sequence(value.require("pages"))
        ),
        symbols
        if symbols is not None
        else tuple(
            symbol_from_data(table(item), assets)
            for item in sequence(value.get("symbols", SCHEMATIC.default("symbols")))
        ),
        text(value.get("root", SCHEMATIC.default("root"))),
        table(value.get("defaults", SCHEMATIC.default("defaults"))),
        properties(table(value.get("properties", SCHEMATIC.default("properties")))),
        tuple(
            occurrence_from_data(table(item))
            for item in sequence(
                value.get("occurrence_overrides", SCHEMATIC.default("occurrence_overrides"))
            )
        ),
        tuple(scenes),
    )


def blank(name: str) -> Schematic:
    return Schematic(name, name, (Page("main", "main"),))
