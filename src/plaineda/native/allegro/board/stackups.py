"""Bounded named stackups and a single named straight-edge polygon Zone.

PRIMARY retains the profile's TOP/BOTTOM conductive order. A secondary stackup
contains TOP only; native AIR/FR4 defaults are verified by residual replay rather
than serialized as authored material declarations. All Zone values are read live.
"""

from decimal import Decimal
from fractions import Fraction
from typing import cast

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Geometry, Line, Path, Point
from plaineda.core.values import Units, decimal_text
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.contacts import numeric, related
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.skill import literal, string

FUNCTIONS = (
    "axlXSectionCreate",
    "axlXSectionCreateStackup",
    "axlXSectionAssign",
    "axlZoneCreate",
    "axlZoneSet",
)
MAX_ZONE_BOUNDARY_SEGMENTS = 512


def invalid(message: str, location: str = "technology.stackups") -> PlainEDAError:
    return PlainEDAError("BOARD_NATIVE_STACKUP_UNCLASSIFIED", message, location)


def _cross(a: Point, b: Point, c: Point) -> Fraction:
    return (Fraction(b.x) - Fraction(a.x)) * (Fraction(c.y) - Fraction(a.y)) - (
        Fraction(b.y) - Fraction(a.y)
    ) * (Fraction(c.x) - Fraction(a.x))


def _on_segment(a: Point, b: Point, point: Point) -> bool:
    return min(a.x, b.x) <= point.x <= max(a.x, b.x) and min(a.y, b.y) <= point.y <= max(a.y, b.y)


def _intersects(a: Point, b: Point, c: Point, d: Point) -> bool:
    first, second = _cross(a, b, c), _cross(a, b, d)
    third, fourth = _cross(c, d, a), _cross(c, d, b)
    return (
        ((first > 0 > second) or (second > 0 > first))
        and ((third > 0 > fourth) or (fourth > 0 > third))
        or (first == 0 and _on_segment(a, b, c))
        or (second == 0 and _on_segment(a, b, d))
        or (third == 0 and _on_segment(c, d, a))
        or (fourth == 0 and _on_segment(c, d, b))
    )


def simple_polygon(boundary: Geometry) -> bool:
    if (
        not isinstance(boundary, Path)
        or not boundary.closed
        or len(boundary.segments) < 3
        or len(boundary.segments) > MAX_ZONE_BOUNDARY_SEGMENTS
        or any(not isinstance(segment, Line) for segment in boundary.segments)
    ):
        return False
    vertices = tuple(segment.start for segment in boundary.segments)
    count = len(vertices)
    if len(set(vertices)) != count:
        return False
    from fractions import Fraction

    area_twice = sum(
        (Fraction(segment.start.x) * Fraction(segment.end.y))
        - (Fraction(segment.end.x) * Fraction(segment.start.y))
        for segment in boundary.segments
    )
    if area_twice == 0:
        return False
    for index, vertex in enumerate(vertices):
        previous, following = vertices[index - 1], vertices[(index + 1) % count]
        incoming = (
            Fraction(vertex.x) - Fraction(previous.x),
            Fraction(vertex.y) - Fraction(previous.y),
        )
        outgoing = (
            Fraction(following.x) - Fraction(vertex.x),
            Fraction(following.y) - Fraction(vertex.y),
        )
        if incoming[0] * outgoing[1] == incoming[1] * outgoing[0] and (
            incoming[0] * outgoing[0] + incoming[1] * outgoing[1] < 0
        ):
            return False
    for first in range(count):
        a, b = vertices[first], vertices[(first + 1) % count]
        for second in range(first + 1, count):
            if second == first + 1 or (first == 0 and second == count - 1):
                continue
            c, d = vertices[second], vertices[(second + 1) % count]
            if _intersects(a, b, c, d):
                return False
    return True


def validate(technology: m.BoardTechnology) -> None:
    primary = next(
        (stack for stack in technology.effective_stackups if stack.name == "PRIMARY"), None
    )
    secondary = tuple(stack for stack in technology.effective_stackups if stack.name != "PRIMARY")
    if (
        primary is None
        or len(primary.layers) < 2
        or primary.layers[0] != "TOP"
        or primary.layers[-1] != "BOTTOM"
        or len(secondary) > 1
    ):
        raise invalid(
            "This profile requires PRIMARY ordered TOP/BOTTOM with up to four internal "
            "signal or plane conductors, plus its characterized optional secondary stackup."
        )
    if len(primary.layers) > 2 and secondary:
        raise invalid("A multilayer PRIMARY cannot be combined with a secondary stackup yet.")
    if secondary and secondary[0].layers != ("TOP",):
        raise invalid("The characterized secondary stackup contains TOP only.", secondary[0].name)
    if technology.zones and not secondary:
        raise invalid("The characterized Zone route includes one named TOP-only secondary stackup.")
    if len(technology.zones) > 1:
        raise invalid("Overlapping or multiple rigid-flex Zones are not yet characterized.")
    for zone in technology.zones:
        if zone.name is None:
            raise PlainEDAError(
                "BOARD_NATIVE_ZONE_NAME_REQUIRED",
                "This native profile requires an explicit Zone name; omitted-name provenance "
                "has no characterized native transport.",
                "technology.zones.name",
            )
        if not simple_polygon(zone.boundary):
            raise invalid(
                "This profile supports a simple straight-edge Zone boundary.",
                "technology.zones",
            )


def _internal_layer_attrs(layer: m.Layer) -> str:
    attrs: list[str] = []
    if layer.thickness is not None:
        attrs.append(f"?thickness {literal(layer.thickness)}")
    if layer.width is not None:
        attrs.append(f"?width {literal(layer.width)}")
    if layer.conductivity is not None:
        attrs.append(f"?conductivity {literal(f'{decimal_text(layer.conductivity)} mho/cm')}")
    if layer.si_ignore is not None:
        attrs.append(f"?siIgnore {literal(layer.si_ignore)}")
    if layer.embedded is not None:
        if layer.embedded not in (False, True, "NOT_EMBEDDED", "BODY_UP", "BODY_DOWN"):
            raise PlainEDAError(
                "BOARD_INVALID_TECHNOLOGY", f"Unknown embedded enum: {layer.embedded}"
            )
        if layer.embedded == "BODY_DOWN":
            val = "BODY_DOWN"
        elif layer.embedded in (True, "BODY_UP"):
            val = "BODY_UP"
        else:
            val = "NOT_EMBEDDED"
        attrs.append(f"?embedded {string(val)}")
    if layer.etch_factor is not None:
        attrs.append(f"?etchFactor {literal(layer.etch_factor)}")
    if layer.coupling is not None:
        attrs.append(f"?diffCouplingType {string('EDGE') if layer.coupling > 0 else 'nil'}")
    if layer.spacing is not None:
        attrs.append(f"?diffSpacing {literal(layer.spacing)}")
    if layer.frequency is not None:
        attrs.append(f"?freqDepFile {string(decimal_text(layer.frequency))}")
    if layer.shield is not None:
        attrs.append(f"?shield {literal(layer.shield)}")
    return (" " + " ".join(attrs)) if attrs else ""


def plan(technology: m.BoardTechnology, units: Units) -> tuple[str, ...]:
    validate(technology)
    lines: list[str] = []
    primary = next(stack for stack in technology.effective_stackups if stack.name == "PRIMARY")
    layers = {layer.name: layer for layer in technology.effective_layers}
    for layer in primary.layers[1:-1]:
        definition = layers.get(layer)
        if definition is None or definition.function not in {
            m.LayerFunction.SIGNAL,
            m.LayerFunction.PLANE,
            m.LayerFunction.DIELECTRIC,
        }:
            raise invalid(
                "An internal stackup layer has no supported signal, plane, or dielectric owner.",
                layer,
            )
        extra = _internal_layer_attrs(definition)
        if definition.function is m.LayerFunction.DIELECTRIC:
            material = definition.material or "FR-4"
            lines.extend(
                (
                    "(setq pedaInternalDielectric (axlXSectionModify "
                    f'?name {string(layer)} ?layerType "DIELECTRIC" '
                    f"?material {string(material)}{extra}))",
                    "(unless (axlXSectionCreate nil 'bottom pedaInternalDielectric) "
                    '(error "BOARD_INTERNAL_DIELECTRIC_CREATE_FAILED"))',
                )
            )
            continue
        layer_type = "PLANE" if definition.function is m.LayerFunction.PLANE else "CONDUCTOR"
        material = definition.material or "COPPER"
        lines.extend(
            (
                "(setq pedaInternalConductor (axlXSectionModify "
                f"?name {string(layer)} ?layerType {string(layer_type)} "
                f"?material {string(material)}{extra}))",
                "(unless (axlXSectionCreate nil 'bottom pedaInternalConductor) "
                '(error "BOARD_INTERNAL_CONDUCTOR_CREATE_FAILED"))',
                "(setq pedaInternalDielectric (axlXSectionModify "
                '?layerType "DIELECTRIC" ?material "FR-4"))',
                "(unless (axlXSectionCreate nil 'bottom pedaInternalDielectric) "
                '(error "BOARD_INTERNAL_DIELECTRIC_CREATE_FAILED"))',
            )
        )
    for stack in technology.stackups:
        if stack.name == "PRIMARY":
            continue
        lines.append(
            f"(unless (axlXSectionCreateStackup {string(stack.name)}) "
            '(error "BOARD_STACKUP_CREATE_FAILED"))'
        )
        for layer in stack.layers:
            lines.append(
                f"(unless (axlXSectionAssign {string(stack.name)} {string(layer)}) "
                '(error "BOARD_STACKUP_ASSIGN_FAILED"))'
            )
    for zone in technology.zones:
        lines.extend(path_program(cast(Path, zone.boundary), Decimal(0), units))
        lines.extend(
            (
                "(setq pedaZoneOpen (axlDBCreateOpenShape pedaPath nil "
                '"RIGID FLEX/ZONE_OUTLINE" nil nil))',
                '(unless pedaZoneOpen (error "BOARD_ZONE_OPEN_FAILED"))',
                "(setq pedaZoneOutline (car (axlDBCreateCloseShape pedaZoneOpen t)))",
                '(unless pedaZoneOutline (error "BOARD_ZONE_OUTLINE_FAILED"))',
                f"(setq pedaZone (axlZoneCreate {string(cast(str, zone.name))} pedaZoneOutline))",
                '(unless pedaZone (error "BOARD_ZONE_CREATE_FAILED"))',
                f"(unless (axlZoneSet pedaZone 'stackup {string(zone.stackup)}) "
                '(error "BOARD_ZONE_STACKUP_FAILED"))',
            )
        )
        if zone.bend_radius is not None:
            lines.append(
                f"(unless (axlZoneSet pedaZone 'bendRadius {decimal_text(zone.bend_radius)}) "
                '(error "BOARD_ZONE_BEND_RADIUS_FAILED"))'
            )
    return tuple(lines)


def read(observed: Observation, units: Units) -> m.BoardTechnology:
    inventory = dict(observed.inventory)
    raw = inventory.get("board_stackups")
    if not isinstance(raw, tuple) or not raw:
        raise invalid("The native named-stackup inventory is incomplete.")
    stacks: list[m.Stackup] = []
    layer_functions: dict[str, m.LayerFunction] = {}
    for row in raw:
        if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
            raise invalid("An observed stackup record is unclassified.")
        names: list[str] = []
        for layer in related(row[1], observed):
            if layer.attributes.get("objType") != "xsection":
                raise invalid("A stackup member is not an observed XSection layer.")
            name = layer.attributes.get("name")
            if name is not None:
                if not isinstance(name, str) or not name:
                    raise invalid("An observed layer name is unclassified.")
                layer_type = layer.attributes.get("layerType")
                if layer_type not in {"CONDUCTOR", "PLANE", "DIELECTRIC"}:
                    raise invalid(
                        "A named stackup member is not a classified signal, plane, or "
                        "dielectric layer.",
                        name,
                    )
                function = (
                    m.LayerFunction.PLANE
                    if layer_type == "PLANE"
                    else m.LayerFunction.DIELECTRIC
                    if layer_type == "DIELECTRIC"
                    else m.LayerFunction.SIGNAL
                )
                previous = layer_functions.setdefault(name, function)
                if previous is not function:
                    raise invalid("A named conductor has conflicting signal/plane ownership.", name)
                names.append(name)
        stacks.append(m.Stackup(row[0], tuple(names)))
    zones: list[m.Zone] = []
    if "board_zone_index" not in inventory:
        raise invalid("The native Zone inventory is incomplete.", "technology.zones")
    for zone in related(inventory["board_zone_index"], observed):
        fields = zone.attributes
        if fields.get("objType") != "group" or fields.get("type") != "ZONE_GROUP":
            raise invalid("An observed Zone is not a Zone group.", zone.locator)
        stackup, name = fields.get("stackup"), fields.get("name")
        boundaries = related(fields.get("shapeBoundary"), observed)
        if not isinstance(stackup, str) or not isinstance(name, str) or len(boundaries) != 1:
            raise invalid("A Zone needs one explicit boundary, name and stackup.", zone.locator)
        if boundaries[0].attributes.get("layer") != "RIGID FLEX/ZONE_OUTLINE":
            raise invalid("The observed Zone outline is unclassified.", zone.locator)
        raw_bend = dict(fields.entries).get("bendRadius")
        bend_radius = numeric(raw_bend, units) if raw_bend is not None else None
        zones.append(
            m.Zone(
                stackup,
                geometry(boundaries[0], observed, units),
                bend_radius=bend_radius,
                name=name,
            )
        )
    # Sole factory PRIMARY is an implicit default. A nondefault named stackup
    # makes every membership and Zone explicit. Residual replay verifies all
    # unconsumed layer fields, generated keepouts and native Zone properties.
    if stacks == [m.Stackup("PRIMARY", ("TOP", "BOTTOM"))] and not zones:
        return m.BoardTechnology()
    primary_layers = next((stack.layers for stack in stacks if stack.name == "PRIMARY"), ())
    declared_layers = tuple(
        m.Layer(name, function=layer_functions[name])
        for name in primary_layers
        if name not in {"TOP", "BOTTOM"}
    )
    result = m.BoardTechnology(layers=declared_layers, stackups=tuple(stacks), zones=tuple(zones))
    validate(result)
    return result
