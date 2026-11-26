"""Typed DSN scene extraction and source-isolated Capture XML construction."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, table
from plaineda.core.geometry import Point
from plaineda.native.capture.cache import Cache
from plaineda.native.capture.cache import source as cache_source
from plaineda.native.capture.page_graphics import TAGS as GRAPHIC_TAGS
from plaineda.native.capture.page_graphics import read as read_page_graphic
from plaineda.native.capture.page_graphics import write as write_page_graphic
from plaineda.native.capture.symbols import (
    ROLE_TAGS,
    enumeration,
    line_style,
    line_style_code,
    read_defaults,
    read_flag,
    read_label,
    read_pins,
    write_defaults,
    write_label,
    write_pin,
    write_symbol,
)
from plaineda.native.capture.topology import Observation as TopologyObservation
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
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.connectivity import split_wires
from plaineda.schematic.model import (
    Alias,
    BusEntry,
    Connection,
    ConnectionRole,
    Instance,
    Page,
    PinOverride,
    Scene,
    Schematic,
    Wire,
    symbol_for,
)
from plaineda.symbol.model import (
    ElectricalType,
    Role,
    Symbol,
    Unit,
    View,
    font_data,
    font_from_data,
    integer,
)

CONNECTION_TAGS = {
    ConnectionRole.GLOBAL: "Global",
    ConnectionRole.OFFPAGE: "OffPageConnector",
    ConnectionRole.PORT: "Port",
    ConnectionRole.ERC: "ERC",
    ConnectionRole.BOOKMARK: "BookMark",
    ConnectionRole.TITLEBLOCK: "TitleBlock",
}
PAGE_SCALARS = {
    "TitleblockDisplayed": "titleblock_visible",
    "BorderDisplayed": "border_visible",
    "GridRefDisplayed": "grid_references_visible",
    "PageSize": "paper_size",
    "OuterLineStyle": "outer_style",
    "OuterLineWidth": "outer_width",
    "OuterBorderIsVisible": "outer_visible",
    "InnerLineStyle": "inner_style",
    "InnerLineWidth": "inner_width",
    "InnerLineVisible": "inner_visible",
    "Color": "color",
    "LabelColor": "label_color",
    "HorizontalCount": "horizontal_count",
    "HorizontalWidth": "horizontal_width",
    "HorizontalStyle": "horizontal_style",
    "HorizontalVisible": "horizontal_visible",
    "HorizontalChar": "horizontal_char",
    "HorizontalAscending": "horizontal_ascending",
    "HorizontalSeparatorWidth": "horizontal_separator_width",
    "VerticalCount": "vertical_count",
    "VerticalWidth": "vertical_width",
    "VerticalStyle": "vertical_style",
    "VerticalVisible": "vertical_visible",
    "VerticalChar": "vertical_char",
    "VerticalAscending": "vertical_ascending",
    "VerticalSeparatorWidth": "vertical_separator_width",
}


def locator(reader: Reader) -> None:
    reader.text("dbId")


def cache_capabilities(symbols: tuple[Symbol, ...]) -> None:
    if any(symbol.role == Role.PIN_SHAPE for symbol in symbols):
        raise PlainEDAError(
            "CAPTURE_PIN_SHAPE_CACHE_UNSUPPORTED",
            "PinShape definitions support OLB materialization; "
            "their DSN cache route is not characterized.",
        )


def local_pin_capabilities(unit: Unit) -> None:
    if any(
        not pin.left_pointing or not pin.right_pointing for view in unit.views for pin in view.pins
    ):
        raise PlainEDAError(
            "CAPTURE_LOCAL_PIN_DIRECTION_UNSUPPORTED",
            "Local terminal direction flags do not persist through Capture save/reopen.",
        )


def read_alias(node: ET.Element) -> Alias:
    reader = Reader(node)
    locator(reader)
    name = reader.text("name")
    at = reader.point("locX", "locY")
    rotation, color = reader.integer("rotation") * 90, reader.integer("color", 48)
    bounds = reader.one("AliasBBox")
    if bounds is not None:
        bounds_reader = Reader(bounds)
        first, last = bounds_reader.point("x1", "y1"), bounds_reader.point("x2", "y2")
        if first != Point(Decimal(0), Decimal(0)) or last != first:
            raise PlainEDAError(
                "CAPTURE_ALIAS_BOUNDS_UNCHARACTERIZED",
                "Nonempty Alias bounds need an authored presentation route.",
                name,
            )
        bounds_reader.finish()
    font = read_font(reader.one("AliasFont"))
    reader.finish()
    return Alias(name, at, rotation, color, font)


def write_alias(parent: ET.Element, value: Alias, dbid: int) -> None:
    if value.rotation not in {0, 90, 180, 270}:
        raise PlainEDAError(
            "CAPTURE_ROTATION_UNSUPPORTED",
            "Capture alias rotation must be a quarter turn.",
            str(value.rotation),
        )
    node = element(
        parent,
        "Alias",
        name=value.name,
        locX=value.at.x,
        locY=value.at.y,
        rotation=value.rotation // 90,
        color=value.color,
        dbId=dbid,
    )
    element(node, "AliasBBox", x1=0, y1=0, x2=0, y2=0)
    write_font(node, "AliasFont", value.font)


def read_wire(node: ET.Element) -> Wire:
    reader = Reader(node)
    locator(reader)
    name = reader.text("name")
    start, end = (
        reader.point("startX", "startY", required=True),
        reader.point("endX", "endY", required=True),
    )
    try:
        color = int(read_scalar(reader, "WireColor", default="48"))
        style = line_style(int(read_scalar(reader, "WireLineStyle", default="5")))
        width = int(read_scalar(reader, "WireLineWidth", default="3"))
    except ValueError as exc:
        raise PlainEDAError(
            "INVALID_NATIVE_VALUE", f"Malformed wire attribute: {exc}", "Wire"
        ) from exc
    bbox = reader.one("WireBBox")
    if bbox is not None:
        box_reader = Reader(bbox)
        box_reader.point("x1", "y1")
        box_reader.point("x2", "y2")
        box_reader.finish()  # Derived from exact path bounds; never another geometry authority.
    points = [start]
    for vertex in reader.take("WirePoint"):
        item = Reader(vertex)
        points.append(item.point("x", "y"))
        item.finish()
    points.append(end)
    if len(points) > 2:
        raise PlainEDAError(
            "CAPTURE_WIRE_POLYLINE_UNCHARACTERIZED",
            "A wire vertex route needs independent native proof.",
        )
    junctions: list[Point] = []
    for junction in reader.take("Junction"):
        item = Reader(junction)
        junctions.append(item.point("locX", "locY"))
        item.finish()
    aliases = tuple(read_alias(alias) for alias in reader.take("Alias"))
    props = read_properties(reader, "WireUserProp")
    displays = read_displays(reader, "WireDisplayProp")
    reader.finish()
    return Wire(
        tuple(points),
        node.tag == "WireBus",
        name,
        aliases,
        tuple(junctions),
        props,
        displays,
        color,
        style,
        width,
    )


def write_wire(parent: ET.Element, value: Wire, dbid: int) -> int:
    if len(value.points) != 2:
        raise PlainEDAError(
            "CAPTURE_WIRE_POLYLINE_UNCHARACTERIZED",
            "Split authored wire paths into explicit scalar/bus segments.",
        )
    first, last = value.points
    node = element(
        parent,
        "WireBus" if value.bus else "WireScalar",
        name=value.name,
        startX=first.x,
        startY=first.y,
        endX=last.x,
        endY=last.y,
        dbId=dbid,
    )
    element(node, "WireColor", val=value.color)
    element(node, "WireLineStyle", val=line_style_code(value.style))
    element(node, "WireLineWidth", val=value.width)
    element(
        node,
        "WireBBox",
        x1=min(first.x, last.x),
        y1=min(first.y, last.y),
        x2=max(first.x, last.x),
        y2=max(first.y, last.y),
    )
    for junction in value.junctions:
        element(node, "Junction", locX=junction.x, locY=junction.y)
    write_properties(node, "WireUserProp", value.properties)
    write_displays(node, "WireDisplayProp", value.displays)
    for alias in value.aliases:
        dbid += 1000
        write_alias(node, alias, dbid)
    return dbid + 1000


def read_instance(
    node: ET.Element, symbols: tuple[Symbol, ...], cache: Cache | None = None
) -> tuple[Instance, str]:
    reader = Reader(node)
    dbid = reader.text("dbId")
    reader.text("name")  # Generated INS name. Reference below owns semantic identity.
    library = reader.text("libName")  # Transient locator selects the owned cache snapshot.
    package, device = reader.text("pkgName"), reader.text("deviceDesignator")
    at = reader.point("locX", "locY")
    rotation, mirror = reader.integer("rotation") * 90, reader.boolean("mirror")
    color, power_visible = reader.integer("color", 48), reader.boolean("powerpinsvisible")
    graphic = read_scalar(reader, "GraphicName", attribute="name")
    use_convert = reader.boolean("UseConvert") if "UseConvert" in reader.attributes else None
    if use_convert is not None and use_convert != graphic.endswith(".Convert"):
        raise PlainEDAError("CAPTURE_VIEW_CONFLICT", "Instance view selectors disagree.", graphic)
    reference = read_scalar(reader, "Reference", attribute="name")
    part_value = reader.one("PartValue")
    value: str | None = None
    if part_value is not None:
        value_reader = Reader(part_value)
        value = value_reader.text("name")
        value_reader.finish()
    props = read_properties(reader, "PartInstUserProp")
    from plaineda.native.capture.xml import read_display_state

    displays, assigned = read_display_state(reader, "PartInstDisplayProp")
    if assigned - {"Part Reference"}:
        raise PlainEDAError(
            "CAPTURE_DISPLAY_EDIT_UNCHARACTERIZED",
            "Only the placed instance's reference assignment has a typed route.",
            ", ".join(sorted(assigned)),
        )
    primitive_text = read_scalar(reader, "IsPrimitiveProp", attribute="type", default="1")
    primitive = None if primitive_text == "2" else primitive_text == "1"
    if primitive_text not in ("0", "1", "2"):
        raise PlainEDAError(
            "CAPTURE_PRIMITIVE_UNSUPPORTED", "Unknown primitive-selection semantics.", reference
        )
    content_lib = read_scalar(reader, "ContentsLibName", attribute="name")
    content = read_scalar(reader, "ContentsViewName", attribute="name")
    content_type = read_scalar(reader, "ContentsViewType", attribute="type", default="0")
    if content_lib:
        raise PlainEDAError(
            "CAPTURE_EXTERNAL_HIERARCHY_UNSUPPORTED",
            "Resolve external hierarchy to explicit Page sources.",
            reference,
        )
    if content_type not in ("0", "1", "5"):
        raise PlainEDAError(
            "CAPTURE_CONTENTS_TYPE_UNSUPPORTED",
            "Uncharacterized instance contents type.",
            reference,
        )
    definition = (
        cache.select(package, str(Role.NORMAL), library)
        if cache is not None
        else next(
            (symbol for symbol in symbols if symbol.name == package and symbol.role == Role.NORMAL),
            None,
        )
    )
    if definition is None:
        raise PlainEDAError(
            "REFERENCE_NOT_FOUND", "Cache does not contain the referenced Package.", package
        )
    suffix = ".Convert" if graphic.endswith(".Convert") else ".Normal"
    from plaineda.native.capture.mapping import resolve_native_device, unit_for_device

    if device.startswith("-") and definition.numbering == 0:
        mapping, device = resolve_native_device(definition, device)
        unit = next(unit for unit in definition.units if unit.id == mapping.unit)
    else:
        unit = unit_for_device(definition, device)
    if any(mapping.unit == unit.id and not mapping.designator for mapping in definition.mappings):
        device = ""
    view_name = "convert" if suffix == ".Convert" else "normal"
    view = next((view for view in unit.views if view.name == view_name), None)
    if view is None:
        raise PlainEDAError("REFERENCE_NOT_FOUND", "Cache view is missing.", graphic)
    default_value = view.value or definition.name
    if value is not None:
        props = (
            props.without("Value") if value == default_value else props.with_field("Value", value)
        )
    pin_lookup = {pin.position: pin for pin in view.pins}
    overrides: list[PinOverride] = []
    for pin_node in [*reader.take("PortInstScalar"), *reader.take("PortInstBus")]:
        pin_reader = Reader(pin_node)
        locator(pin_reader)
        is_placed = pin_reader.boolean("IsPlacedInstPin", True)
        if not is_placed:
            raise PlainEDAError(
                "CAPTURE_DRAWN_PIN_UNSUPPORTED",
                "Local definition pins require a typed Inline Unit.",
                reference,
            )
        position = pin_reader.integer("position")
        definition_pin = pin_lookup.get(position)
        if definition_pin is None:
            raise PlainEDAError(
                "REFERENCE_NOT_FOUND", "Instance pin has no Symbol interface.", reference
            )
        expected_visible = definition_pin.visible or (definition_pin.global_ and power_visible)
        pin_name = pin_reader.text("name")
        start, hotspot = pin_reader.point("startX", "startY"), pin_reader.point("hotptX", "hotptY")
        electrical = pin_reader.integer("type", 4)
        visible = pin_reader.boolean("visible", expected_visible)
        from plaineda.native.capture.symbols import PIN_TYPES

        if (
            start != definition_pin.start
            or hotspot != definition_pin.hotspot
            or electrical != PIN_TYPES.index(definition_pin.electrical)
        ):
            raise PlainEDAError(
                "CAPTURE_PIN_OVERRIDE_UNCHARACTERIZED",
                "Instance pin geometry or electrical type differs from its definition.",
                reference,
            )
        if visible != expected_visible:
            raise PlainEDAError(
                "CAPTURE_PIN_VISIBILITY_UNSUPPORTED",
                "Placed pin visibility differs from the SymbolPin and PartInst power-pin settings.",
                f"{reference}/{definition_pin.id}",
            )
        # These PortInst presentation facts are derived from the referenced SymbolPin in
        # Capture's information model. Read them when the native export supplies them so
        # extraction cannot silently discard a stale or otherwise divergent cache value.
        derived_pin_flags = (
            ("IsLong", definition_pin.long),
            ("IsClock", definition_pin.clock),
            ("IsDot", definition_pin.dot),
            ("IsLeftPointing", definition_pin.left_pointing),
            ("IsRightPointing", definition_pin.right_pointing),
            ("IsNetStyle", definition_pin.net_style),
            ("IsGlobal", definition_pin.global_),
            ("IsNumberVisible", definition_pin.number_visible),
        )
        mismatched_flags = tuple(
            name
            for name, expected in derived_pin_flags
            if read_flag(pin_reader, name, expected) != expected
        )
        if mismatched_flags:
            raise PlainEDAError(
                "CAPTURE_PIN_PRESENTATION_CONFLICT",
                "A placed terminal's derived presentation differs from its SymbolPin.",
                f"{reference}/{definition_pin.id}: {', '.join(mismatched_flags)}",
            )
        no_connect = read_flag(pin_reader, "IsNoConnect", definition_pin.no_connect)
        pin_props = read_properties(pin_reader, "PortInstUserProp")
        number = pin_props.get("Number")
        pin_props = pin_props.without("Number")
        pin_displays = read_displays(pin_reader, "PortInstDisplayProp")
        pin_reader.finish()
        if (
            no_connect != definition_pin.no_connect
            or pin_name != definition_pin.name
            or pin_props.entries
            or pin_displays
            or number is not None
        ):
            overrides.append(
                PinOverride(
                    definition_pin.id,
                    no_connect if no_connect != definition_pin.no_connect else None,
                    pin_name if pin_name != definition_pin.name else None,
                    str(number) if number is not None else None,
                    pin_props,
                    pin_displays,
                )
            )
    reader.finish()
    return Instance(
        reference,
        definition.id,
        unit.id,
        at,
        view_name,
        rotation,
        mirror,
        primitive,
        content if content != view.contents else "",
        device,
        props,
        displays,
        tuple(overrides),
        color,
        power_visible,
        reference_fixed="Part Reference" in assigned,
    ), dbid


def write_instance(
    parent: ET.Element, instance: Instance, symbols: tuple[Symbol, ...], dbid: int
) -> int:
    from plaineda.native.capture.symbols import PIN_TYPES

    if isinstance(instance.definition, Unit):
        return write_local_instance(parent, instance, dbid)
    if instance.name:
        raise PlainEDAError(
            "CAPTURE_INSTANCE_NAME_UNSUPPORTED",
            "Capture does not preserve authored Instance.name on PartInst.",
            instance.reference,
        )
    definition = symbol_for(instance, symbols)
    unit = next(unit for unit in definition.units if unit.id == instance.unit)
    view = next(view for view in unit.views if view.name == instance.view)
    from plaineda.native.capture.mapping import cell_for

    cell = cell_for(definition, unit.id)
    from plaineda.native.capture.mapping import native_device_for

    device = native_device_for(definition, unit.id, instance.device)
    node = element(
        parent,
        "PartInst",
        name=f"INS{dbid}",
        dbId=dbid,
        pkgName=definition.name,
        deviceDesignator=device,
        locX=instance.at.x,
        locY=instance.at.y,
        rotation=instance.rotation // 90,
        mirror=instance.mirror,
        color=instance.color,
        powerpinsvisible=instance.power_pins_visible,
        UseConvert=instance.view == "convert",
        libName=cache_source(definition),
    )
    element(
        node,
        "GraphicName",
        name=cell.name + (".Normal" if instance.view == "normal" else ".Convert"),
    )
    element(node, "Reference", name=instance.reference)
    element(
        node,
        "PartValue",
        name=instance.properties.get("Value", view.value or definition.name),
    )
    element(
        node, "IsPrimitiveProp", type=2 if instance.primitive is None else int(instance.primitive)
    )
    element(node, "ContentsLibName", name="")
    element(
        node,
        "ContentsViewName",
        name=instance.contents or view.contents,
    )
    element(node, "ContentsViewType", type=1 if instance.contents else view.contents_type)
    write_properties(node, "PartInstUserProp", instance.properties.without("Value"))
    write_displays(node, "PartInstDisplayProp", instance.displays)
    for display in node.findall("PartInstDisplayProp"):
        declaration = require_definition(display)
        declaration.set(
            "useredit",
            str(int(instance.reference_fixed and declaration.get("name") == "Part Reference")),
        )
    overrides = {override.pin: override for override in instance.pins}
    for pin in view.pins:
        dbid += 1000
        override = overrides.get(pin.id)
        child = element(
            node,
            "PortInstBus" if pin.bus else "PortInstScalar",
            IsPlacedInstPin=True,
            dbId=dbid,
            name=override.name if override is not None and override.name is not None else pin.name,
            position=pin.position,
            startX=pin.start.x,
            startY=pin.start.y,
            hotptX=pin.hotspot.x,
            hotptY=pin.hotspot.y,
            type=PIN_TYPES.index(pin.electrical),
            visible=pin.visible or (pin.global_ and instance.power_pins_visible),
        )
        element(
            child,
            "IsNoConnect",
            val=override.no_connect
            if override is not None and override.no_connect is not None
            else pin.no_connect,
        )
        if override is not None:
            properties = override.properties
            if override.number is not None:
                properties = properties.with_field("Number", override.number)
            write_properties(child, "PortInstUserProp", properties)
            write_displays(child, "PortInstDisplayProp", override.displays)
    return dbid + 1000


def read_local_instance(node: ET.Element) -> tuple[Instance, str]:
    """A DrawnInst owns its local Unit; it is independent of primitive selection."""
    from copy import deepcopy

    reader = Reader(node)
    dbid = reader.text("dbId")
    name = reader.text("name")
    reader.text("deviceDesignator")
    library = reader.text("libName")
    at = reader.point("locX", "locY")
    bounds = (reader.point("x1", "y1"), reader.point("x2", "y2"))
    rotation, mirror = reader.integer("rotation") * 90, reader.boolean("mirror")
    color = reader.integer("color", 48)
    if reader.boolean("IsBundleBlock"):
        raise PlainEDAError(
            "CAPTURE_BUNDLE_BLOCK_UNSUPPORTED", "A bundle block requires a typed bundle interface."
        )
    reference = read_scalar(reader, "Reference", attribute="name", default=name)
    if library:
        raise PlainEDAError(
            "CAPTURE_LOCAL_INSTANCE_PROVENANCE_UNSUPPORTED",
            "A local definition requires an unambiguous authored reference.",
            reference,
        )
    props = read_properties(reader, "DrawnInstUserProp")
    value = read_scalar(reader, "PartValue", attribute="name")
    if value:
        props = props.with_field("Value", value)
    displays = read_displays(reader, "DrawnInstDisplayProp")
    contents_library = read_scalar(reader, "ContentsLibName", attribute="name")
    contents = read_scalar(reader, "ContentsViewName", attribute="name")
    contents_type = int(read_scalar(reader, "ContentsViewType", attribute="type", default="1"))
    primitive = read_scalar(reader, "IsPrimitiveProp", attribute="type", default="2")
    if contents_library or contents_type not in {0, 1, 5} or primitive not in {"0", "1", "2"}:
        raise PlainEDAError(
            "CAPTURE_LOCAL_CONTENTS_UNSUPPORTED", "Resolve local hierarchy explicitly."
        )
    pin_nodes: list[ET.Element] = []
    for pin in reader.take_any("PortInstScalar", "PortInstBus"):
        tag = pin.tag
        projected = deepcopy(pin)
        projected.tag = "SymbolPinBus" if tag == "PortInstBus" else "SymbolPinScalar"
        definition = require_definition(projected)
        definition.attrib.pop("dbId", None)
        definition.attrib.pop("IsPlacedInstPin", None)
        definition.set("position", str(len(pin_nodes)))
        for child in projected:
            if child.tag == "PortInstUserProp":
                child.tag = "PinUserProp"
            elif child.tag == "PortInstDisplayProp":
                child.tag = "PinDisplayProp"
        pin_nodes.append(projected)
    reader.finish()
    pins = read_pins(tuple(pin_nodes))
    unit = Unit("local", (View("normal", tuple(pins), bounds=bounds),))
    local_pin_capabilities(unit)
    return Instance(
        reference,
        unit,
        unit.id,
        at,
        rotation=rotation,
        mirror=mirror,
        primitive=None if primitive == "2" else primitive == "1",
        contents=contents,
        properties=props,
        displays=displays,
        color=color,
        name=name,
    ), dbid


def write_local_instance(parent: ET.Element, instance: Instance, dbid: int) -> int:
    if not isinstance(instance.definition, Unit):
        raise PlainEDAError(
            "CAPTURE_LOCAL_DEFINITION_REQUIRED",
            "A local drawing instance requires a Unit.",
            instance.key,
            "Use the package-instance route for a reusable Symbol.",
        )
    unit = instance.definition
    local_pin_capabilities(unit)
    view = next(view for view in unit.views if view.name == instance.view)
    if len(unit.views) != 1 or view.graphics or view.labels or view.images:
        raise PlainEDAError(
            "CAPTURE_LOCAL_SCENE_UNSUPPORTED",
            "A local block owns its rectangular frame and terminal interface.",
            instance.reference,
        )
    if (
        view.properties.entries
        or view.displays
        or view.color != 48
        or not view.numbers_visible
        or not view.names_visible
        or not view.names_rotated
        or view.value
        or view.reference != "U"
        or view.contents_library
        or view.contents_type != 5
        or view.groups
    ):
        raise PlainEDAError(
            "CAPTURE_LOCAL_VIEW_UNSUPPORTED",
            "Local DrawnInst views only support default View metadata.",
            instance.reference,
        )
    if instance.pins or instance.device or instance.power_pins_visible:
        raise PlainEDAError("INVALID_LOCAL_INSTANCE", "Edit local pins in their owning Unit.")
    node = element(
        parent,
        "DrawnInst",
        IsBundleBlock=0,
        name=instance.name or instance.reference,
        deviceDesignator=instance.reference,
        libName="",
        dbId=dbid,
        locX=instance.at.x,
        locY=instance.at.y,
        x1=view.bounds[0].x,
        y1=view.bounds[0].y,
        x2=view.bounds[1].x,
        y2=view.bounds[1].y,
        rotation=instance.rotation // 90,
        mirror=instance.mirror,
        color=instance.color,
    )
    write_properties(node, "DrawnInstUserProp", instance.properties.without("Value"))
    write_displays(node, "DrawnInstDisplayProp", instance.displays)
    element(node, "ContentsLibName", name="")
    contents_name = instance.contents or view.contents
    element(node, "ContentsViewName", name=contents_name)
    element(node, "ContentsViewType", type=1 if contents_name else 0)
    element(
        node, "IsPrimitiveProp", type=2 if instance.primitive is None else int(instance.primitive)
    )
    element(node, "PartValue", name=instance.properties.get("Value", ""))
    element(node, "Reference", name=instance.reference)
    if tuple(pin.position for pin in view.pins) != tuple(range(len(view.pins))):
        raise PlainEDAError(
            "CAPTURE_LOCAL_PIN_POSITION_UNSUPPORTED",
            "Local instance pins require sequential 0-based positions.",
            instance.reference,
        )
    for pin in view.pins:
        temporary = ET.Element("Pin")
        write_pin(temporary, pin)
        child = temporary[0]
        child.tag = "PortInstBus" if pin.bus else "PortInstScalar"
        definition = require_definition(child)
        dbid += 1000
        definition.attrib.pop("position")
        definition.set("dbId", str(dbid))
        definition.set("IsPlacedInstPin", "0")
        for item in child:
            if item.tag == "PinUserProp":
                item.tag = "PortInstUserProp"
            elif item.tag == "PinDisplayProp":
                item.tag = "PortInstDisplayProp"
        node.append(child)
    return dbid + 1000


def read_connection(
    node: ET.Element, symbols: tuple[Symbol, ...], cache: Cache | None = None
) -> Connection:
    reader = Reader(node)
    locator(reader)
    library = reader.text("libName")
    symbol_name, name = reader.text("symbolName"), reader.text("name")
    at, rotation, mirror = (
        reader.point("locX", "locY"),
        reader.integer("rotation") * 90,
        reader.boolean("mirror"),
    )
    color = reader.integer("color", 48)
    from plaineda.native.capture.symbols import PIN_TYPES

    electrical = ElectricalType(
        enumeration(
            tuple(str(value) for value in PIN_TYPES),
            reader.integer("type", 4),
            f"{node.tag}.type",
        )
    )
    role = next(role for role, tag in CONNECTION_TAGS.items() if tag == node.tag)
    definition = (
        cache.select(symbol_name, str(role), library)
        if cache is not None
        else next(
            (
                symbol
                for symbol in symbols
                if symbol.name == symbol_name and str(symbol.role) == str(role)
            ),
            None,
        )
    )
    if definition is None:
        raise PlainEDAError(
            "REFERENCE_NOT_FOUND", "Missing semantic connector definition.", symbol_name
        )
    props = read_properties(reader, node.tag + "UserProp")
    displays = read_displays(reader, node.tag + "DisplayProp")
    keep_lower_right, page_count, page_number = False, 0, 0
    detail, error, strlocation = "", "", ""
    if role == ConnectionRole.TITLEBLOCK:
        keep_text = read_scalar(reader, "KeepInLowerRightCorner", default="false")
        if keep_text not in ("true", "false"):
            raise PlainEDAError("INVALID_NATIVE_VALUE", "Invalid TitleBlock corner selection.")
        keep_lower_right = keep_text == "true"
        page_count = int(read_scalar(reader, "PageCount", attribute="count", default="0"))
        page_number = int(read_scalar(reader, "PageNumber", default="0"))
    elif role == ConnectionRole.ERC:
        detail = reader.text("detail", "").rstrip()
        error = reader.text("error", "").rstrip()
        strlocation = reader.text("strlocation", "").rstrip()
    reader.finish()
    return Connection(
        role,
        name,
        definition.id,
        at,
        rotation,
        mirror,
        props,
        displays,
        color,
        electrical,
        keep_lower_right,
        page_count,
        page_number,
        detail,
        error,
        strlocation,
    )


def write_connection(
    parent: ET.Element, value: Connection, symbols: tuple[Symbol, ...], dbid: int
) -> None:
    definition = next(symbol for symbol in symbols if symbol.id == value.definition)
    tag = CONNECTION_TAGS[value.role]
    from plaineda.native.capture.symbols import PIN_TYPES

    extra: dict[str, str | int | bool] = {}
    if value.role == ConnectionRole.PORT:
        extra["type"] = PIN_TYPES.index(value.electrical)
    elif value.role == ConnectionRole.ERC:
        if value.detail:
            extra["detail"] = value.detail
        if value.error:
            extra["error"] = value.error
        if value.strlocation:
            extra["strlocation"] = value.strlocation
    if (
        value.role in {ConnectionRole.GLOBAL, ConnectionRole.OFFPAGE}
        and value.electrical != "passive"
    ):
        raise PlainEDAError(
            "CAPTURE_CONNECTION_ELECTRICAL_UNSUPPORTED",
            "Capture only supports electrical direction on hierarchical Port connections.",
            f"{value.role.value}:{value.name}",
        )
    node = element(
        parent,
        tag,
        dbId=dbid,
        name=value.name,
        symbolName=definition.name,
        libName=cache_source(definition),
        locX=value.at.x,
        locY=value.at.y,
        rotation=value.rotation // 90,
        mirror=value.mirror,
        color=value.color,
        **extra,
    )
    if value.role == ConnectionRole.TITLEBLOCK:
        element(node, "KeepInLowerRightCorner", val="true" if value.keep_lower_right else "false")
        element(node, "PageCount", count=value.page_count)
        element(node, "PageNumber", val=value.page_number)
    write_properties(node, tag + "UserProp", value.properties)
    write_displays(node, tag + "DisplayProp", value.displays)


def read_settings(reader: Reader) -> Table:
    settings: list[tuple[str, Value]] = []
    for tag, field in PAGE_SCALARS.items():
        node = reader.one(tag)
        if node is None:
            continue
        item = Reader(node)
        attribute = "count" if tag in {"HorizontalCount", "VerticalCount"} else "val"
        value: Value = item.text(attribute) if tag == "PageSize" else item.integer(attribute)
        item.finish()
        settings.append((field, value))
    size = reader.one("PageSizeInfo")
    if size is not None:
        item = Reader(size)
        settings.extend(
            (field, item.integer(attribute))
            for attribute, field in (
                ("width", "width"),
                ("height", "height"),
                ("IsMetric", "metric"),
                ("PinToPin", "pin_spacing"),
            )
        )
        item.finish()
    for tag, field in (("OuterBorderMagin", "outer_margin"), ("InnerBorderMargin", "inner_margin")):
        node = reader.one(tag)
        if node is not None:
            item = Reader(node)
            at = item.point("x", "y")
            item.finish()
            settings.append((field, (at.x, at.y)))
    for tag, field in (("Font", "font"), ("LabelFont", "label_font")):
        node = reader.one(tag)
        if node is not None:
            settings.append((field, font_data(read_font(node))))
    from plaineda.capture.defaults import page_state

    return page_state(Table(tuple(sorted(settings))))


def write_settings(parent: ET.Element, settings: Table) -> None:
    from plaineda.capture.defaults import effective_page

    settings = effective_page(settings)
    allowed = {
        *PAGE_SCALARS.values(),
        "width",
        "height",
        "metric",
        "pin_spacing",
        "outer_margin",
        "inner_margin",
        "font",
        "label_font",
    }
    from plaineda.symbol.model import fields, point

    fields(settings, allowed, "Page.settings")
    for tag, field in PAGE_SCALARS.items():
        if settings.get(field) is not None:
            element(
                parent,
                tag,
                **{
                    "count"
                    if tag in {"HorizontalCount", "VerticalCount"}
                    else "val": settings.require(field)
                },
            )
    if settings.get("width") is not None:
        element(
            parent,
            "PageSizeInfo",
            width=integer(settings.require("width")),
            height=integer(settings.require("height")),
            IsMetric=integer(settings.get("metric", 0)),
            PinToPin=integer(settings.get("pin_spacing", 100)),
        )
    for tag, field in (("OuterBorderMagin", "outer_margin"), ("InnerBorderMargin", "inner_margin")):
        if settings.get(field) is not None:
            at = point(settings.require(field))
            element(parent, tag, x=at.x, y=at.y)
    for tag, field in (("Font", "font"), ("LabelFont", "label_font")):
        if settings.get(field) is not None:
            write_font(parent, tag, font_from_data(table(settings.require(field))))


def read_page(
    node: ET.Element,
    group: str,
    symbols: tuple[Symbol, ...],
    topology: TopologyObservation | None = None,
    cache: Cache | None = None,
    titleblock_locators: dict[str, int] | None = None,
) -> tuple[Page, dict[str, str]]:
    reader = Reader(node)
    name = reader.text("name")
    settings = read_settings(reader)
    reader.one("PageDateTime")  # Save dates are native ephemeral state.
    props = read_properties(reader, "PageUserProp")
    instances: list[Instance] = []
    locators: dict[str, str] = {}
    for child in reader.take("PartInst"):
        instance, dbid = read_instance(child, symbols, cache)
        instances.append(instance)
        locators[dbid] = instance.key
    for child in reader.take("DrawnInst"):
        instance, dbid = read_local_instance(child)
        instances.append(instance)
        locators[dbid] = instance.key
    wires: list[Wire] = []
    for net_tag in ("NetScalar", "NetBus"):
        net_nodes = [(node, False) for node in reader.take(net_tag)]
        while net_nodes:
            net_node, is_member = net_nodes.pop(0)
            net_reader = Reader(net_node)
            selected_tag = "WireBus" if net_node.tag == "NetBus" else "WireScalar"
            net_name = net_reader.text("name")
            for attribute in ("NetColor", "NetLineStyle", "NetLineWidth"):
                net_reader.integer(attribute)
            group_wires = tuple(read_wire(wire_node) for wire_node in net_reader.take(selected_tag))
            wires.extend(group_wires)
            if net_name and net_name not in {
                alias.name for wire in group_wires for alias in wire.aliases
            }:
                facts = (
                    ()
                    if topology is None
                    else tuple(
                        fact
                        for fact in topology.wires
                        if fact.scene == group
                        and fact.page == name
                        and any({fact.start, fact.end} == set(wire.points) for wire in group_wires)
                    )
                )
                member_provenance = (
                    is_member
                    and topology is not None
                    and any(
                        member.scene == group
                        and member.page == name
                        and member.effective_name == net_name
                        and not member.authored_name
                        and not member.non_group_override
                        for member in topology.members
                    )
                )
                # A wire "Net Name" user property is the Dbo authored net name.
                property_provenance = (
                    bool(facts)
                    and any(wire.properties.get("Net Name") == net_name for wire in group_wires)
                    and all(
                        fact.effective_name == net_name
                        and fact.authored_name == net_name
                        and not fact.non_group_override
                        for fact in facts
                    )
                )
                if (
                    not member_provenance
                    and not property_provenance
                    and (
                        not facts
                        or any(
                            fact.effective_name != net_name
                            or fact.computed_name != net_name
                            or fact.authored_name
                            or fact.non_group_override
                            for fact in facts
                        )
                    )
                ):
                    raise PlainEDAError(
                        "CAPTURE_NET_PROVENANCE_REQUIRED",
                        "A native Net name requires Dbo authored/computed provenance; "
                        "its spelling cannot establish ownership.",
                        net_name,
                    )
            net_nodes.extend((child, True) for child in net_reader.take("NetScalar"))
            net_reader.finish()
    connections: list[Connection] = []
    tb_index = 0
    for tag in CONNECTION_TAGS.values():
        for child in reader.take(tag):
            if tag == "TitleBlock" and titleblock_locators is not None:
                defn = child.find("Defn")
                if defn is not None and defn.get("dbId"):
                    titleblock_locators[defn.attrib["dbId"]] = tb_index
                tb_index += 1
            connections.append(read_connection(child, symbols, cache))
    graphics = tuple(read_page_graphic(child) for tag in GRAPHIC_TAGS for child in reader.take(tag))
    labels = tuple(
        read_label(child)
        for child in [*reader.take("CommentText"), *reader.take("GraphicCommentTextInst")]
    )
    entries: list[BusEntry] = []
    for child in reader.take("BusEntry"):
        item = Reader(child)
        locator(item)
        start, end, entry_name = (
            item.point("busX", "busY"),
            item.point("endX", "endY"),
            read_properties(item, "BusEntryUserProp"),
        )
        displays = read_displays(item, "BusEntryDisplayProp")
        item.finish()
        entries.append(BusEntry(start, end, entry_name, displays))
    from plaineda.native.capture.images import read as read_image

    images = tuple(
        read_image(item) for item in [*reader.take("Bitmap"), *reader.take("GraphicBitMapInst")]
    )
    reader.finish()
    page_id = (
        f"#{len(group)}:{group}/{name}"
        if "/" in group or "/" in name or group.startswith("#")
        else f"{group}/{name}"
    )
    return Page(
        page_id,
        name,
        tuple(instances),
        tuple(wires),
        tuple(connections),
        graphics,
        labels,
        tuple(entries),
        settings,
        props,
        images=images,
    ), locators


def read_design(path: Path, topology: TopologyObservation | None = None) -> Schematic:
    reader = Reader(parse(path, "Design"))
    reader.text("DesignExportVersion")
    name = Path(reader.text("name").replace("\\", "/")).stem or "schematic"
    root_name = reader.text("rootName", "main")
    object_type = reader.text("objectType", "SCHEMATIC")
    if object_type != "SCHEMATIC":
        raise PlainEDAError(
            "CAPTURE_DESIGN_TYPE_UNSUPPORTED", "Only Schematic DSNs are supported.", object_type
        )
    reader.boolean("useExplicitDbId")
    reader.one("DesignDateTime")
    defaults = read_defaults(reader.one("DefaultValues"), "schematic")
    properties = read_properties(reader, "DesignUserProp")
    cache = reader.one("Cache")
    symbols: tuple[Symbol, ...] = ()
    native_cache = Cache(())
    if cache is not None:
        cache_reader = Reader(cache)
        from plaineda.native.capture.cache import read as read_cache

        native_cache = read_cache(
            tuple(
                child
                for tag in ("Package", *ROLE_TAGS.values())
                for child in cache_reader.take(tag)
            )
        )
        symbols = native_cache.symbols
        cache_reader.finish()
    cache_capabilities(symbols)
    pages: list[Page] = []
    scenes: list[Scene] = []
    locators: dict[tuple[str, str], tuple[str, str]] = {}
    tb_locators: dict[tuple[str, str], tuple[str, int]] = {}
    for scene in reader.take("Schematic"):
        scene_reader = Reader(scene)
        group = scene_reader.text("name")
        scene_reader.one("MaxDbId")
        scene_reader.one("SchematicDateTime")
        membership: list[str] = []
        for child in scene_reader.take("Page"):
            page_tbs: dict[str, int] = {}
            page, page_locators = read_page(child, group, symbols, topology, native_cache, page_tbs)
            pages.append(page)
            membership.append(page.id)
            locators.update(((group, dbid), (page.id, ref)) for dbid, ref in page_locators.items())
            tb_locators.update(((group, dbid), (page.id, idx)) for dbid, idx in page_tbs.items())
        scene_reader.finish()
        scenes.append(Scene(group, tuple(membership)))
    occurrences = reader.one("Occurrences")
    cis = reader.one("CIS")
    reader.finish()
    value = Schematic(
        name,
        name,
        tuple(pages),
        tuple(symbols),
        root_name,
        defaults,
        properties,
        scenes=tuple(scenes),
    )
    from plaineda.native.capture.cis import verify_default
    from plaineda.native.capture.occurrences import read as read_occurrences

    if cis is not None:
        from plaineda.schematic.model import primitive_for

        instances = {
            (page.id, instance.key): instance.reference
            for page in value.pages
            for instance in page.instances
            if primitive_for(instance, value)
        }
        references: dict[str, str] = {}
        owners: dict[str, tuple[str, str]] = {}
        for (_, dbid), instance_key in locators.items():
            if instance_key in instances:
                if dbid in owners and owners[dbid] != instance_key:
                    raise PlainEDAError(
                        "CAPTURE_CIS_STATE_UNSUPPORTED",
                        "Native occurrence ownership is ambiguous.",
                        "CIS",
                    )
                owners[dbid] = instance_key
                references[dbid] = instances[instance_key]
        verify_default(cis, occurrences, references)

    return replace(
        value, occurrence_overrides=read_occurrences(occurrences, value, locators, tb_locators)
    )


def write_design(value: Schematic, path: Path) -> None:
    try:
        definitions = value.definitions
    except PlainEDAError as exc:
        if exc.diagnostic.code == "REFERENCE_AMBIGUOUS":
            raise PlainEDAError(
                "CAPTURE_PAGE_PRIVATE_SYMBOL_SCOPE_UNSUPPORTED",
                "Capture DSN cache cannot materialize distinct Page-private Symbols "
                "with the same id.",
                exc.diagnostic.location,
            ) from exc
        raise
    cache_capabilities(definitions)
    compile_connectivity(value)
    root = ET.Element(
        "Design",
        {
            "xmlns:xsd": "http://www.w3.org/2001/XMLSchema",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:noNamespaceSchemaLocation": "dsn.xsd",
        },
    )
    ET.SubElement(
        root,
        "Defn",
        {
            "DesignExportVersion": "1.0",
            "name": value.name,
            "rootName": value.root,
            "objectType": "SCHEMATIC",
            "useExplicitDbId": "1",
        },
    )
    write_defaults(root, value.defaults, "schematic")
    write_properties(root, "DesignUserProp", value.properties)
    cache = element(root, "Cache")
    for symbol in value.definitions:
        write_symbol(cache, symbol)
        definition = require_definition(cache[-1])
        definition.set("sourceLibName", cache_source(symbol))
    dbid = 9000000
    instance_locators: dict[tuple[str, str], int] = {}
    tb_locators: dict[tuple[str, int], int] = {}
    for membership in value.memberships:
        scene = element(root, "Schematic", name=membership.name)
        for page in value.pages:
            if page.id not in membership.pages:
                continue
            node = element(scene, "Page", name=page.name)
            write_settings(node, page.settings)
            write_properties(node, "PageUserProp", page.properties)
            for instance in page.instances:
                instance_locators[(page.id, instance.key)] = dbid
                dbid = write_instance(node, instance, value.definitions, dbid)
            tb_index = 0
            for connection in page.connections:
                if connection.role == ConnectionRole.TITLEBLOCK:
                    tb_locators[(page.id, tb_index)] = dbid
                    tb_index += 1
                write_connection(node, connection, value.definitions, dbid)
                dbid += 1000
            for wire in split_wires(page, value.definitions):
                # Derived net groups are materialization, not canonical membership authority.
                net = element(
                    node,
                    "NetBus" if wire.bus else "NetScalar",
                    name="",
                    NetColor=wire.color,
                    NetLineStyle=line_style_code(wire.style),
                    NetLineWidth=wire.width,
                )
                dbid = write_wire(net, wire, dbid)
            for entry in page.bus_entries:
                entry_node = element(
                    node,
                    "BusEntry",
                    busX=entry.start.x,
                    busY=entry.start.y,
                    endX=entry.end.x,
                    endY=entry.end.y,
                )
                write_properties(entry_node, "BusEntryUserProp", entry.properties)
                write_displays(entry_node, "BusEntryDisplayProp", entry.displays)
            for graphic in page.graphics:
                dbid = write_page_graphic(node, graphic, dbid)
            for label in page.labels:
                write_label(node, label)
            from plaineda.native.capture.images import write as write_image

            for image in page.images:
                write_image(node, image, tag="GraphicBitMapInst")
    # XMATIC binds the root schematic when processing Occurrences. An empty
    # generated container is necessary even when there are no authored overrides.
    from plaineda.native.capture.occurrences import write as write_occurrences

    # Explicit-id DSN import also requires IDs for presentation children. Missing
    # display IDs cause XMATIC to emit ParserError after partially saving a DSN.
    for tag in (
        "PartInstDisplayProp",
        "PortInstDisplayProp",
        "WireDisplayProp",
        "GlobalDisplayProp",
        "OffPageConnectorDisplayProp",
        "PortDisplayProp",
        "TitleBlockDisplayProp",
        "ERCDisplayProp",
        "BookMarkDisplayProp",
        "BusEntryDisplayProp",
        "DrawnInstDisplayProp",
        "GraphicCommentTextInst",
        "GraphicBitMapInst",
    ):
        for display in root.iter(tag):
            definition = require_definition(display)
            definition.set("dbId", str(dbid))
            if tag == "DrawnInstDisplayProp":
                definition.set("useredit", "0")
            dbid += 1000
    write_occurrences(root, value, instance_locators, tb_locators)
    save(root, path)
