"""Typed Capture Symbol correspondence and constructed OLB materialization XML."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, table
from plaineda.core.geometry import (
    Arc,
    Circle,
    Cubic,
    DrawingArc,
    DrawingLine,
    DrawingPolyline,
    Ellipse,
    Line,
    Point,
    Rectangle,
)
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.xml import (
    Reader,
    element,
    parse,
    read_displays,
    read_font,
    read_properties,
    read_scalar,
    require_definition,
    save,
    write_displays,
    write_font,
    write_properties,
)
from plaineda.symbol.model import (
    ElectricalType,
    Graphic,
    Label,
    PhysicalMapping,
    Pin,
    Role,
    Stroke,
    Symbol,
    Unit,
    View,
)
from plaineda.symbol.model import (
    Library as Library,
)

PIN_TYPES = tuple(ElectricalType)
LINE_STYLES = ("solid", "dash", "dot", "dash-dot", "dash-dot-dot", "default")
FILLS = ("solid", "hollow", "hatched")
ROLE_TAGS = {
    Role.GLOBAL: "GlobalSymbol",
    Role.OFFPAGE: "OffPageSymbol",
    Role.PORT: "PortSymbol",
    Role.TITLEBLOCK: "TitleBlockSymbol",
    Role.ERC: "ERCSymbol",
    Role.BOOKMARK: "BookMarkSymbol",
    Role.PIN_SHAPE: "PinShapeSymbol",
}
PIN_FLAGS = (
    ("IsLong", "long", True),
    ("IsClock", "clock", False),
    ("IsDot", "dot", False),
    ("IsLeftPointing", "left_pointing", False),
    ("IsRightPointing", "right_pointing", False),
    ("IsNetStyle", "net_style", False),
    ("IsNoConnect", "no_connect", False),
    ("IsGlobal", "global_", False),
    ("IsNumberVisible", "number_visible", True),
)


def enumeration(values: tuple[str, ...], selected: int, location: str) -> str:
    if selected not in range(len(values)):
        raise PlainEDAError(
            "CAPTURE_UNSUPPORTED_ENUM", "Uncharacterized native enumeration.", location
        )
    return values[selected]


def line_style(selected: int) -> str:
    """Native unspecified (-1) remains distinct from explicit DEFAULT (5)."""
    return "unspecified" if selected == -1 else enumeration(LINE_STYLES, selected, "lineStyle")


def line_style_code(style: str) -> int:
    return -1 if style == "unspecified" else LINE_STYLES.index(style)


def read_flag(reader: Reader, tag: str, default: bool) -> bool:
    value = read_scalar(reader, tag, default=str(int(default)))
    if value not in ("0", "1"):
        raise PlainEDAError("INVALID_NATIVE_VALUE", "Expected a boolean flag.", tag)
    return value == "1"


def read_pin(
    node: ET.Element, identities: set[str], native_names: set[str] | frozenset[str] = frozenset()
) -> Pin:
    reader = Reader(node)
    name = reader.text("name")
    position = reader.integer("position")
    if name and not any(ord(char) < 32 for char in name) and name not in identities:
        identity = name
    else:
        identity = f"pin-{position}"
        base = identity
        suffix = 1
        while identity in identities or identity in native_names:
            identity = f"{base}-{suffix}"
            suffix += 1
    if identity in identities:
        raise PlainEDAError("DUPLICATE_ID", "Native pin interface is ambiguous.", identity)
    identities.add(identity)
    start, hotspot = (
        reader.point("startX", "startY", required=True),
        reader.point("hotptX", "hotptY", required=True),
    )
    electrical = ElectricalType(
        enumeration(tuple(str(t) for t in PIN_TYPES), reader.integer("type", 4), "pin type")
    )
    visible = reader.boolean("visible", True)
    flags = {field: read_flag(reader, tag, default) for tag, field, default in PIN_FLAGS}
    props = read_properties(reader, "PinUserProp")
    displays = read_displays(reader, "PinDisplayProp")
    reader.finish()
    return Pin(
        identity,
        name,
        position,
        start,
        hotspot,
        electrical,
        node.tag == "SymbolPinBus",
        visible,
        flags["long"],
        flags["clock"],
        flags["dot"],
        flags["left_pointing"],
        flags["right_pointing"],
        flags["net_style"],
        flags["no_connect"],
        flags["global_"],
        flags["number_visible"],
        props,
        displays,
    )


def read_pins(nodes: tuple[ET.Element, ...]) -> tuple[Pin, ...]:
    """Assign fallback selectors without shadowing any observed native pin name."""
    ordered = tuple(sorted(nodes, key=lambda node: Reader(node).integer("position")))
    native_names = {Reader(node).text("name") for node in ordered}
    identities: set[str] = set()
    return tuple(read_pin(node, identities, native_names) for node in ordered)


def write_pin(parent: ET.Element, pin: Pin) -> None:
    node = element(
        parent,
        "SymbolPinBus" if pin.bus else "SymbolPinScalar",
        name=pin.name,
        position=pin.position,
        startX=pin.start.x,
        startY=pin.start.y,
        hotptX=pin.hotspot.x,
        hotptY=pin.hotspot.y,
        type=PIN_TYPES.index(pin.electrical),
        visible=pin.visible,
    )
    for tag, field, _ in PIN_FLAGS:
        element(node, tag, val=getattr(pin, field))
    write_properties(node, "PinUserProp", pin.properties)
    write_displays(node, "PinDisplayProp", pin.displays)


def read_graphic(node: ET.Element) -> Graphic:
    reader = Reader(node)
    style = line_style(reader.integer("lineStyle"))
    width = reader.integer("lineWidth")
    fill = enumeration(FILLS, reader.integer("fillStyle", 1), "fillStyle")
    hatch = reader.integer("hatchStyle")
    first, second = reader.point("x1", "y1"), reader.point("x2", "y2")
    if node.tag == "Bezier":
        points = []
        for point_node in reader.take("BezierPoint"):
            point_reader = Reader(point_node)
            points.append(point_reader.point("x", "y"))
            point_reader.finish()
        if len(points) < 4 or (len(points) - 1) % 3:
            raise PlainEDAError(
                "INVALID_NATIVE_BEZIER", "A cubic chain requires 3n+1 control points."
            )
        geometry = GeometryPath(
            tuple(Cubic(*points[index : index + 4]) for index in range(0, len(points) - 1, 3))
        )
    elif node.tag == "Line":
        geometry = DrawingLine(first, second)
    elif node.tag == "Rect":
        geometry = Rectangle(first, second)
    elif node.tag == "Ellipse":
        from decimal import ROUND_HALF_EVEN, localcontext

        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            ctx.rounding = ROUND_HALF_EVEN
            center = first.midpoint(second)
            geometry = Ellipse(center, (second.x - first.x) / 2, (second.y - first.y) / 2)
    elif node.tag == "Arc":
        start, end = reader.point("startX", "startY"), reader.point("endX", "endY")
        geometry = DrawingArc(start, end, (first, second))
    elif node.tag in ("Polygon", "Polyline"):
        points: list[Point] = []
        for point_node in reader.take("PolygonPoint" if node.tag == "Polygon" else "PolylinePoint"):
            point_reader = Reader(point_node)
            vertex = point_reader.point("x", "y")
            point_reader.finish()
            points.append(vertex)
        geometry = DrawingPolyline(tuple(points), node.tag == "Polygon")
    else:
        raise PlainEDAError(
            "CAPTURE_GRAPHIC_UNSUPPORTED", "Uncharacterized native graphic.", node.tag
        )
    reader.finish()
    return Graphic(geometry, Stroke(style, width, fill, hatch))


def write_graphic(parent: ET.Element, graphic: Graphic) -> None:
    if (
        graphic.at != Point(Decimal(0), Decimal(0))
        or graphic.rotation
        or graphic.name
        or graphic.color != 48
        or graphic.locked
    ):
        raise PlainEDAError(
            "CAPTURE_GRAPHIC_PLACEMENT_UNSUPPORTED",
            "Per-object placement and presentation belong to Page drawing instances.",
            "Symbol.graphics",
        )

    def require_hollow_open() -> None:
        if graphic.stroke.fill != "hollow" or graphic.stroke.hatch:
            raise PlainEDAError(
                "CAPTURE_OPEN_FILL_UNSUPPORTED",
                "Open Capture primitives do not support fill or hatch styles.",
                "Symbol.graphics",
            )

    geometry = graphic.geometry
    if isinstance(geometry, DrawingLine):
        require_hollow_open()
        tag, first, second = "Line", geometry.start, geometry.end
    elif isinstance(geometry, DrawingArc):
        require_hollow_open()
        tag, (first, second) = "Arc", geometry.frame
    elif isinstance(geometry, Rectangle):
        tag, first, second = "Rect", geometry.minimum, geometry.maximum
    elif isinstance(geometry, Ellipse):
        if geometry.rotation:
            raise PlainEDAError(
                "CAPTURE_ELLIPSE_ROTATION_UNSUPPORTED",
                "Capture's ellipse primitive has axis-aligned bounds.",
            )
        from decimal import localcontext

        tag = "Ellipse"
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            first = Point(
                geometry.center.x - geometry.radius_x, geometry.center.y - geometry.radius_y
            )
            second = Point(
                geometry.center.x + geometry.radius_x, geometry.center.y + geometry.radius_y
            )
    elif isinstance(geometry, Circle):
        from decimal import localcontext

        tag = "Ellipse"
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            first = Point(geometry.center.x - geometry.radius, geometry.center.y - geometry.radius)
            second = Point(geometry.center.x + geometry.radius, geometry.center.y + geometry.radius)
    elif isinstance(geometry, DrawingPolyline):
        if not geometry.closed:
            require_hollow_open()
        node = element(
            parent,
            "Polygon" if geometry.closed else "Polyline",
            lineStyle=line_style_code(graphic.stroke.style),
            lineWidth=graphic.stroke.width,
            **(
                {"fillStyle": FILLS.index(graphic.stroke.fill), "hatchStyle": graphic.stroke.hatch}
                if geometry.closed
                else {}
            ),
        )
        for vertex in geometry.points:
            element(
                node, "PolygonPoint" if geometry.closed else "PolylinePoint", x=vertex.x, y=vertex.y
            )
        return
    elif len(geometry.segments) == 1 and isinstance(geometry.segments[0], Line):
        require_hollow_open()
        tag, first, second = "Line", geometry.segments[0].start, geometry.segments[0].end
    elif all(isinstance(segment, Line) for segment in geometry.segments):
        if not geometry.closed:
            require_hollow_open()
        node = element(
            parent,
            "Polygon" if geometry.closed else "Polyline",
            lineStyle=line_style_code(graphic.stroke.style),
            lineWidth=graphic.stroke.width,
            **(
                {"fillStyle": FILLS.index(graphic.stroke.fill), "hatchStyle": graphic.stroke.hatch}
                if geometry.closed
                else {}
            ),
        )
        for vertex in (geometry.segments[0].start, *(segment.end for segment in geometry.segments)):
            element(
                node, "PolygonPoint" if geometry.closed else "PolylinePoint", x=vertex.x, y=vertex.y
            )
        return
    elif len(geometry.segments) == 1 and isinstance(geometry.segments[0], Arc):
        from decimal import Inexact, Rounded, localcontext

        require_hollow_open()
        arc = geometry.segments[0]
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            ctx.traps[Inexact] = False
            ctx.traps[Rounded] = False
            radius = ((arc.start.x - arc.center.x) ** 2 + (arc.start.y - arc.center.y) ** 2).sqrt()
            tag = "Arc"
            first, second = graphic.arc_bounds or (
                Point(arc.center.x - radius, arc.center.y - radius),
                Point(arc.center.x + radius, arc.center.y + radius),
            )
    elif all(isinstance(segment, Cubic) for segment in geometry.segments):
        if graphic.stroke.fill != "hollow" or graphic.stroke.hatch:
            raise PlainEDAError(
                "CAPTURE_BEZIER_FILL_UNSUPPORTED", "Native Bezier owns stroke presentation only."
            )
        node = element(
            parent,
            "Bezier",
            lineStyle=line_style_code(graphic.stroke.style),
            lineWidth=graphic.stroke.width,
        )
        first = geometry.segments[0]
        assert isinstance(first, Cubic)
        element(node, "BezierPoint", x=first.start.x, y=first.start.y)
        for segment in geometry.segments:
            assert isinstance(segment, Cubic)
            for vertex in (segment.control1, segment.control2, segment.end):
                element(node, "BezierPoint", x=vertex.x, y=vertex.y)
        return
    else:
        raise PlainEDAError(
            "CAPTURE_MIXED_PATH_UNSUPPORTED",
            "Capture requires homogeneous Line, Arc, or Cubic paths.",
            "Symbol.graphics",
        )
    attrs: dict[str, object] = {
        "x1": first.x,
        "y1": first.y,
        "x2": second.x,
        "y2": second.y,
        "lineStyle": line_style_code(graphic.stroke.style),
        "lineWidth": graphic.stroke.width,
    }
    if tag in ("Rect", "Ellipse"):
        attrs.update(fillStyle=FILLS.index(graphic.stroke.fill), hatchStyle=graphic.stroke.hatch)
    if tag == "Arc":
        if isinstance(geometry, DrawingArc):
            arc = geometry
        else:
            assert isinstance(geometry, GeometryPath) and isinstance(geometry.segments[0], Arc)
            arc = geometry.segments[0]
        start, end = (arc.end, arc.start) if arc.clockwise else (arc.start, arc.end)
        attrs.update(startX=start.x, startY=start.y, endX=end.x, endY=end.y)
    element(parent, tag, **attrs)


def read_label(node: ET.Element) -> Label:
    reader = Reader(node)
    comment = node.tag in {"CommentText", "GraphicCommentTextInst"}
    reader.text("dbId")
    content = reader.text("name" if comment else "text")
    at = reader.point("locX", "locY")
    rotation = reader.integer("rotation") * 90
    justification = reader.integer("textJustification")
    color = reader.integer("color", 48)
    bounds = (
        (reader.point("x1", "y1"), reader.point("x2", "y2")) if "x1" in reader.attributes else None
    )
    font = read_font(reader.one("TextFont" if comment else "Font"))
    color = int(read_scalar(reader, "TextColor", default=str(color)))
    reader.finish()
    return Label(content, at, rotation, justification, font, color, bounds)


def write_label(parent: ET.Element, value: Label) -> None:
    if value.rotation % 90:
        raise PlainEDAError(
            "CAPTURE_LABEL_ROTATION_UNSUPPORTED",
            "Capture label XML requires a quarter-turn rotation.",
        )
    bounds = value.bounds or (value.at, value.at)
    node = element(
        parent,
        "GraphicCommentTextInst" if parent.tag == "Page" else "CommentText",
        name=value.content,
        locX=value.at.x,
        locY=value.at.y,
        rotation=value.rotation // 90,
        textJustification=value.justification,
        x1=bounds[0].x,
        y1=bounds[0].y,
        x2=bounds[1].x,
        y2=bounds[1].y,
    )
    write_font(node, "TextFont", value.font)
    if parent.tag == "Page" or value.color != 48:
        definition = require_definition(node)
        definition.set("color", str(value.color))


def read_view(node: ET.Element, name: str) -> View:
    reader = Reader(node)
    reader.text("suffix")
    color = int(read_scalar(reader, "SymbolColor", default="48"))
    bbox = reader.one("SymbolBBox")
    if bbox is None:
        bounds = (Point(Decimal(0), Decimal(0)), Point(Decimal(0), Decimal(0)))
    else:
        bbox_reader = Reader(bbox)
        bounds = (bbox_reader.point("x1", "y1"), bbox_reader.point("x2", "y2"))
        bbox_reader.finish()
    numbers = read_flag(reader, "IsPinNumbersVisible", True)
    names = read_flag(reader, "IsPinNamesVisible", True)
    rotated = read_flag(reader, "IsPinNamesRotated", True)
    content_lib = read_scalar(reader, "ContentsLibName", attribute="name")
    content_name = read_scalar(reader, "ContentsViewName", attribute="name")
    content_type = int(read_scalar(reader, "ContentsViewType", attribute="type", default="5"))
    value = read_scalar(reader, "PartValue", attribute="name")
    reference = read_scalar(reader, "Reference", attribute="name", default="U")
    props = read_properties(reader, "SymbolUserProp")
    displays = read_displays(reader, "SymbolDisplayProp")
    pin_nodes = [*reader.take("SymbolPinScalar"), *reader.take("SymbolPinBus")]
    pins = read_pins(tuple(pin_nodes))
    graphics: list[Graphic] = []
    # Capture drawing primitive collections are unordered; membership retains multiplicity.
    for tag in ("Line", "Rect", "Ellipse", "Arc", "Polygon", "Polyline", "Bezier"):
        graphics.extend(read_graphic(item) for item in reader.take(tag))
    labels = tuple(read_label(item) for item in [*reader.take("CommentText"), *reader.take("Text")])
    from plaineda.native.capture.images import read as read_image

    images = tuple(read_image(item) for item in reader.take("Bitmap"))
    from plaineda.native.capture.groups import read as read_group

    groups = tuple(
        read_group(item, read_graphic, read_label) for item in reader.take("SymbolVector")
    )
    reader.finish()
    return View(
        name,
        pins,
        tuple(graphics),
        labels,
        props,
        displays,
        color,
        bounds,
        numbers,
        names,
        rotated,
        value,
        reference,
        content_name,
        content_lib,
        content_type,
        images,
        groups,
    )


def write_view(parent: ET.Element, value: View, *, wrapper: bool = True) -> None:
    if not wrapper and (
        value.color != 48
        or not value.numbers_visible
        or not value.names_visible
        or not value.names_rotated
        or value.contents_library
        or value.contents
        or value.contents_type != 5
        or value.value
        or value.reference != "U"
    ):
        raise PlainEDAError(
            "CAPTURE_SPECIAL_VIEW_UNSUPPORTED",
            "Special Capture symbols do not support Package view wrapper attributes.",
            "Symbol.units.views",
        )
    node = (
        element(
            parent,
            "NormalView" if value.name == "normal" else "ConvertView",
            suffix=".Normal" if value.name == "normal" else ".Convert",
        )
        if wrapper
        else parent
    )
    write_displays(node, "SymbolDisplayProp", value.displays)
    write_properties(node, "SymbolUserProp", value.properties)
    if wrapper:
        element(node, "SymbolColor", val=value.color)
    element(
        node,
        "SymbolBBox",
        x1=value.bounds[0].x,
        y1=value.bounds[0].y,
        x2=value.bounds[1].x,
        y2=value.bounds[1].y,
    )
    for tag, flag in (
        ()
        if not wrapper
        else (
            ("IsPinNumbersVisible", value.numbers_visible),
            ("IsPinNamesVisible", value.names_visible),
            ("IsPinNamesRotated", value.names_rotated),
        )
    ):
        element(node, tag, val=flag)
    if wrapper:
        element(node, "ContentsLibName", name=value.contents_library)
        element(node, "ContentsViewName", name=value.contents)
        element(node, "ContentsViewType", type=value.contents_type)
        element(node, "PartValue", name=value.value)
        element(node, "Reference", name=value.reference)
    for graphic in value.graphics:
        write_graphic(node, graphic)
    for label in value.labels:
        write_label(node, label)
    for pin in value.pins:
        write_pin(node, pin)
    from plaineda.native.capture.images import write as write_image

    for image in value.images:
        write_image(node, image)
    from plaineda.native.capture.groups import write as write_group

    for group in value.groups:
        write_group(node, group, write_graphic, write_label)


def read_symbol(node: ET.Element) -> Symbol:
    reader = Reader(node)
    name = reader.text("name")
    reader.text("sourceLibName")  # Native provenance locator, not a canonical dependency.
    reader.text("timestamp")  # Native save date is not authored Symbol content.
    reader.text("timezone")
    if node.tag != "Package":
        role = next((role for role, tag in ROLE_TAGS.items() if tag == node.tag), None)
        if role is None:
            raise PlainEDAError(
                "CAPTURE_SYMBOL_ROLE_UNSUPPORTED", "Unknown native symbol role.", node.tag
            )
        # Role definitions own one drawing/pin scene directly rather than a Package view.
        temporary = ET.Element("NormalView")
        ET.SubElement(temporary, "Defn", {"suffix": ".Normal"})
        temporary.extend(reader.children)
        view = read_view(temporary, "normal")
        reader.children = []
        reader.finish()
        return Symbol(name, name, (Unit("main", (view,)),), role)
    reference, footprint, footprint_lib = (
        reader.text("refdesPrefix", "U"),
        reader.text("pcbFootprint"),
        reader.text("pcbLib"),
    )
    homogeneous, numbering = (
        reader.boolean("isHomogeneous", True),
        reader.integer("alphabeticNumbering", 2),
    )
    reader.text("timestamp")  # Save metadata; semantically non-authoring.
    reader.text("timezone")
    units: list[Unit] = []
    properties = read_properties(reader, "PackageUserProp")
    mappings: list[PhysicalMapping] = []
    aliases: list[str] = []
    for alias in reader.take("PackageAlias"):
        alias_reader = Reader(alias)
        aliases.append(alias_reader.text("name"))
        alias_reader.finish()
    parts = reader.take("LibPart")
    pending: list[
        tuple[
            tuple[View, ...],
            str,
            tuple[tuple[int, str], ...],
            tuple[tuple[int, int], ...],
            tuple[int, ...],
        ]
    ] = []
    for part in parts:
        part_reader = Reader(part)
        part_reader.text(
            "CellName"
        )  # Native rendering locator; logical parts are selected by device.
        views = tuple(
            read_view(child, view_name)
            for tag, view_name in (("NormalView", "normal"), ("ConvertView", "convert"))
            for child in part_reader.take(tag)
        )
        physicals = part_reader.take("PhysicalPart")
        if not physicals:
            pending.append((views, "", (), (), ()))
        for physical in physicals:
            physical_reader = Reader(physical)
            designator = physical_reader.text("designator")
            numbers: list[tuple[int, str]] = []
            for pin_node in physical_reader.take("PinNumber"):
                pin_reader = Reader(pin_node)
                numbers.append((pin_reader.integer("position"), pin_reader.text("number")))
                pin_reader.finish()
            swaps: list[tuple[int, int]] = []
            for swap_node in physical_reader.take("PinSwap"):
                swap = Reader(swap_node)
                swaps.append((swap.integer("position"), swap.integer("swapid")))
                swap.finish()
            shared: list[int] = []
            shared_positions: set[int] = set()
            for shared_node in physical_reader.take("PinShared"):
                shared_pin = Reader(shared_node)
                position = shared_pin.integer("position")
                enabled = shared_pin.boolean("shared")
                shared_pin.finish()
                if (
                    position in shared_positions
                    or not views
                    or position not in {pin.position for view in views for pin in view.pins}
                ):
                    raise PlainEDAError(
                        "INVALID_PHYSICAL_MAPPING",
                        "Shared pins require unique interface positions.",
                    )
                shared_positions.add(position)
                # False is the fixed native default and has no stored shared membership.
                if enabled:
                    shared.append(position)
            physical_reader.finish()
            pending.append(
                (
                    views,
                    designator,
                    tuple(sorted(numbers)),
                    tuple(sorted(swaps)),
                    tuple(sorted(shared)),
                )
            )
        part_reader.finish()
    from plaineda.native.capture.mapping import default_designator, validate_device_numbering

    validate_device_numbering(numbering, tuple(item[1] for item in pending))
    for index, (views, native_designator, pin_numbers, pin_swaps, shared_pins) in enumerate(
        pending
    ):
        designator = native_designator or default_designator(index, len(pending), numbering)
        identity = designator or ("main" if len(pending) == 1 else f"part-{index + 1}")
        units.append(Unit(identity, views))
        if native_designator or pin_numbers or pin_swaps or shared_pins or len(pending) > 1:
            mappings.append(
                PhysicalMapping(identity, pin_numbers, native_designator, pin_swaps, shared_pins)
            )
    reader.finish()
    return Symbol(
        name,
        name,
        tuple(units),
        Role.NORMAL,
        tuple(mappings),
        reference,
        footprint,
        footprint_lib,
        homogeneous,
        numbering,
        tuple(aliases),
        properties,
    )


def write_symbol(parent: ET.Element, value: Symbol) -> None:
    if value.role != Role.NORMAL:
        if value.properties.entries:
            raise PlainEDAError(
                "CAPTURE_SPECIAL_SYMBOL_PROPERTIES_UNSUPPORTED",
                "Definition-level properties require a characterized native role owner.",
                str(value.role),
            )
        node = element(parent, ROLE_TAGS[value.role], name=value.name)
        if len(value.units) != 1 or len(value.units[0].views) != 1 or value.mappings:
            raise PlainEDAError(
                "CAPTURE_SPECIAL_SYMBOL_STRUCTURE", "Special roles own one direct normal scene."
            )
        write_view(node, value.units[0].views[0], wrapper=False)
        return
    repeated_unit = next(
        (
            unit.id
            for unit in value.units
            if sum(mapping.unit == unit.id for mapping in value.mappings) > 1
        ),
        None,
    )
    if repeated_unit is not None:
        raise PlainEDAError(
            "CAPTURE_DEVICE_VARIANTS_UNCHARACTERIZED",
            "Multiple physical devices for one logical Unit need an independent native mapping "
            "oracle.",
            f"{value.name}/{repeated_unit}",
        )
    from plaineda.native.capture.mapping import cells, validate_device_numbering
    from plaineda.symbol.model import effective_designator_for, positional_designator

    symbol_cells = cells(value)
    emitted_mappings = tuple(mapping for cell in symbol_cells for mapping in cell.mappings)
    projected_designators: dict[int, str] = {}
    for index, mapping in enumerate(emitted_mappings):
        semantic = effective_designator_for(value, mapping)
        native_default = positional_designator(index, len(emitted_mappings), value.numbering)
        projected_designators[id(mapping)] = (
            mapping.designator
            if mapping.designator
            else "" if semantic == native_default else semantic
        )
    validate_device_numbering(
        value.numbering,
        tuple(projected_designators[id(mapping)] for mapping in emitted_mappings),
    )

    node = element(
        parent,
        "Package",
        name=value.name,
        alphabeticNumbering=value.numbering,
        isHomogeneous=value.homogeneous,
        refdesPrefix=value.reference,
        pcbFootprint=value.footprint,
        pcbLib=value.footprint_library,
    )
    for alias in value.aliases:
        element(node, "PackageAlias", name=alias)
    write_properties(node, "PackageUserProp", value.properties)

    for cell in symbol_cells:
        part = element(node, "LibPart", CellName=cell.name)
        for view in cell.unit.views:
            write_view(part, view)
        for mapping in cell.mappings:
            designator = projected_designators[id(mapping)]
            physical = element(
                part,
                "PhysicalPart",
                **({"designator": designator} if designator else {}),
            )
            for position, pin_number in mapping.numbers:
                element(physical, "PinNumber", position=position, number=pin_number)
            for position, group in mapping.swaps:
                element(physical, "PinSwap", position=position, swapid=group)
            for position in mapping.excluded:
                element(physical, "PinShared", position=position, shared=True)


def read_defaults(node: ET.Element | None, domain: str = "symbol") -> Table:
    if node is None:
        return Table()
    reader = Reader(node)
    values: list[tuple[str, Value]] = []
    fonts: list[Value] = []
    from plaineda.symbol.model import font_data

    for font_node in reader.take("DefaultFont"):
        font_reader = Reader(font_node)
        index = font_reader.integer("index")
        replacement = ET.Element("DefaultFont")
        ET.SubElement(replacement, "Defn", font_reader.attributes)
        fonts.append(Table((("index", index), ("style", font_data(read_font(replacement))))))
    values.append(("fonts", tuple(fonts)))
    # Defined default ownership; fields are authored library settings, never instance caches.
    page = reader.one("DefaultPageRec")
    if page is not None:
        page_reader = Reader(page)
        allowed = {
            "ANSIGridRefs",
            "BorderDisplayed",
            "BorderPrinted",
            "GridRefDisplayed",
            "GridRefPrinted",
            "HorizontalLabelCount",
            "HorizontalLabelIsAscending",
            "HorizontalLabelIsChar",
            "HorizontalLabelWidth",
            "IsMetric",
            "PinToPin",
            "TitleBlockDisplayed",
            "TitleBlockPrinted",
            "VerticalLabelCount",
            "VerticalLabelIsAscending",
            "VerticalLabelIsChar",
            "VerticalLabelWidth",
        }
        settings = Table(
            tuple(
                sorted(
                    (name, page_reader.integer(name))
                    for name in allowed
                    if name in page_reader.attributes
                )
            )
        )
        page_reader.finish()
        values.append(("page", settings))
    for tag, name in (
        ("DefaultPlacedInstIsPrimitive", "placed_primitive"),
        ("DefaultDrawnInstIsPrimitive", "drawn_primitive"),
    ):
        values.append((name, read_flag(reader, tag, False)))
    mappings: list[Value] = []
    for mapping in reader.take("DefaultPartFieldMapping"):
        mapping_reader = Reader(mapping)
        mappings.append(
            Table(
                (("index", mapping_reader.integer("index")), ("value", mapping_reader.text("val")))
            )
        )
        mapping_reader.finish()
    values.append(("field_mappings", tuple(mappings)))
    reader.finish()
    result = Table(tuple(sorted(values)))
    from plaineda.capture.defaults import effective, sparse

    # Validate native rows against the same typed slot inventory as source/build,
    # then canonicalize factory-equivalent entries away.
    return sparse(effective(result, domain), domain)


def write_defaults(parent: ET.Element, defaults: Table, domain: str = "symbol") -> None:
    from plaineda.capture.defaults import effective
    from plaineda.core.document import sequence, text
    from plaineda.symbol.model import font_from_data, integer

    defaults = effective(defaults, domain)
    node = element(parent, "DefaultValues")
    for font in sequence(defaults.get("fonts", ())):
        row = table(font)
        write_font(
            node,
            "DefaultFont",
            font_from_data(table(row.require("style"))),
            index=integer(row.require("index")),
        )
    page = table(defaults.get("page", Table()))
    element(node, "DefaultPageRec", **dict(page.entries))
    element(node, "DefaultPlacedInstIsPrimitive", val=defaults.get("placed_primitive", False))
    element(node, "DefaultDrawnInstIsPrimitive", val=defaults.get("drawn_primitive", False))
    for mapping in sequence(defaults.get("field_mappings", ())):
        row = table(mapping)
        element(
            node,
            "DefaultPartFieldMapping",
            index=integer(row.require("index")),
            val=text(row.require("value")),
        )


def read_library(path: Path) -> Library:
    root = parse(path, "Lib")
    reader = Reader(root)
    reader.text("LibraryExportVersion")
    reader.text("name")  # Native container path.
    defaults = read_defaults(reader.one("DefaultValues"))
    symbols = tuple(
        read_symbol(node) for tag in ("Package", *ROLE_TAGS.values()) for node in reader.take(tag)
    )
    reader.finish()
    identities = {(symbol.role, symbol.name) for symbol in symbols}
    if len(identities) != len(symbols):
        raise PlainEDAError(
            "DUPLICATE_SYMBOL", "A native collection contains duplicate Symbol identities."
        )
    return Library(symbols, defaults)


def write_library(library: Library, path: Path) -> None:
    root = ET.Element(
        "Lib",
        {
            "xmlns:xsd": "http://www.w3.org/2001/XMLSchema",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:noNamespaceSchemaLocation": "olb.xsd",
        },
    )
    ET.SubElement(root, "Defn", {"LibraryExportVersion": "1.0", "name": "PlainEDA"})
    write_defaults(root, library.defaults)
    for symbol in library.symbols:
        write_symbol(root, symbol)
    save(root, path)
