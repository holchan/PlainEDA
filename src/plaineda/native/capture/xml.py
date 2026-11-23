"""Strict observed XML boundary: every attribute and child receives an owner."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.core.values import number
from plaineda.symbol.model import Display, Font


def parse(path: Path, root: str) -> ET.Element:
    if path.stat().st_size > 256 * 1024 * 1024:
        raise PlainEDAError("NATIVE_OBSERVATION_LIMIT", "Capture XML exceeds 256 MiB.")
    data = path.read_bytes()
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise PlainEDAError("UNSAFE_NATIVE_XML", "External XML entities are not permitted.")
    try:
        result = ET.fromstring(data)
    except ET.ParseError as exc:
        raise PlainEDAError("INVALID_NATIVE_XML", str(exc), str(path)) from exc
    if result.tag != root:
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", f"Expected {root} XML.")
    return result


def require_definition(node: ET.Element) -> ET.Element:
    """Require one native definition before reading or updating its attributes."""
    definitions = node.findall("Defn")
    if len(definitions) != 1:
        raise PlainEDAError(
            "INVALID_NATIVE_XML",
            "An object requires exactly one Defn.",
            node.tag,
            "Re-export the native object with its complete definition.",
        )
    return definitions[0]


class Reader:
    def __init__(self, node: ET.Element):
        self.node = node
        self.attributes = dict(require_definition(node).attrib)
        self.children = [child for child in node if child.tag != "Defn"]

    def text(self, key: str, default: str = "") -> str:
        return self.attributes.pop(key, default)

    def integer(self, key: str, default: int = 0) -> int:
        value = self.text(key, str(default))
        try:
            return int(value)
        except ValueError as exc:
            raise PlainEDAError(
                "INVALID_NATIVE_VALUE", "Expected an integer.", f"{self.node.tag}.{key}"
            ) from exc

    def boolean(self, key: str, default: bool = False) -> bool:
        value = self.integer(key, int(default))
        if value not in (0, 1):
            raise PlainEDAError(
                "INVALID_NATIVE_VALUE", "Expected a boolean.", f"{self.node.tag}.{key}"
            )
        return bool(value)

    def point(self, x: str, y: str, *, required: bool = False) -> Point:
        if required and (x not in self.attributes or y not in self.attributes):
            missing = x if x not in self.attributes else y
            raise PlainEDAError(
                "CAPTURE_MISSING_COORDINATE",
                f"Required coordinate '{missing}' is missing.",
                f"{self.node.tag}.{missing}",
            )
        return Point(number(self.text(x, "0")), number(self.text(y, "0")))

    def take(self, tag: str) -> list[ET.Element]:
        result = [item for item in self.children if item.tag == tag]
        self.children = [item for item in self.children if item.tag != tag]
        return result

    def take_any(self, *tags: str) -> list[ET.Element]:
        wanted = set(tags)
        result = [item for item in self.children if item.tag in wanted]
        self.children = [item for item in self.children if item.tag not in wanted]
        return result

    def one(self, tag: str) -> ET.Element | None:
        result = self.take(tag)
        if len(result) > 1:
            raise PlainEDAError("INVALID_NATIVE_XML", "Unexpected repeated singleton.", tag)
        return result[0] if result else None

    def finish(self) -> None:
        if self.attributes or self.children:
            unknown = [*self.attributes, *(child.tag for child in self.children)]
            raise PlainEDAError(
                "CAPTURE_UNSUPPORTED_AUTHORED_STATE", ", ".join(sorted(set(unknown))), self.node.tag
            )


def element(parent: ET.Element, tag: str, **attributes: object) -> ET.Element:
    def encoded(value: object) -> str:
        if isinstance(value, bool):
            return str(int(value))
        if isinstance(value, Decimal):
            if not value.is_finite() or value != value.to_integral_value():
                raise PlainEDAError(
                    "CAPTURE_OFF_GRID_COORDINATE",
                    "Capture coordinates require exact integer grid points.",
                    tag,
                )
            return str(int(value))
        return str(value)

    child = ET.SubElement(parent, tag)
    ET.SubElement(
        child,
        "Defn",
        {name: encoded(value) for name, value in attributes.items()},
    )
    return child


_DEFAULT_FONT = Font()


def read_font(node: ET.Element | None, default: Font = _DEFAULT_FONT) -> Font:
    if node is None:
        return default
    item = Reader(node)
    name = item.text("name", default.name)
    # Capture exports the LOGFONT BYTE truth flag as either 1 or 255.
    # This representation belongs to the font boundary, not XML booleans.
    italic = item.integer("italic", int(default.italic))
    if italic not in (0, 1, 255):
        raise PlainEDAError(
            "INVALID_NATIVE_VALUE", "Expected a native font italic flag.", f"{node.tag}.italic"
        )
    result = Font(
        name,
        item.integer("height", default.height),
        item.integer("width", default.width),
        item.integer("weight", default.weight),
        bool(italic),
        item.integer("charset", default.charset),
        item.integer("orientation", default.orientation),
        item.integer("escapement", default.escapement),
        not name,
    )
    item.finish()
    return result


def write_font(parent: ET.Element, tag: str, value: Font, **attributes: object) -> None:
    element(
        parent,
        tag,
        name=value.name,
        height=value.height,
        width=value.width,
        weight=value.weight,
        italic=value.italic,
        charset=value.charset,
        orientation=value.orientation,
        escapement=value.escapement,
        **attributes,
    )


def read_properties(reader: Reader, tag: str) -> Table:
    rows: list[tuple[str, str]] = []
    for node in reader.take(tag):
        item = Reader(node)
        rows.append((item.text("name"), item.text("val")))
        item.finish()
    if len({name for name, _ in rows}) != len(rows):
        raise PlainEDAError("DUPLICATE_PROPERTY", "Duplicate native property.", tag)
    return Table(tuple(sorted(rows)))


def write_properties(parent: ET.Element, tag: str, value: Table) -> None:
    for name, content in value.entries:
        element(parent, tag, name=name, val=content)


def read_scalar(reader: Reader, tag: str, *, attribute: str = "val", default: str = "") -> str:
    node = reader.one(tag)
    if node is None:
        return default
    item = Reader(node)
    result = item.text(attribute, default)
    item.finish()
    return result


def read_displays(reader: Reader, tag: str) -> tuple[Display, ...]:
    displays, edited = read_display_state(reader, tag)
    if edited:
        raise PlainEDAError(
            "CAPTURE_DISPLAY_EDIT_UNCHARACTERIZED",
            "Property assignment state requires a typed owner route.",
            ", ".join(sorted(edited)),
        )
    return displays


def read_display_state(reader: Reader, tag: str) -> tuple[tuple[Display, ...], frozenset[str]]:
    """Decode presentation and independently owned property-assignment markers."""
    result: list[Display] = []
    assignments: dict[str, bool] = {}
    for node in reader.take(tag):
        item = Reader(node)
        name = item.text("name")
        at = item.point("locX", "locY")
        rotation = item.integer("rotation") * 90
        justification = item.integer("textJustification")
        item.text("dbId")  # Exported locator; never semantic identity.
        edit = item.boolean("useredit")
        if name in assignments and assignments[name] != edit:
            raise PlainEDAError(
                "CAPTURE_DISPLAY_EDIT_CONFLICT",
                "Displays of one property disagree on its assignment state.",
                name,
            )
        assignments[name] = edit
        lock = item.one("DispPropLock")
        locked = False
        if lock is not None:
            lock_reader = Reader(lock)
            locked = lock_reader.boolean("val")
            lock_reader.finish()
        font = read_font(item.one("PropFont"))
        color = int(read_scalar(item, "PropColor", default="48"))
        mode = item.one("PropDispType")
        if mode is None:
            display_mode, valued = 1, False
        else:
            mode_reader = Reader(mode)
            display_mode, valued = (
                mode_reader.integer("val", 1),
                mode_reader.boolean("ValueIfValueExist"),
            )
            mode_reader.finish()
        item.finish()
        result.append(
            Display(name, at, rotation, justification, font, color, display_mode, valued, locked)
        )
    return tuple(result), frozenset(name for name, edited in assignments.items() if edited)


def write_displays(parent: ET.Element, tag: str, values: tuple[Display, ...]) -> None:
    for value in values:
        child = element(
            parent,
            tag,
            name=value.property,
            locX=value.at.x,
            locY=value.at.y,
            rotation=value.rotation // 90,
            textJustification=value.justification,
        )
        if value.locked:
            element(child, "DispPropLock", val=1)
        write_font(child, "PropFont", value.font)
        element(child, "PropColor", val=value.color)
        element(child, "PropDispType", val=value.mode, ValueIfValueExist=value.value_if_present)


def save(root: ET.Element, path: Path) -> None:
    ET.indent(root, space="  ")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
