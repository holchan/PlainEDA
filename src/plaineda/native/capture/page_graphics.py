"""Typed Page drawing instances share primitive geometry with Symbol scenes."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import DrawingPolyline, Point
from plaineda.core.values import number
from plaineda.native.capture.symbols import read_graphic, write_graphic
from plaineda.native.capture.xml import Reader, element, require_definition
from plaineda.symbol.model import Graphic

TAGS = {
    "GraphicLineInst": "Line",
    "GraphicBoxInst": "Rect",
    "GraphicEllipseInst": "Ellipse",
    "GraphicArcInst": "Arc",
    "GraphicPolylineInst": "Polyline",
    "GraphicPolygonInst": "Polygon",
    "GraphicBezierInst": "Bezier",
}
ZERO = Point(Decimal(0), Decimal(0))


def read(node: ET.Element) -> Graphic:
    if node.tag not in TAGS:
        raise PlainEDAError("CAPTURE_GRAPHIC_UNSUPPORTED", "Unknown Page drawing type.", node.tag)
    reader = Reader(node)
    native_id = reader.text("dbId")  # Reacquired runtime locator, never authored identity.
    at = reader.point("locX", "locY")
    rotation = reader.integer("rotation") * 90
    name, color = reader.text("name"), reader.integer("color", 48)
    if native_id and name == "I" + native_id:
        name = ""  # Native-generated instance locator; never an authored drawing name.
    lock = reader.one(node.tag + "Lock")
    locked = False
    if lock is not None:
        item = Reader(lock)
        locked = item.boolean("val")
        item.finish()
    attributes = reader.attributes
    if node.tag == "GraphicLineInst":
        for old, new in (("startX", "x1"), ("startY", "y1"), ("endX", "x2"), ("endY", "y2")):
            if old in attributes:
                if new in attributes and number(attributes[old]) != number(attributes[new]):
                    raise PlainEDAError(
                        "CAPTURE_GRAPHIC_COORDINATE_CONFLICT",
                        "Page line coordinate aliases disagree.",
                        f"{node.tag}.{old}/{new}",
                    )
                attributes[new] = attributes.pop(old)
    projected = ET.Element(TAGS[node.tag])
    ET.SubElement(projected, "Defn", attributes)
    projected.extend(reader.children)
    value = read_graphic(projected)
    return replace(value, at=at, rotation=rotation, name=name, color=color, locked=locked)


def write(parent: ET.Element, value: Graphic, dbid: int) -> int:
    if isinstance(value.geometry, DrawingPolyline) and len(value.geometry.points) < 2:
        raise PlainEDAError(
            "CAPTURE_PAGE_SHORT_POLYLINE_UNSUPPORTED",
            "A Page vertex collection with fewer than two points needs a characterized Dbo writer.",
            "Page.graphics",
        )
    projected = ET.Element("drawing")
    write_graphic(projected, replace(value, at=ZERO, rotation=0, name="", color=48, locked=False))
    inverse = {primitive: instance for instance, primitive in TAGS.items()}
    for node in projected:
        tag = inverse[node.tag]
        definition = require_definition(node)
        attributes: dict[str, object] = dict(definition.attrib)
        if node.tag in {"Polyline", "Polygon", "Bezier"}:
            # Their bounds are derived from vertices, rather than stored on the instance.
            for field in ("x1", "y1", "x2", "y2"):
                attributes.pop(field, None)
        if node.tag == "Line":
            for old, new in (("x1", "startX"), ("y1", "startY"), ("x2", "endX"), ("y2", "endY")):
                attributes[new] = attributes.pop(old)
        if value.name == f"I{dbid}":
            raise PlainEDAError(
                "CAPTURE_GRAPHIC_NAME_COLLISION",
                "Authored Graphic.name collides with Capture's generated instance locator.",
                value.name,
            )
        attributes.update(
            dbId=dbid,
            locX=value.at.x,
            locY=value.at.y,
            rotation=value.rotation // 90,
            name=value.name or "I" + str(dbid),
            color=value.color,
        )
        instance = element(parent, tag, **attributes)
        instance.extend(child for child in node if child.tag != "Defn")
        if value.locked:
            element(instance, tag + "Lock", val=True)
        dbid += 1
    return dbid
