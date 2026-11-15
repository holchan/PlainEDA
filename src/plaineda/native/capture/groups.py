"""Translate named graphic groups without flattening their local coordinates."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import DrawingPolyline, Point
from plaineda.native.capture.xml import Reader, element
from plaineda.symbol.model import Graphic, GraphicGroup

TAGS = ("Line", "Rect", "Ellipse", "Arc", "Polygon", "Polyline", "Bezier")


def read(node: ET.Element, graphic: Callable[[ET.Element], Graphic]) -> GraphicGroup:
    reader = Reader(node)
    name = reader.text("name")
    at = reader.point("locX", "locY")
    members = tuple(graphic(child) for tag in TAGS for child in reader.take(tag))
    reader.finish()
    return GraphicGroup(name, at, members)


def write(
    parent: ET.Element,
    value: GraphicGroup,
    graphic: Callable[[ET.Element, Graphic], None],
) -> None:
    node = element(parent, "SymbolVector", name=value.name, locX=value.at.x, locY=value.at.y)
    for index, member in enumerate(value.graphics):
        if (
            member.at != Point(Decimal(0), Decimal(0))
            or member.rotation
            or member.name
            or member.color != 48
            or member.locked
        ):
            raise PlainEDAError(
                "CAPTURE_GROUP_PLACEMENT_UNSUPPORTED",
                "Group members use local geometry; place the containing group.",
                f"{value.name or 'group'}.graphics[{index}]",
            )
        if isinstance(member.geometry, DrawingPolyline) and len(member.geometry.points) < 2:
            raise PlainEDAError(
                "CAPTURE_GROUP_SHORT_POLYLINE_UNSUPPORTED",
                "Short grouped vertex collections need a characterized Dbo writer.",
                f"{value.name or 'group'}.graphics[{index}]",
            )
        graphic(node, member)
    if any(child.tag not in (*TAGS, "Defn") for child in node):
        raise PlainEDAError(
            "CAPTURE_GROUP_GRAPHIC_UNSUPPORTED",
            "This drawing kind needs a characterized grouped construction route.",
            value.name or "Symbol.groups",
        )
