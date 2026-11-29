"""Convert the typed physical dimensions owned by an extracted Board."""

from __future__ import annotations

import decimal
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from fractions import Fraction
from math import isqrt

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.core.constraints import convert_cset_lengths
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import (
    Arc,
    Circle,
    Cubic,
    DrawingArc,
    DrawingGeometry,
    DrawingLine,
    DrawingPolyline,
    Ellipse,
    Geometry,
    Line,
    Path,
    Point,
)
from plaineda.core.source_graph import Inline, Ref
from plaineda.core.values import (
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    decimal_from_fraction,
    number,
)
from plaineda.footprint.constraints import cset_catalog
from plaineda.footprint.contacts import (
    Padstack,
    Pin,
    convert_contact_units,
    padstack_registry,
    pin_padstack,
)
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import convert_sources_units
from plaineda.native.allegro.board import copper as allegro_copper

POLICY_A = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")


@dataclass(frozen=True)
class ConvertedBoard:
    board: m.Board
    report: tuple[LengthConversion, ...]

    def report_document(self, source: Units, target: Units):
        from plaineda.core.document import freeze, table

        rows = tuple(
            table(
                freeze(
                    {
                        "owner": item.owner,
                        "field": item.field,
                        "observed": item.observed,
                        "observed_unit": item.observed_units.name,
                        "emitted": item.emitted,
                        "emitted_unit": item.emitted_units.name,
                        "difference_mm": item.difference_mm,
                        "count": item.count,
                        "quantized": item.quantized,
                        "quantization_rounding": item.quantization_rounding or "",
                        "quantization_evidence": item.quantization_evidence or "",
                    }
                )
            )
            for item in self.report
        )
        return table(
            freeze(
                {
                    "schema": "plaineda/length-conversion-report/1",
                    "source_units": source.name,
                    "source_accuracy": source.accuracy,
                    "target_units": target.name,
                    "target_accuracy": target.accuracy,
                    "converted_fields": len(rows),
                    "quantized_fields": sum(item.quantized for item in self.report),
                    "conversions": rows,
                }
            )
        )


class _Conversion:
    def __init__(self, source: Units, target: Units) -> None:
        self.source = source
        self.target = target
        self.report: list[LengthConversion] = []

    def length(self, value: Decimal, owner: str, field: str) -> Decimal:
        change = convert_length(
            value,
            self.source,
            self.target,
            owner=owner,
            field=field,
            quantization=POLICY_A,
        )
        self.report.append(change)
        return change.emitted

    def point(self, value: Point, owner: str, field: str = "at") -> Point:
        return Point(
            self.length(value.x, owner, field + ".x"),
            self.length(value.y, owner, field + ".y"),
        )

    def segment(self, value: Line | Arc | Cubic, owner: str, field: str) -> Line | Arc | Cubic:
        if isinstance(value, Line):
            return replace(
                value,
                start=self.point(value.start, owner, field + ".start"),
                end=self.point(value.end, owner, field + ".end"),
            )
        if isinstance(value, Arc):
            return replace(
                value,
                start=self.point(value.start, owner, field + ".start"),
                end=self.point(value.end, owner, field + ".end"),
                center=self.point(value.center, owner, field + ".center"),
            )
        return replace(
            value,
            start=self.point(value.start, owner, field + ".start"),
            control1=self.point(value.control1, owner, field + ".control1"),
            control2=self.point(value.control2, owner, field + ".control2"),
            end=self.point(value.end, owner, field + ".end"),
        )

    def geometry(self, value: Geometry, owner: str, field: str):
        if isinstance(value, Circle):
            return replace(
                value,
                center=self.point(value.center, owner, field + ".center"),
                radius=self.length(value.radius, owner, field + ".radius"),
            )
        return replace(
            value,
            segments=tuple(
                self.segment(segment, owner, f"{field}.segments[{index}]")
                for index, segment in enumerate(value.segments)
            ),
        )

    def drawing_geometry(self, value: DrawingGeometry, owner: str, field: str):
        if isinstance(value, Path | Circle):
            return self.geometry(value, owner, field)
        if isinstance(value, DrawingLine):
            return replace(
                value,
                start=self.point(value.start, owner, field + ".start"),
                end=self.point(value.end, owner, field + ".end"),
            )
        if isinstance(value, DrawingArc):
            return replace(
                value,
                start=self.point(value.start, owner, field + ".start"),
                end=self.point(value.end, owner, field + ".end"),
                frame=tuple(
                    self.point(point, owner, f"{field}.frame[{index}]")
                    for index, point in enumerate(value.frame)
                ),
            )
        if isinstance(value, DrawingPolyline):
            return replace(
                value,
                points=tuple(
                    self.point(point, owner, f"{field}.points[{index}]")
                    for index, point in enumerate(value.points)
                ),
            )
        if isinstance(value, Ellipse):
            return replace(
                value,
                center=self.point(value.center, owner, field + ".center"),
                radius_x=self.length(value.radius_x, owner, field + ".radius_x"),
                radius_y=self.length(value.radius_y, owner, field + ".radius_y"),
            )
        return replace(
            value,
            minimum=self.point(value.minimum, owner, field + ".minimum"),
            maximum=self.point(value.maximum, owner, field + ".maximum"),
        )


def _area_root_on_grid(area: Fraction, units: Units, location: str, *, grid_role: str) -> Fraction:
    """Return the exact native length root for a square-unit area, without rounding."""
    if area < 0:
        raise PlainEDAError(
            "BOARD_AREA_SUPPRESS_UNREPRESENTABLE",
            "minimum_island_area cannot be represented by Allegro's non-negative length value.",
            location,
        )
    numerator_root = isqrt(area.numerator)
    denominator_root = isqrt(area.denominator)
    if (
        numerator_root * numerator_root != area.numerator
        or denominator_root * denominator_root != area.denominator
    ):
        raise PlainEDAError(
            "BOARD_AREA_SUPPRESS_UNREPRESENTABLE",
            "minimum_island_area must have an exact rational square root for Allegro's "
            "length-valued areaSuppress parameter.",
            location,
        )
    root = Fraction(numerator_root, denominator_root)
    ticks = root / Fraction(units.quantum)
    if ticks.denominator != 1:
        raise PlainEDAError(
            "BOARD_AREA_SUPPRESS_UNREPRESENTABLE",
            f"The exact square root of minimum_island_area is outside the {grid_role} Board "
            "grid; unit conversion will not round it.",
            location,
        )
    return root


def _convert_static_island_area(area: Decimal, source: Units, target: Units) -> Decimal:
    """Scale one static Board area exactly when both native length roots are on-grid."""
    source_area = Fraction(number(area))
    location = "technology.shape_static.minimum_island_area"
    _area_root_on_grid(source_area, source, location, grid_role="source")
    unit_ratio = Fraction(source.millimeters) / Fraction(target.millimeters)
    target_area = source_area * unit_ratio * unit_ratio
    _area_root_on_grid(target_area, target, location, grid_role="target")
    return number(decimal_from_fraction(target_area))


def _require_circular_arcs(geometry: Geometry, owner: str, *, converted: bool) -> None:
    """Fail closed when a Board copper arc is not a circle on its current grid."""
    if not isinstance(geometry, Path):
        return
    for index, segment in enumerate(geometry.segments):
        if not isinstance(segment, Arc):
            continue
        start_radius_squared = (Fraction(segment.start.x) - Fraction(segment.center.x)) ** 2 + (
            Fraction(segment.start.y) - Fraction(segment.center.y)
        ) ** 2
        end_radius_squared = (Fraction(segment.end.x) - Fraction(segment.center.x)) ** 2 + (
            Fraction(segment.end.y) - Fraction(segment.center.y)
        ) ** 2
        if start_radius_squared == end_radius_squared:
            continue
        if converted:
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_ARC_UNREPRESENTABLE",
                "Policy A quantization changes a Board copper arc's radius; unit conversion "
                "will not approximate the authored circular geometry.",
                f"{owner}.segments[{index}]",
                "Choose target units and accuracy that preserve both arc radii exactly.",
            )
        raise PlainEDAError(
            "BOARD_INVALID_COPPER_ARC",
            "Board copper arcs must have equal start and end radii before unit conversion.",
            f"{owner}.segments[{index}]",
        )


def convert_footprint(
    definition: m.FootprintDefinition, target: Units, *, source_only: bool = False
) -> tuple[m.FootprintDefinition, tuple[LengthConversion, ...]]:
    if isinstance(definition.relationship, Ref) or (
        not source_only and not isinstance(definition.relationship, Inline)
    ):
        raise PlainEDAError(
            "BOARD_SHARED_FOOTPRINT_UNIT_CONVERSION",
            "Unit conversion cannot rewrite a deliberately shared Footprint source.",
            definition.id.value,
            "Extract the Board's embedded Footprint as an owned source before conversion.",
        )
    footprint = definition.footprint
    if (
        source_only
        and footprint.snapshot is not None
        and any(edge.relationship in {"ref", "compose"} for edge in footprint.snapshot.edges)
    ):
        raise PlainEDAError(
            "BOARD_SHARED_FOOTPRINT_UNIT_CONVERSION",
            "Source-only Board conversion cannot flatten a Footprint Ref or composition.",
            definition.id.value,
            "Convert shared sources separately or make this Footprint's dimensional owners "
            "explicit.",
        )
    source = Sources.resolved(footprint)
    converted = convert_sources_units(source, target, default_quantization=POLICY_A)
    documents = dict(converted.sources.documents())
    section_values = tuple(
        replace(section, document=documents[section.name]) if section.name in documents else section
        for section in footprint.sections
    )
    recipes = {item.name: item.document(compact=False) for item in converted.sources.padstacks}
    padstack_values = tuple(
        replace(section, document=recipes[str(section.document.require("name"))])
        for section in footprint.padstacks
    )
    artwork_values = {item.id: item for item in converted.sources.artworks}
    artwork_paths = tuple(
        (path, artwork_values[artwork.id]) for path, artwork in footprint.artworks
    )
    result = replace(
        footprint,
        sections=section_values,
        padstacks=padstack_values,
        artworks=artwork_paths,
        masters=converted.sources.masters,
        inputs=(),
        snapshot=None,
        manifest_path=None,
    )
    rows = tuple(
        replace(item, owner=f"footprints[id={definition.id.value}].{item.owner}")
        for item in converted.report
    )
    relationship = definition.relationship if source_only else Inline(Table())
    return replace(definition, footprint=result, relationship=relationship), rows


def _convert_via_locator(
    conversion: _Conversion, value: m.ViaLocator, owner: str, field: str
) -> m.ViaLocator:
    """Convert a via locator coordinate."""
    return replace(value, at=conversion.point(value.at, owner, field + ".at"))


def _convert_dynamic_policy(
    conversion: _Conversion,
    value: m.DynamicFilletPolicy | None,
    owner: str,
    field: str,
) -> m.DynamicFilletPolicy | None:
    """Convert optional dynamic fillet policy lengths."""
    if value is None:
        return None
    return replace(
        value,
        radius=(
            conversion.length(value.radius, owner, field + ".radius")
            if value.radius is not None
            else None
        ),
        maximum_length=(
            conversion.length(value.maximum_length, owner, field + ".maximum_length")
            if value.maximum_length is not None
            else None
        ),
    )


def _convert_shape_policy(
    conversion: _Conversion,
    value: m.ShapePolicy | None,
    owner: str,
    field: str,
) -> m.ShapePolicy | None:
    """Convert shape policy clearances and validated static island area."""
    if value is None:
        return None
    minimum_island_area = value.minimum_island_area
    if value.minimum_island_area is not None:
        if owner == "technology" and field == "shape_static":
            minimum_island_area = _convert_static_island_area(
                value.minimum_island_area, conversion.source, conversion.target
            )
        else:
            raise PlainEDAError(
                "UNCLASSIFIED_DIMENSIONAL_FIELD",
                "Only technology.shape_static.minimum_island_area has an exact, "
                "characterized area conversion route.",
                f"{owner}.{field}.minimum_island_area",
            )
    updates = {
        name: (
            conversion.length(getattr(value, name), owner, f"{field}.{name}")
            if getattr(value, name) is not None
            else None
        )
        for name in ("clearance", "thermal_gap", "thermal_width", "hatch_pitch")
    }
    updates["minimum_island_area"] = minimum_island_area
    return replace(value, **updates)


def _convert_nested_definition(
    board: m.Board,
    definition: m.ModuleDefinition | m.ViaStructureDefinition,
    conversion: _Conversion,
    *,
    source_only: bool,
    module: bool,
) -> m.ModuleDefinition | m.ViaStructureDefinition:
    """Convert a nested Module or ViaStructure definition via the Board traversal."""
    # Module and ViaStructure contents use the same typed section models as
    # their containing Board. Reuse the complete Board traversal for those
    # nested owners instead of maintaining a second, inevitably partial list of
    # dimensional fields. These definitions are still not a native build route;
    # this only makes source conversion faithful for the modeled dimensions.
    nested_properties = replace(board.properties, values=(), assignments=(), groups=())
    nested = m.Board(
        definition.id,
        definition.id.value,
        conversion.source,
        technology=board.technology,
        logical=definition.logical,
        placement=(
            m.BoardPlacement(definition.components)
            if isinstance(definition, m.ModuleDefinition)
            else m.BoardPlacement()
        ),
        routing=definition.routing,
        copper=definition.copper,
        drawing=definition.drawing,
        properties=nested_properties,
        footprints=board.footprints,
        padstacks=board.padstacks,
    )
    converted = convert_board_units(nested, conversion.target, source_only=source_only)
    owner = (
        f"module_definitions[id={definition.id.value}]"
        if module
        else f"via_structure_definitions[id={definition.id.value}]"
    )
    shared_owner_prefixes = (
        "technology.",
        "padstacks.",
        "footprints[",
        "properties.definitions[",
    )
    conversion.report.extend(
        replace(row, owner=f"{owner}.{row.owner}")
        for row in converted.report
        if row.owner != "technology" and not row.owner.startswith(shared_owner_prefixes)
    )
    if isinstance(definition, m.ModuleDefinition):
        return replace(
            definition,
            components=converted.board.placement.components,
            logical=converted.board.logical,
            routing=converted.board.routing,
            copper=converted.board.copper,
            drawing=converted.board.drawing,
        )
    return replace(
        definition,
        logical=converted.board.logical,
        routing=converted.board.routing,
        copper=converted.board.copper,
        drawing=converted.board.drawing,
    )


def _convert_technology(
    conversion: _Conversion, technology: m.BoardTechnology
) -> m.BoardTechnology:
    """Convert Board stackup layers, zones, shape policies, and smoothing parameters."""
    layers = tuple(
        replace(
            layer,
            thickness=(
                conversion.length(layer.thickness, f"technology.layers[{layer.name}]", "thickness")
                if layer.thickness is not None
                else None
            ),
            width=(
                conversion.length(layer.width, f"technology.layers[{layer.name}]", "width")
                if layer.width is not None
                else None
            ),
            spacing=(
                conversion.length(layer.spacing, f"technology.layers[{layer.name}]", "spacing")
                if layer.spacing is not None
                else None
            ),
        )
        for layer in technology.layers
    )
    zones = tuple(
        replace(
            zone,
            boundary=conversion.geometry(
                zone.boundary, f"technology.zones[{zone.name or zone.stackup}]", "boundary"
            ),
            bend_radius=(
                conversion.length(
                    zone.bend_radius,
                    f"technology.zones[{zone.name or zone.stackup}]",
                    "bend_radius",
                )
                if zone.bend_radius is not None
                else None
            ),
        )
        for zone in technology.zones
    )
    return replace(
        technology,
        layers=layers,
        zones=zones,
        shape_dynamic=_convert_shape_policy(
            conversion, technology.shape_dynamic, "technology", "shape_dynamic"
        ),
        shape_static=_convert_shape_policy(
            conversion, technology.shape_static, "technology", "shape_static"
        ),
        dynamic_fillet=_convert_dynamic_policy(
            conversion, technology.dynamic_fillet, "technology", "dynamic_fillet"
        ),
        custom_smooth=(
            replace(
                technology.custom_smooth,
                radius=(
                    conversion.length(
                        technology.custom_smooth.radius, "technology", "custom_smooth.radius"
                    )
                    if technology.custom_smooth.radius is not None
                    else None
                ),
            )
            if technology.custom_smooth is not None
            else None
        ),
    )


def _convert_design(conversion: _Conversion, design: m.BoardDesign) -> m.BoardDesign:
    """Convert Board design origin and reference coordinates."""
    return replace(
        design,
        origin=(conversion.point(design.origin, "design", "origin") if design.origin else None),
        reference=(
            conversion.point(design.reference, "design", "reference") if design.reference else None
        ),
    )


def _convert_constraint_values(
    conversion: _Conversion, value: m.ConstraintValues, owner: str, field: str
) -> m.ConstraintValues:
    """Convert dimensional fields on a ConstraintValues record."""
    return replace(
        value,
        **{
            name: (
                conversion.length(getattr(value, name), owner, f"{field}.{name}")
                if getattr(value, name) is not None
                else None
            )
            for name in (
                "minimum_width",
                "maximum_width",
                "minimum_spacing",
                "minimum_line_to_pad",
                "maximum_length",
                "minimum_length",
            )
        },
    )


def _convert_constraints(
    conversion: _Conversion, constraints: m.BoardConstraints
) -> m.BoardConstraints:
    """Convert Board constraint sets, overrides, design values, regions, and csets."""
    sets = tuple(
        _convert_constraint_values(
            conversion, item, f"constraints.sets[{item.family}:{item.name}]", "values"
        )
        for item in constraints.sets
    )
    overrides = tuple(
        replace(
            item,
            values=_convert_constraint_values(
                conversion,
                item.values,
                f"constraints.overrides[{item.family}:{item.target}]",
                "values",
            ),
        )
        for item in constraints.overrides
    )
    design_values = tuple(
        replace(
            item,
            values=_convert_constraint_values(
                conversion, item.values, "constraints.design_values", "values"
            ),
        )
        for item in constraints.design_values
    )
    regions = tuple(
        replace(
            item,
            shapes=tuple(
                replace(
                    shape,
                    geometry=conversion.geometry(
                        shape.geometry,
                        f"constraints.regions[{item.name}].shapes[{index}]",
                        "geometry",
                    ),
                )
                for index, shape in enumerate(item.shapes)
            ),
        )
        for item in constraints.regions
    )
    if constraints.csets:
        converted, rows = convert_cset_lengths(
            constraints.csets,
            cset_catalog(),
            conversion.source,
            conversion.target,
            default_quantization=POLICY_A,
        )
        conversion.report.extend(replace(item, owner="constraints." + item.owner) for item in rows)
        constraints = replace(constraints, csets=converted)
    return replace(
        constraints,
        sets=sets,
        overrides=overrides,
        design_values=design_values,
        regions=regions,
    )


def _convert_logical(conversion: _Conversion, logical: m.BoardLogical) -> m.BoardLogical:
    """Convert differential pair gaps in the logical section."""
    return replace(
        logical,
        diff_pairs=tuple(
            replace(
                pair,
                gap=(
                    conversion.length(pair.gap, f"logical.diff_pairs[{pair.name}]", "gap")
                    if pair.gap is not None
                    else None
                ),
            )
            for pair in logical.diff_pairs
        ),
    )


def _convert_placement(conversion: _Conversion, placement: m.BoardPlacement) -> m.BoardPlacement:
    """Convert component, module, and via structure placement coordinates."""
    components = tuple(
        replace(
            component,
            at=conversion.point(component.at, f"placement.components[{component.refdes}]"),
        )
        for component in placement.components
    )
    modules = tuple(
        replace(
            occurrence, at=conversion.point(occurrence.at, f"placement.modules[{occurrence.name}]")
        )
        for occurrence in placement.modules
    )
    via_structures = tuple(
        replace(
            occurrence,
            at=conversion.point(
                occurrence.at, f"placement.via_structures[{occurrence.definition}]"
            ),
        )
        for occurrence in placement.via_structures
    )
    return replace(placement, components=components, modules=modules, via_structures=via_structures)


def _convert_route(conversion: _Conversion, route: m.Route, route_index: int) -> m.Route:
    """Convert one route's widths, segments, vias, and dynamic fillet policy."""
    owner = f"routing.routes[index={route_index},net={route.net}]"
    segments: list[m.RouteSegment] = []
    for index, item in enumerate(route.segments):
        field = f"segments[{index}]"
        if item.route_tab is not None:
            raise PlainEDAError(
                "UNCLASSIFIED_DIMENSIONAL_FIELD",
                "Unit conversion cannot safely rewrite an unclassified RouteTab GRAFT payload.",
                f"{owner}.{field}.route_tab",
            )
        taper = (
            replace(
                item.taper,
                end_width=conversion.length(
                    item.taper.end_width, owner, field + ".taper.end_width"
                ),
                length=(
                    conversion.length(item.taper.length, owner, field + ".taper.length")
                    if item.taper.length is not None
                    else None
                ),
            )
            if item.taper is not None
            else None
        )
        fillet = (
            replace(
                item.static_fillet,
                radius=conversion.length(
                    item.static_fillet.radius, owner, field + ".static_fillet.radius"
                ),
            )
            if item.static_fillet is not None
            else None
        )
        if isinstance(item.geometry, m.Arc):
            _require_circular_arcs(
                m.Path((item.geometry,)), f"{owner}.{field}.geometry", converted=False
            )
        converted_geom = conversion.segment(item.geometry, owner, field + ".geometry")
        if isinstance(converted_geom, m.Arc):
            _require_circular_arcs(
                m.Path((converted_geom,)), f"{owner}.{field}.geometry", converted=True
            )
        segments.append(
            replace(
                item,
                geometry=converted_geom,
                width=(
                    conversion.length(item.width, owner, field + ".width")
                    if item.width is not None
                    else None
                ),
                taper=taper,
                static_fillet=fillet,
            )
        )
    return replace(
        route,
        width=conversion.length(route.width, owner, "width"),
        segments=tuple(segments),
        start_via=(
            _convert_via_locator(conversion, route.start_via, owner, "start_via")
            if route.start_via
            else None
        ),
        end_via=(
            _convert_via_locator(conversion, route.end_via, owner, "end_via")
            if route.end_via
            else None
        ),
        dynamic_fillet=_convert_dynamic_policy(
            conversion, route.dynamic_fillet, owner, "dynamic_fillet"
        ),
    )


def _dist_point_to_segment_sq(p: Point, a: Point, b: Point) -> Decimal:
    dx = b.x - a.x
    dy = b.y - a.y
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return (p.x - a.x) * (p.x - a.x) + (p.y - a.y) * (p.y - a.y)
    t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / length_sq
    t = max(Decimal(0), min(Decimal(1), t))
    proj_x = a.x + t * dx
    proj_y = a.y + t * dy
    return (p.x - proj_x) * (p.x - proj_x) + (p.y - proj_y) * (p.y - proj_y)


def _segments_intersect(p1: Point, p2: Point, q1: Point, q2: Point) -> bool:
    def ccw(a: Point, b: Point, c: Point) -> Decimal:
        return (c.y - a.y) * (b.x - a.x) - (b.y - a.y) * (c.x - a.x)

    d1 = ccw(p1, p2, q1)
    d2 = ccw(p1, p2, q2)
    d3 = ccw(q1, q2, p1)
    d4 = ccw(q1, q2, p2)
    return bool(
        ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0))
        and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0))
    )


def _segment_distance_sq(p1: Point, p2: Point, q1: Point, q2: Point) -> Decimal:
    if _segments_intersect(p1, p2, q1, q2):
        return Decimal(0)
    return min(
        _dist_point_to_segment_sq(p1, q1, q2),
        _dist_point_to_segment_sq(p2, q1, q2),
        _dist_point_to_segment_sq(q1, p1, p2),
        _dist_point_to_segment_sq(q2, p1, p2),
    )


def _safe_sqrt(d: Decimal) -> Decimal:
    if d <= 0:
        return Decimal(0)
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, 60)
        ctx.traps[decimal.Inexact] = False
        ctx.traps[decimal.Rounded] = False
        return d.sqrt()


def _dist_sq(p1: Point, p2: Point) -> Decimal:
    dx = p1.x - p2.x
    dy = p1.y - p2.y
    return dx * dx + dy * dy


def _arc_radius(arc: Arc) -> Decimal:
    dx = arc.start.x - arc.center.x
    dy = arc.start.y - arc.center.y
    return _safe_sqrt(dx * dx + dy * dy)


def _point_touches_arc(p: Point, r: Decimal, arc: Arc, arc_w: Decimal) -> bool:
    threshold = r + arc_w / Decimal(2)
    r_arc = _arc_radius(arc)
    d_c_sq = _dist_sq(p, arc.center)
    if allegro_copper.point_in_arc_sector(p, arc):
        d_c = _safe_sqrt(d_c_sq)
        if abs(d_c - r_arc) <= threshold:
            return True
    if _dist_sq(p, arc.start) <= threshold * threshold:
        return True
    return _dist_sq(p, arc.end) <= threshold * threshold


def _line_touches_line(l1: Line, w1: Decimal, l2: Line, w2: Decimal) -> bool:
    threshold = (w1 + w2) / Decimal(2)
    min_x1 = min(l1.start.x, l1.end.x) - threshold
    max_x1 = max(l1.start.x, l1.end.x) + threshold
    min_y1 = min(l1.start.y, l1.end.y) - threshold
    max_y1 = max(l1.start.y, l1.end.y) + threshold
    min_x2 = min(l2.start.x, l2.end.x)
    max_x2 = max(l2.start.x, l2.end.x)
    min_y2 = min(l2.start.y, l2.end.y)
    max_y2 = max(l2.start.y, l2.end.y)
    if max_x2 < min_x1 or min_x2 > max_x1 or max_y2 < min_y1 or min_y2 > max_y1:
        return False
    return _segment_distance_sq(l1.start, l1.end, l2.start, l2.end) <= threshold * threshold


def _line_touches_arc(line: Line, line_w: Decimal, arc: Arc, arc_w: Decimal) -> bool:
    threshold = (line_w + arc_w) / Decimal(2)
    r_arc = _arc_radius(arc)
    # 1. Line endpoints to arc
    for p in (line.start, line.end):
        d = _safe_sqrt(_dist_sq(p, arc.center))
        if abs(d - r_arc) <= threshold and allegro_copper.point_in_arc_sector(p, arc):
            return True
        if (
            _dist_sq(p, arc.start) <= threshold * threshold
            or _dist_sq(p, arc.end) <= threshold * threshold
        ):
            return True
    # 2. Arc endpoints to line segment
    dx = line.end.x - line.start.x
    dy = line.end.y - line.start.y
    l_sq = dx * dx + dy * dy
    for ep in (arc.start, arc.end):
        if l_sq > 0:
            t = ((ep.x - line.start.x) * dx + (ep.y - line.start.y) * dy) / l_sq
            t_clamped = max(Decimal(0), min(Decimal(1), t))
            proj = Point(line.start.x + t_clamped * dx, line.start.y + t_clamped * dy)
            if _dist_sq(ep, proj) <= threshold * threshold:
                return True
    # 3. Projection of arc center to line segment
    if l_sq > 0:
        t = ((arc.center.x - line.start.x) * dx + (arc.center.y - line.start.y) * dy) / l_sq
        t_clamped = max(Decimal(0), min(Decimal(1), t))
        proj = Point(line.start.x + t_clamped * dx, line.start.y + t_clamped * dy)
        d_proj = _safe_sqrt(_dist_sq(proj, arc.center))
        if abs(d_proj - r_arc) <= threshold and allegro_copper.point_in_arc_sector(proj, arc):
            return True
        # 4. Secant intersections of line with arc circle
        fx = line.start.x - arc.center.x
        fy = line.start.y - arc.center.y
        b_coeff = Decimal(2) * (fx * dx + fy * dy)
        c_coeff = fx * fx + fy * fy - r_arc * r_arc
        disc = b_coeff * b_coeff - Decimal(4) * l_sq * c_coeff
        if disc >= 0:
            sqrt_disc = _safe_sqrt(disc)
            for t_sec in (
                (-b_coeff - sqrt_disc) / (Decimal(2) * l_sq),
                (-b_coeff + sqrt_disc) / (Decimal(2) * l_sq),
            ):
                if Decimal(0) <= t_sec <= Decimal(1):
                    p_sec = Point(line.start.x + t_sec * dx, line.start.y + t_sec * dy)
                    if allegro_copper.point_in_arc_sector(p_sec, arc):
                        return True
    return False


def _arc_touches_arc(a1: Arc, w1: Decimal, a2: Arc, w2: Decimal) -> bool:
    threshold = (w1 + w2) / Decimal(2)
    r1, r2 = _arc_radius(a1), _arc_radius(a2)
    dist_c = _safe_sqrt(_dist_sq(a1.center, a2.center))

    if dist_c <= threshold and abs(r1 - r2) <= threshold:
        if (
            allegro_copper.point_in_arc_sector(a1.start, a2)
            or allegro_copper.point_in_arc_sector(a1.end, a2)
            or allegro_copper.point_in_arc_sector(a2.start, a1)
            or allegro_copper.point_in_arc_sector(a2.end, a1)
        ):
            return True
        m1 = Point(
            a1.center.x + (a1.start.x - a1.center.x + a1.end.x - a1.center.x) / Decimal(2),
            a1.center.y + (a1.start.y - a1.center.y + a1.end.y - a1.center.y) / Decimal(2),
        )
        if allegro_copper.point_in_arc_sector(m1, a2):
            return True
        m2 = Point(
            a2.center.x + (a2.start.x - a2.center.x + a2.end.x - a2.center.x) / Decimal(2),
            a2.center.y + (a2.start.y - a2.center.y + a2.end.y - a2.center.y) / Decimal(2),
        )
        if allegro_copper.point_in_arc_sector(m2, a1):
            return True

    if dist_c > 0:
        ux = (a2.center.x - a1.center.x) / dist_c
        uy = (a2.center.y - a1.center.y) / dist_c
        if abs(dist_c - (r1 + r2)) <= threshold:
            p1 = Point(a1.center.x + r1 * ux, a1.center.y + r1 * uy)
            p2 = Point(a2.center.x - r2 * ux, a2.center.y - r2 * uy)
            if (
                allegro_copper.point_in_arc_sector(p1, a1)
                and allegro_copper.point_in_arc_sector(p2, a2)
            ):
                return True
        if abs(r1 - r2 - dist_c) <= threshold:
            p1 = Point(a1.center.x + r1 * ux, a1.center.y + r1 * uy)
            p2 = Point(a2.center.x + r2 * ux, a2.center.y + r2 * uy)
            if (
                allegro_copper.point_in_arc_sector(p1, a1)
                and allegro_copper.point_in_arc_sector(p2, a2)
            ):
                return True
        if abs(r2 - r1 - dist_c) <= threshold:
            p1 = Point(a1.center.x - r1 * ux, a1.center.y - r1 * uy)
            p2 = Point(a2.center.x - r2 * ux, a2.center.y - r2 * uy)
            if (
                allegro_copper.point_in_arc_sector(p1, a1)
                and allegro_copper.point_in_arc_sector(p2, a2)
            ):
                return True

    if dist_c > 0 and abs(r1 - r2) <= dist_c <= r1 + r2:
        a = (r1 * r1 - r2 * r2 + dist_c * dist_c) / (Decimal(2) * dist_c)
        h_sq = r1 * r1 - a * a
        if h_sq >= 0:
            h = _safe_sqrt(h_sq)
            ux = (a2.center.x - a1.center.x) / dist_c
            uy = (a2.center.y - a1.center.y) / dist_c
            p_mid_x = a1.center.x + a * ux
            p_mid_y = a1.center.y + a * uy
            p_sec1 = Point(p_mid_x - h * uy, p_mid_y + h * ux)
            p_sec2 = Point(p_mid_x + h * uy, p_mid_y - h * ux)
            if (
                allegro_copper.point_in_arc_sector(p_sec1, a1)
                and allegro_copper.point_in_arc_sector(p_sec1, a2)
            ):
                return True
            if (
                allegro_copper.point_in_arc_sector(p_sec2, a1)
                and allegro_copper.point_in_arc_sector(p_sec2, a2)
            ):
                return True

    return False


def _line_touches_circle(line: Line, line_w: Decimal, circle: Circle) -> bool:
    threshold = circle.radius + line_w / Decimal(2)
    return _dist_point_to_segment_sq(circle.center, line.start, line.end) <= threshold * threshold


def _arc_touches_circle(arc: Arc, arc_w: Decimal, circle: Circle) -> bool:
    return _point_touches_arc(circle.center, circle.radius, arc, arc_w)


def _circle_touches_circle(c1: Circle, c2: Circle) -> bool:
    threshold = c1.radius + c2.radius
    return _dist_sq(c1.center, c2.center) <= threshold * threshold


def _element_touches_path(g: Line | Arc | Circle | Path, w: Decimal, p: Path) -> bool:
    for seg in p.segments:
        if isinstance(seg, (Line, Arc)) and _elements_touch(g, w, seg, Decimal(0)):
            return True
    if isinstance(g, (Line, Arc)):
        if allegro_copper.contains(g.start, p) or allegro_copper.contains(g.end, p):
            return True
    elif isinstance(g, Circle) and allegro_copper.contains(g.center, p):
        return True
    return False


def _elements_touch(
    g1: Line | Arc | Circle | Path,
    w1: Decimal,
    g2: Line | Arc | Circle | Path,
    w2: Decimal,
) -> bool:
    if isinstance(g1, Line) and isinstance(g2, Line):
        return _line_touches_line(g1, w1, g2, w2)
    if isinstance(g1, Line) and isinstance(g2, Arc):
        return _line_touches_arc(g1, w1, g2, w2)
    if isinstance(g1, Arc) and isinstance(g2, Line):
        return _line_touches_arc(g2, w2, g1, w1)
    if isinstance(g1, Arc) and isinstance(g2, Arc):
        return _arc_touches_arc(g1, w1, g2, w2)
    if isinstance(g1, Line) and isinstance(g2, Circle):
        return _line_touches_circle(g1, w1, g2)
    if isinstance(g1, Circle) and isinstance(g2, Line):
        return _line_touches_circle(g2, w2, g1)
    if isinstance(g1, Arc) and isinstance(g2, Circle):
        return _arc_touches_circle(g1, w1, g2)
    if isinstance(g1, Circle) and isinstance(g2, Arc):
        return _arc_touches_circle(g2, w2, g1)
    if isinstance(g1, Circle) and isinstance(g2, Circle):
        return _circle_touches_circle(g1, g2)
    if isinstance(g1, Path) and isinstance(g2, Path):
        for s1 in g1.segments:
            for s2 in g2.segments:
                if (
                    isinstance(s1, (Line, Arc))
                    and isinstance(s2, (Line, Arc))
                    and _elements_touch(s1, Decimal(0), s2, Decimal(0))
                ):
                    return True
        for s1 in g1.segments:
            if allegro_copper.contains(s1.start, g2):
                return True
        return any(allegro_copper.contains(s2.start, g1) for s2 in g2.segments)
    if isinstance(g1, Path):
        return _element_touches_path(g2, w2, g1)
    if isinstance(g2, Path):
        return _element_touches_path(g1, w1, g2)
    return False


def _element_bounds(
    g: Line | Arc | Circle | Path, w: Decimal
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    r = w / Decimal(2)
    if isinstance(g, Line):
        return (
            min(g.start.x, g.end.x) - r,
            max(g.start.x, g.end.x) + r,
            min(g.start.y, g.end.y) - r,
            max(g.start.y, g.end.y) + r,
        )
    if isinstance(g, Arc):
        rad = _arc_radius(g)
        pts = [g.start, g.end]
        for cardinal in (
            Point(g.center.x + rad, g.center.y),
            Point(g.center.x - rad, g.center.y),
            Point(g.center.x, g.center.y + rad),
            Point(g.center.x, g.center.y - rad),
        ):
            if allegro_copper.point_in_arc_sector(cardinal, g):
                pts.append(cardinal)
        min_x = min(p.x for p in pts) - r
        max_x = max(p.x for p in pts) + r
        min_y = min(p.y for p in pts) - r
        max_y = max(p.y for p in pts) + r
        return (min_x, max_x, min_y, max_y)
    if isinstance(g, Circle):
        return (
            g.center.x - g.radius,
            g.center.x + g.radius,
            g.center.y - g.radius,
            g.center.y + g.radius,
        )
    pts: list[Point] = []
    for s in g.segments:
        pts.append(s.start)
        pts.append(s.end)
        if isinstance(s, Arc):
            s_rad = _arc_radius(s)
            for cardinal in (
                Point(s.center.x + s_rad, s.center.y),
                Point(s.center.x - s_rad, s.center.y),
                Point(s.center.x, s.center.y + s_rad),
                Point(s.center.x, s.center.y - s_rad),
            ):
                if allegro_copper.point_in_arc_sector(cardinal, s):
                    pts.append(cardinal)
    min_x = min(p.x for p in pts) - r
    max_x = max(p.x for p in pts) + r
    min_y = min(p.y for p in pts) - r
    max_y = max(p.y for p in pts) + r
    return (min_x, max_x, min_y, max_y)


def _element_inside_void(
    g: Line | Arc | Circle | Path,
    w: Decimal,
    void: Circle | Path,
) -> bool:
    r = w / Decimal(2)
    if isinstance(void, Circle):
        if isinstance(g, Line):
            d1 = _safe_sqrt(_dist_sq(g.start, void.center))
            d2 = _safe_sqrt(_dist_sq(g.end, void.center))
            return max(d1, d2) + r < void.radius
        if isinstance(g, Circle):
            return _safe_sqrt(_dist_sq(g.center, void.center)) + g.radius + r < void.radius
        if isinstance(g, Arc):
            d1 = _safe_sqrt(_dist_sq(g.start, void.center))
            d2 = _safe_sqrt(_dist_sq(g.end, void.center))
            d_max = max(d1, d2)
            rad = _arc_radius(g)
            for cardinal in (
                Point(g.center.x + rad, g.center.y),
                Point(g.center.x - rad, g.center.y),
                Point(g.center.x, g.center.y + rad),
                Point(g.center.x, g.center.y - rad),
            ):
                if allegro_copper.point_in_arc_sector(cardinal, g):
                    d_max = max(d_max, _safe_sqrt(_dist_sq(cardinal, void.center)))
            dist_centers = _safe_sqrt(_dist_sq(g.center, void.center))
            if dist_centers > 0:
                ux = (g.center.x - void.center.x) / dist_centers
                uy = (g.center.y - void.center.y) / dist_centers
                p_far = Point(g.center.x + rad * ux, g.center.y + rad * uy)
                if allegro_copper.point_in_arc_sector(p_far, g):
                    d_max = max(d_max, dist_centers + rad)
            return d_max + r < void.radius
        if not all(
            isinstance(seg, (Line, Arc)) and _element_inside_void(seg, w, void)
            for seg in g.segments
        ):
            return False
        void_edge_pt = Point(void.center.x + void.radius, void.center.y)
        return not allegro_copper.contains(void_edge_pt, g)

    if isinstance(g, Line):
        if not (
            allegro_copper.contains(g.start, void)
            and allegro_copper.contains(g.end, void)
        ):
            return False
        return not any(
            isinstance(seg, (Line, Arc)) and _elements_touch(g, w, seg, Decimal(0))
            for seg in void.segments
        )
    if isinstance(g, Circle):
        effective_circle = Circle(g.center, g.radius + r) if r > 0 else g
        if not allegro_copper.contains(g.center, void):
            return False
        return not any(
            isinstance(seg, (Line, Arc))
            and _elements_touch(effective_circle, Decimal(0), seg, Decimal(0))
            for seg in void.segments
        )
    if isinstance(g, Arc):
        if not (
            allegro_copper.contains(g.start, void)
            and allegro_copper.contains(g.end, void)
        ):
            return False
        rad = _arc_radius(g)
        chord_mid_x = (g.start.x + g.end.x) / Decimal(2) - g.center.x
        chord_mid_y = (g.start.y + g.end.y) / Decimal(2) - g.center.y
        chord_len = _safe_sqrt(chord_mid_x * chord_mid_x + chord_mid_y * chord_mid_y)
        if chord_len > 0:
            arc_mid = Point(
                g.center.x + rad * chord_mid_x / chord_len,
                g.center.y + rad * chord_mid_y / chord_len,
            )
            if not allegro_copper.contains(arc_mid, void):
                return False
        return not any(
            isinstance(seg, (Line, Arc)) and _elements_touch(g, w, seg, Decimal(0))
            for seg in void.segments
        )
    if not all(
        isinstance(seg, (Line, Arc)) and _element_inside_void(seg, w, void)
        for seg in g.segments
    ):
        return False
    return not bool(void.segments and allegro_copper.contains(void.segments[0].start, g))


def _element_touches_copper_shape(
    g: Line | Arc | Circle | Path,
    w: Decimal,
    shape: m.CopperShape,
) -> bool:
    if not _elements_touch(g, w, shape.boundary, Decimal(0)):
        return False
    return not (shape.voids and any(_element_inside_void(g, w, v) for v in shape.voids))


def _copper_shape_touches_copper_shape(
    s1: m.CopperShape,
    s2: m.CopperShape,
) -> bool:
    if not _elements_touch(s1.boundary, Decimal(0), s2.boundary, Decimal(0)):
        return False
    if s2.voids and any(_element_inside_void(s1.boundary, Decimal(0), v) for v in s2.voids):
        return False
    return not bool(
        s1.voids and any(_element_inside_void(s2.boundary, Decimal(0), v) for v in s1.voids)
    )


def _item_touches(
    g1: Line | Arc | Circle | Path | m.CopperShape,
    w1: Decimal,
    g2: Line | Arc | Circle | Path | m.CopperShape,
    w2: Decimal,
) -> bool:
    for shape, other, width in ((g1, g2, w2), (g2, g1, w1)):
        edges = _rectangle_edges(shape) if isinstance(shape, m.CopperShape) else None
        if edges is None:
            continue
        if isinstance(other, Arc):
            exact = _exact_arc_rectangle_contact(other, width, edges)
            if exact is not None:
                return exact
        if isinstance(other, Line | Circle):
            points = (other.start, other.end) if isinstance(other, Line) else (other.center,)
            return any(
                min(edge.start.x for edge in edges)
                <= point.x
                <= max(edge.start.x for edge in edges)
                and min(edge.start.y for edge in edges)
                <= point.y
                <= max(edge.start.y for edge in edges)
                for point in points
            ) or any(_exact_track_contact(edge, Decimal(0), other, width) for edge in edges)
    if isinstance(g1, m.CopperShape):
        if isinstance(g2, m.CopperShape):
            return _copper_shape_touches_copper_shape(g1, g2)
        return _element_touches_copper_shape(g2, w2, g1)
    if isinstance(g2, m.CopperShape):
        return _element_touches_copper_shape(g1, w1, g2)
    return _elements_touch(g1, w1, g2, w2)


def _via_radius_on_layer(
    padstacks: tuple[Padstack, ...], padstack_name: str, layer: str
) -> Decimal:
    layer_upper = layer.upper()
    for padstack in padstacks:
        if padstack.name == padstack_name:
            for pad in padstack.pads:
                sel = pad.selector.upper()
                if (
                    sel in (layer_upper, "REGULAR", "DEFAULT_INTERNAL", "ALL")
                    or (layer_upper == "TOP" and sel == "TOP")
                    or (layer_upper == "BOTTOM" and sel == "BOTTOM")
                ):
                    return max(pad.width, pad.height) / Decimal(2)
            if padstack.drill.kind != "NONE" and padstack.drill.width > 0:
                return padstack.drill.width / Decimal(2)
    return Decimal(0)


def _via_rectangle_on_layer(board: m.Board, via: m.Via, layer: str) -> m.CopperShape | None:
    pads = [
        pad
        for recipe in board.padstacks
        if recipe.name == via.padstack
        for pad in recipe.pads
        if pad.selector.upper() == layer.upper() and pad.category == "REGULAR"
    ]
    if len(pads) != 1 or pads[0].shape != "RECTANGLE" or pads[0].flash is not None:
        return None
    pad = pads[0]
    x = Fraction(via.at.x) + Fraction(pad.offset.x)
    y = Fraction(via.at.y) + Fraction(pad.offset.y)
    dx, dy = Fraction(pad.width) / 2, Fraction(pad.height) / 2
    corners = tuple(
        Point(decimal_from_fraction(x + a * dx), decimal_from_fraction(y + b * dy))
        for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    )
    return m.CopperShape(
        via.net,
        layer,
        Path(tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)), closed=True),
    )


def _via_circle_on_layer(board: m.Board, via: m.Via, layer: str) -> Circle | None:
    pads = [
        pad
        for recipe in board.padstacks
        if recipe.name == via.padstack
        for pad in recipe.pads
        if pad.selector.upper() == layer.upper() and pad.category == "REGULAR"
    ]
    if (
        len(pads) != 1
        or pads[0].shape != "CIRCLE"
        or pads[0].flash is not None
        or pads[0].width != pads[0].height
    ):
        return None
    pad = pads[0]
    center = Point(
        decimal_from_fraction(Fraction(via.at.x) + Fraction(pad.offset.x)),
        decimal_from_fraction(Fraction(via.at.y) + Fraction(pad.offset.y)),
    )
    return Circle(center, decimal_from_fraction(Fraction(pad.width) / 2))


def _via_spans_layer(via: m.Via, layer: str, stackup_layers: tuple[str, ...]) -> bool:
    if not via.from_layer and not via.to_layer:
        return True
    if not stackup_layers:
        return layer.upper() in (via.from_layer.upper(), via.to_layer.upper())
    upper_layers = [lay.upper() for lay in stackup_layers]
    l_up = layer.upper()
    from_up = via.from_layer.upper()
    to_up = via.to_layer.upper()
    if from_up in upper_layers and to_up in upper_layers and l_up in upper_layers:
        idx1 = upper_layers.index(from_up)
        idx2 = upper_layers.index(to_up)
        low, high = min(idx1, idx2), max(idx1, idx2)
        return low <= upper_layers.index(l_up) <= high
    return l_up in (from_up, to_up)


def _verify_converted_topology(orig_board: m.Board, conv_board: m.Board) -> None:
    layers: set[str] = set()
    for r in conv_board.routing.routes:
        layers.add(r.layer)
    for s in conv_board.copper.shapes:
        layers.add(s.layer)

    stackup_layers: list[str] = []
    for s in conv_board.technology.effective_stackups:
        stackup_layers.extend(s.layers)
    if not stackup_layers:
        for lay in conv_board.technology.effective_layers:
            if lay.function in (m.LayerFunction.SIGNAL, m.LayerFunction.PLANE):
                stackup_layers.append(lay.name)
    if not stackup_layers:
        stackup_layers = ["TOP", "BOTTOM"]
    stackup_tuple = tuple(stackup_layers)

    for via in conv_board.routing.vias:
        if not via.net:
            continue
        for lay in stackup_tuple:
            if _via_spans_layer(via, lay, stackup_tuple):
                layers.add(lay)

    for layer in sorted(layers):
        conv_items: list[
            tuple[
                Decimal,
                Decimal,
                Decimal,
                Decimal,
                str,
                Line | Arc | Circle | Path | m.CopperShape,
                Decimal,
                str,
            ]
        ] = []
        orig_items: list[tuple[Line | Arc | Circle | Path | m.CopperShape, Decimal]] = []

        for r_idx, r in enumerate(conv_board.routing.routes):
            if r.layer != layer:
                continue
            orig_r = orig_board.routing.routes[r_idx]
            for s_idx, s in enumerate(r.segments):
                orig_s = orig_r.segments[s_idx]
                w = s.width or r.width
                orig_w = orig_s.width or orig_r.width
                b = _element_bounds(s.geometry, w)
                conv_items.append((
                    b[0],
                    b[1],
                    b[2],
                    b[3],
                    r.net,
                    s.geometry,
                    w,
                    f"routing.routes[index={r_idx},net={r.net}]",
                ))
                orig_items.append((orig_s.geometry, orig_w))

        for v_idx, via in enumerate(conv_board.routing.vias):
            if not via.net or not _via_spans_layer(via, layer, stackup_tuple):
                continue
            orig_via = orig_board.routing.vias[v_idx]
            rectangle = _via_rectangle_on_layer(conv_board, via, layer)
            original_rectangle = _via_rectangle_on_layer(orig_board, orig_via, layer)
            if rectangle is not None and original_rectangle is not None:
                b = _element_bounds(rectangle.boundary, Decimal(0))
                conv_items.append(
                    (
                        b[0],
                        b[1],
                        b[2],
                        b[3],
                        via.net,
                        rectangle,
                        Decimal(0),
                        f"routing.vias[index={v_idx},net={via.net}]",
                    )
                )
                orig_items.append((original_rectangle, Decimal(0)))
                continue
            circle = _via_circle_on_layer(conv_board, via, layer)
            original_circle = _via_circle_on_layer(orig_board, orig_via, layer)
            if circle is not None and original_circle is not None:
                b = _element_bounds(circle, Decimal(0))
                conv_items.append(
                    (
                        b[0],
                        b[1],
                        b[2],
                        b[3],
                        via.net,
                        circle,
                        Decimal(0),
                        f"routing.vias[index={v_idx},net={via.net}]",
                    )
                )
                orig_items.append((original_circle, Decimal(0)))
                continue
            r_conv = _via_radius_on_layer(conv_board.padstacks, via.padstack, layer)
            r_orig = _via_radius_on_layer(orig_board.padstacks, orig_via.padstack, layer)
            b = (
                via.at.x - r_conv,
                via.at.x + r_conv,
                via.at.y - r_conv,
                via.at.y + r_conv,
            )
            conv_items.append((
                b[0],
                b[1],
                b[2],
                b[3],
                via.net,
                Circle(via.at, r_conv),
                Decimal(0),
                f"routing.vias[index={v_idx},net={via.net}]",
            ))
            orig_items.append((Circle(orig_via.at, r_orig), Decimal(0)))

        for s_idx, shape in enumerate(conv_board.copper.shapes):
            if shape.layer != layer or not shape.net:
                continue
            orig_shape = orig_board.copper.shapes[s_idx]
            b = _element_bounds(shape.boundary, Decimal(0))
            conv_items.append((
                b[0],
                b[1],
                b[2],
                b[3],
                shape.net,
                shape,
                Decimal(0),
                f"copper.shapes[index={s_idx},net={shape.net}]",
            ))
            orig_items.append((orig_shape, Decimal(0)))

        if len(conv_items) <= 1:
            continue

        active: list[int] = []
        for idx in sorted(range(len(conv_items)), key=lambda i: (conv_items[i][0], i)):
            current = conv_items[idx]
            active = [other for other in active if conv_items[other][1] >= current[0]]
            for other in active:
                idx1, idx2 = min(other, idx), max(other, idx)
                c1, c2 = conv_items[idx1], conv_items[idx2]
                net1, net2 = c1[4], c2[4]
                if net1 == net2 or c2[3] < c1[2] or c2[2] > c1[3]:
                    continue

                if _item_touches(c1[5], c1[6], c2[5], c2[6]):
                    o1 = orig_items[idx1]
                    o2 = orig_items[idx2]
                    if not _item_touches(o1[0], o1[1], o2[0], o2[1]):
                        msg = (
                            f"Unit quantization caused distinct-net tracks '{net1}' "
                            f"and '{net2}' to collide on layer '{layer}'."
                        )
                        raise PlainEDAError(
                            "BOARD_UNIT_CONVERSION_ROUTE_COLLISION",
                            msg,
                            c1[7],
                        )
            active.append(idx)


def _exact_track_contact(
    first: Line | Circle, first_width: Decimal, second: Line | Circle, second_width: Decimal
) -> bool:
    """Compare straight strokes and circular disks without rounded projections."""

    def point(value: Point) -> tuple[Fraction, Fraction]:
        return Fraction(value.x), Fraction(value.y)

    def distance(p: Point, line: Line) -> Fraction:
        x, y = point(p)
        ax, ay = point(line.start)
        bx, by = point(line.end)
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        if not length:
            return (x - ax) ** 2 + (y - ay) ** 2
        t = max(Fraction(0), min(Fraction(1), ((x - ax) * dx + (y - ay) * dy) / length))
        return (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2

    radius = (Fraction(first_width) + Fraction(second_width)) / 2
    if isinstance(first, Circle):
        radius += Fraction(first.radius)
    if isinstance(second, Circle):
        radius += Fraction(second.radius)
    if isinstance(first, Circle):
        if isinstance(second, Circle):
            x, y = point(first.center)
            u, v = point(second.center)
            return (x - u) ** 2 + (y - v) ** 2 <= radius * radius
        return distance(first.center, second) <= radius * radius
    if isinstance(second, Circle):
        return distance(second.center, first) <= radius * radius

    def cross(a: Point, b: Point, c: Point) -> Fraction:
        ax, ay = point(a)
        bx, by = point(b)
        cx, cy = point(c)
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    if (
        cross(first.start, first.end, second.start) * cross(first.start, first.end, second.end) < 0
        and cross(second.start, second.end, first.start)
        * cross(second.start, second.end, first.end)
        < 0
    ):
        return True
    return (
        min(
            distance(first.start, second),
            distance(first.end, second),
            distance(second.start, first),
            distance(second.end, first),
        )
        <= radius * radius
    )


def _exact_arc_point_contact(arc: Arc, point: Point, allowance: Fraction) -> bool | None:
    """Compare point distance to a swept Arc with squared rational bounds."""
    cx, cy = Fraction(arc.center.x), Fraction(arc.center.y)
    ax, ay = Fraction(arc.start.x) - cx, Fraction(arc.start.y) - cy
    bx, by = Fraction(arc.end.x) - cx, Fraction(arc.end.y) - cy
    radius_squared = ax * ax + ay * ay
    if radius_squared == 0 or radius_squared != bx * bx + by * by:
        return None
    px, py = Fraction(point.x) - cx, Fraction(point.y) - cy
    threshold = allowance * allowance
    if min((px - ax) ** 2 + (py - ay) ** 2, (px - bx) ** 2 + (py - by) ** 2) <= threshold:
        return True
    if not allegro_copper.point_in_arc_sector(point, arc):
        return False
    distance_squared = px * px + py * py
    remainder = distance_squared + radius_squared - threshold
    # Preserve the sign before squaring the two-radical distance inequality.
    return remainder <= 0 or remainder * remainder <= 4 * distance_squared * radius_squared


def _exact_arc_disk_contact(
    arc: Arc, arc_width: Decimal, disk: Circle, disk_width: Decimal
) -> bool | None:
    return _exact_arc_point_contact(
        arc, disk.center, Fraction(disk.radius) + (Fraction(arc_width) + Fraction(disk_width)) / 2
    )


def _exact_arc_rectangle_contact(arc: Arc, width: Decimal, edges: tuple[Line, ...]) -> bool | None:
    """Compare a circular stroke with a filled axis-aligned rectangle exactly."""
    cx, cy = Fraction(arc.center.x), Fraction(arc.center.y)
    ax, ay = Fraction(arc.start.x) - cx, Fraction(arc.start.y) - cy
    bx, by = Fraction(arc.end.x) - cx, Fraction(arc.end.y) - cy
    radius_squared = ax * ax + ay * ay
    if not radius_squared or radius_squared != bx * bx + by * by:
        return None
    allowance = Fraction(width) / 2
    xmin, xmax = min(Fraction(e.start.x) for e in edges), max(Fraction(e.start.x) for e in edges)
    ymin, ymax = min(Fraction(e.start.y) for e in edges), max(Fraction(e.start.y) for e in edges)

    def sign(a: Fraction, b: Fraction, q: Fraction) -> int:
        # Preserve the sign before comparing the squared radical terms.
        if not b or not q:
            return (a > 0) - (a < 0)
        if not a or (a > 0) == (b > 0):
            return (b > 0) - (b < 0)
        difference = a * a - b * b * q
        return ((difference > 0) - (difference < 0)) * ((a > 0) - (a < 0))

    def in_sweep(x: Fraction, u: Fraction, y: Fraction, v: Fraction, q: Fraction) -> bool:
        # The candidate direction is (x + u*sqrt(q), y + v*sqrt(q)).
        left = sign(ax * y - ay * x, ax * v - ay * u, q)
        right = sign(x * by - y * bx, u * by - v * bx, q)
        if arc.clockwise:
            left, right = -right, -left
        sweep_cross = (bx * ay - by * ax) if arc.clockwise else (ax * by - ay * bx)
        return left >= 0 and right >= 0 if sweep_cross >= 0 else left >= 0 or right >= 0

    for endpoint in (arc.start, arc.end):
        x, y = Fraction(endpoint.x), Fraction(endpoint.y)
        dx, dy = max(xmin - x, Fraction(0), x - xmax), max(ymin - y, Fraction(0), y - ymax)
        if dx * dx + dy * dy <= allowance * allowance:
            return True
    for edge in edges:
        if _exact_arc_point_contact(arc, edge.start, allowance):
            return True

    zero = Fraction(0)
    for horizontal, fixed, low, high in (
        (True, ymin - cy, xmin - cx, xmax - cx),
        (True, ymax - cy, xmin - cx, xmax - cx),
        (False, xmin - cx, ymin - cy, ymax - cy),
        (False, xmax - cx, ymin - cy, ymax - cy),
    ):
        remaining = radius_squared - fixed * fixed
        for direction in (Fraction(-1), Fraction(1)):
            # Centerline crossings have one rational and one radical coordinate.
            if (
                remaining >= 0
                and sign(-low, direction, remaining) >= 0
                and sign(-high, direction, remaining) <= 0
            ):
                candidate = (
                    (zero, direction, fixed, zero) if horizontal else (fixed, zero, zero, direction)
                )
                if in_sweep(*candidate, remaining):
                    return True
            # An interior edge minimum away from a crossing is at a cardinal extremum.
            if (
                low <= 0 <= high
                and sign(allowance - fixed, direction, radius_squared) >= 0
                and sign(-allowance - fixed, direction, radius_squared) <= 0
            ):
                candidate = (
                    (zero, zero, direction, zero) if horizontal else (direction, zero, zero, zero)
                )
                if in_sweep(*candidate, zero):
                    return True
    return False


def _exact_arc_line_contact(
    arc: Arc, arc_width: Decimal, line: Line, line_width: Decimal
) -> bool | None:
    """Compare round strokes in an axis-aligned or finite exact rotated frame."""
    if line.start.x != line.end.x and line.start.y != line.end.y:
        dx = Fraction(line.end.x) - Fraction(line.start.x)
        dy = Fraction(line.end.y) - Fraction(line.start.y)
        squared = dx * dx + dy * dy
        length = Fraction(isqrt(squared.numerator), isqrt(squared.denominator))
        if length * length != squared:
            return None
        cosine, sine = dx / length, dy / length
        try:
            decimal_from_fraction(cosine)
            decimal_from_fraction(sine)
        except PlainEDAError as error:
            if error.diagnostic.code != "NON_TERMINATING_DECIMAL":
                raise
            return None

        center = arc.center

        def rotate(point: Point) -> Point:
            x = Fraction(point.x) - Fraction(center.x)
            y = Fraction(point.y) - Fraction(center.y)
            return Point(
                decimal_from_fraction(cosine * x + sine * y),
                decimal_from_fraction(-sine * x + cosine * y),
            )

        # This determinant-one isometry preserves distances, caps and sweep sense.
        arc = Arc(rotate(arc.start), rotate(arc.end), rotate(center), arc.clockwise)
        line = Line(rotate(line.start), rotate(line.end))
    # A segment is a degenerate axis-aligned rectangle. The two stroke radii
    # sum to the distance allowance, including both round endpoint caps.
    return _exact_arc_rectangle_contact(
        arc,
        decimal_from_fraction(Fraction(arc_width) + Fraction(line_width)),
        (line, Line(line.end, line.start)),
    )


_TopologyItem = tuple[str, str, Line | Arc | Circle | m.CopperShape, Decimal, int]


def _component_contact_items(board: m.Board, start: int) -> list[_TopologyItem]:
    """Resolve single-layer plain SMD contacts with certified local pin poses.

    Unmirrored centered circles are invariant under local pin rotation. Exact
    local quarter turns also certify offset circles and centered rectangles;
    square extents remain exact under those turns, including when their offsets
    rotate around the physical pin. Mirrored pins remain uncertified. Component
    quarter turns use the shared physical-position transform; no drill or
    thermal geometry is inferred.
    """
    result: list[_TopologyItem] = []
    definitions = {item.id.value: item.footprint for item in board.footprints}
    membership = {pin: net.name for net in board.logical.nets for pin in net.pins}
    shared = padstack_registry(board.padstacks)
    replacements: dict[str, list[tuple[Padstack, Units]]] = {
        key: [(recipe, board.units)] for key, recipe in shared.items()
    }
    for footprint in definitions.values():
        for section in footprint.padstacks:
            recipe = Padstack.read(section.document)
            replacements.setdefault(recipe.name, []).append((recipe, footprint.units))
    index = start
    for component in board.placement.components:
        if Fraction(component.rotation) % 90:
            continue
        footprint = definitions[component.footprint]
        recipes = padstack_registry(
            tuple(Padstack.read(item.document) for item in footprint.padstacks)
        )
        overrides = {item.pin: item.padstack for item in component.pin_overrides}
        for pin in Pin.read_all(footprint.section("pins")):
            # Excluded pins retain their structural slot across quantization.
            index += 1
            net = membership.get(component.refdes + "." + pin.number)
            if net is None or pin.kind != "NUMBERED" or pin.mirrored:
                continue
            replacement = overrides.get(pin.number)
            recipe = pin_padstack(pin.padstack.value, recipes)
            units = footprint.units
            if replacement:
                candidates = replacements.get(replacement, [])
                if not candidates:
                    continue
                recipe, units = candidates[0]
                if any(
                    owner_units != units
                    or candidate.document(compact=False) != recipe.document(compact=False)
                    for candidate, owner_units in candidates[1:]
                ):
                    raise PlainEDAError(
                        "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                        "A replacement contact has conflicting declared recipe owners or units.",
                        f"placement.components[{component.refdes}].pin_overrides[{pin.number}]",
                    )
            if recipe is None or recipe.usage != "SMD" or recipe.drill.kind != "NONE":
                continue
            pads = [pad for pad in recipe.pads if pad.category == "REGULAR"]
            if len(pads) != 1:
                continue
            pad = pads[0]
            layer = pad.selector.upper()
            local_turns = Fraction(pin.rotation) / 90
            local_steps = int(local_turns) % 4 if local_turns.denominator == 1 else 0
            rotated_pad_supported = (
                pad.shape == "CIRCLE" and not (pad.offset.x or pad.offset.y)
            ) or (
                local_turns.denominator == 1
                and (pad.shape in {"CIRCLE", "SQUARE"} or not (pad.offset.x or pad.offset.y))
            )
            if (
                layer not in {"TOP", "BOTTOM"}
                or pad.shape not in {"CIRCLE", "RECTANGLE", "SQUARE"}
                or pad.flash
                or (pin.rotation and not rotated_pad_supported)
            ):
                continue
            if component.side == m.Side.BOTTOM:
                layer = "BOTTOM" if layer == "TOP" else "TOP"
            anchor = component_pin_position(board, component, footprint, pin)
            assert anchor is not None
            scale = Fraction(units.millimeters) / Fraction(board.units.millimeters)

            def position(
                x: Fraction,
                y: Fraction,
                *,
                anchor: Point = anchor,
                scale: Fraction = scale,
                component: m.Component = component,
                local_steps: int = local_steps,
            ) -> Point:
                x, y = x * scale, y * scale
                for _ in range(local_steps):
                    x, y = -y, x
                if component.side == m.Side.BOTTOM:
                    x = -x
                for _ in range(int(Fraction(component.rotation) / 90) % 4):
                    x, y = -y, x
                return Point(
                    decimal_from_fraction(Fraction(anchor.x) + x),
                    decimal_from_fraction(Fraction(anchor.y) + y),
                )

            x, y = Fraction(pad.offset.x), Fraction(pad.offset.y)
            if pad.shape == "CIRCLE":
                geometry: Circle | m.CopperShape = Circle(
                    position(x, y), decimal_from_fraction(Fraction(pad.width) * scale / 2)
                )
            else:
                dx, dy = Fraction(pad.width) / 2, Fraction(pad.height) / 2
                corners = tuple(
                    position(x + a * dx, y + b * dy)
                    for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
                )
                geometry = m.CopperShape(
                    net,
                    layer,
                    Path(
                        tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)), closed=True
                    ),
                )
            result.append((layer, net, geometry, Decimal(0), index - 1))
    return result


def _rectangle_edges(shape: m.CopperShape) -> tuple[Line, ...] | None:
    """Recognize a static, void-free axis-aligned rectangular disk exactly."""
    if shape.kind != m.ShapeKind.STATIC or shape.voids or not isinstance(shape.boundary, Path):
        return None
    edges = tuple(segment for segment in shape.boundary.segments if isinstance(segment, Line))
    points = {edge.start for edge in edges}
    if (
        len(edges) != 4
        or len(shape.boundary.segments) != 4
        or len(points) != 4
        or len({p.x for p in points}) != 2
        or len({p.y for p in points}) != 2
        or any(edge.start.x != edge.end.x and edge.start.y != edge.end.y for edge in edges)
    ):
        return None
    return edges


def _verify_preserved_partitions(original: m.Board, converted: m.Board) -> None:
    """Preserve same-net partitions and certified component contact separation.

    Structural positions correspond across this traversal, not across source edits.
    Uncertified curved/filled contacts use an upper source graph and a lower target
    graph; uncertainty can refuse conversion, never certify a disconnected result.
    Distinct-net component separation uses the opposite contact bounds.
    """

    def items(board: m.Board) -> list[_TopologyItem]:
        result: list[_TopologyItem] = []
        index = 0
        recipes = {recipe.name: recipe for recipe in board.padstacks}
        for route in board.routing.routes:
            if route.dynamic_fillet or any(
                segment.taper or segment.static_fillet for segment in route.segments
            ):
                raise PlainEDAError(
                    "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                    "Quantized managed-route connectivity requires an exact geometry proof.",
                    "routing.routes",
                )
            for segment in route.segments:
                result.append(
                    (
                        route.layer,
                        route.net,
                        segment.geometry,
                        segment.width or route.width,
                        index,
                    )
                )
                index += 1
        layers = tuple(
            dict.fromkeys(
                layer for stackup in board.technology.effective_stackups for layer in stackup.layers
            )
        )
        for via in board.routing.vias:
            for layer in layers:
                if _via_spans_layer(via, layer, layers):
                    pads = [
                        pad
                        for pad in recipes[via.padstack].pads
                        if pad.selector.upper() == layer.upper() and pad.category == "REGULAR"
                    ]
                    if len(pads) == 1 and pads[0].shape == "CIRCLE" and pads[0].flash is None:
                        geometry: Circle | m.CopperShape = Circle(
                            Point(
                                decimal_from_fraction(
                                    Fraction(via.at.x) + Fraction(pads[0].offset.x)
                                ),
                                decimal_from_fraction(
                                    Fraction(via.at.y) + Fraction(pads[0].offset.y)
                                ),
                            ),
                            decimal_from_fraction(Fraction(pads[0].width) / 2),
                        )
                    elif (
                        len(pads) == 1
                        and pads[0].shape in {"RECTANGLE", "SQUARE"}
                        and pads[0].flash is None
                    ):
                        pad = pads[0]
                        x = Fraction(via.at.x) + Fraction(pad.offset.x)
                        y = Fraction(via.at.y) + Fraction(pad.offset.y)
                        dx, dy = Fraction(pad.width) / 2, Fraction(pad.height) / 2
                        corners = (
                            Point(decimal_from_fraction(x - dx), decimal_from_fraction(y - dy)),
                            Point(decimal_from_fraction(x + dx), decimal_from_fraction(y - dy)),
                            Point(decimal_from_fraction(x + dx), decimal_from_fraction(y + dy)),
                            Point(decimal_from_fraction(x - dx), decimal_from_fraction(y + dy)),
                        )
                        geometry = m.CopperShape(
                            via.net,
                            layer,
                            Path(
                                tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)),
                                closed=True,
                            ),
                        )
                    else:
                        raise PlainEDAError(
                            "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                            "Quantized via connectivity requires an exact supported regular pad.",
                            f"routing.vias[index={index},net={via.net}]",
                        )
                    result.append((layer, via.net, geometry, Decimal(0), index))
            index += 1
        for shape in board.copper.shapes:
            geometry = shape
            result.append((shape.layer, shape.net, geometry, Decimal(0), index))
            index += 1
        result.extend(_component_contact_items(board, index))
        return result

    source_items, target_items = items(original), items(converted)
    count = max((item[4] for item in source_items), default=-1) + 1
    component_count = len(_component_contact_items(original, 0))
    component_ids: set[int] = (
        {item[4] for item in source_items[-component_count:]} if component_count else set()
    )
    source_by_owner = {(item[4], item[0]): item for item in source_items}
    target_items = [item for item in target_items if (item[4], item[0]) in source_by_owner]
    if {(item[4], item[0]) for item in target_items} != source_by_owner.keys():
        raise PlainEDAError(
            "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
            "A source contact has no certified converted counterpart.",
            "placement.components",
        )

    def partition(
        entries: list[_TopologyItem], *, upper: bool, separation: bool = False
    ) -> list[int]:
        parents = list(range(count))

        def connected(shape: m.CopperShape) -> bool:
            boundary = shape.boundary
            if isinstance(boundary, Circle):
                if not shape.voids:
                    return True
                if len(shape.voids) != 1 or not isinstance(shape.voids[0], Circle):
                    return False
                hole = shape.voids[0]
                margin = Fraction(boundary.radius) - Fraction(hole.radius)
                return (
                    margin > 0
                    and (
                        (Fraction(boundary.center.x) - Fraction(hole.center.x)) ** 2
                        + (Fraction(boundary.center.y) - Fraction(hole.center.y)) ** 2
                    )
                    < margin * margin
                )
            if shape.voids or len(boundary.segments) != 4:
                return False
            if not all(
                isinstance(segment, Line)
                and (segment.start.x == segment.end.x or segment.start.y == segment.end.y)
                for segment in boundary.segments
            ):
                return False
            points = {segment.start for segment in boundary.segments}
            return (
                len(points) == 4 and len({p.x for p in points}) == len({p.y for p in points}) == 2
            )

        def root(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        def contact(a: _TopologyItem, b: _TopologyItem, *, upper: bool = upper) -> bool:
            ga, gb = a[2], b[2]
            # Filled circles have the same contact geometry as disks. Void-bearing
            # copper and noncircular pads remain uncertified by this disk proof.
            if (
                isinstance(ga, m.CopperShape)
                and not ga.voids
                and ga.kind == m.ShapeKind.STATIC
                and isinstance(ga.boundary, Circle)
            ):
                ga = ga.boundary
            if (
                isinstance(gb, m.CopperShape)
                and not gb.voids
                and gb.kind == m.ShapeKind.STATIC
                and isinstance(gb.boundary, Circle)
            ):
                gb = gb.boundary
            if isinstance(ga, Line | Circle) and isinstance(gb, Line | Circle):
                return _exact_track_contact(ga, a[3], gb, b[3])
            if isinstance(ga, Arc) and isinstance(gb, Circle):
                exact = _exact_arc_disk_contact(ga, a[3], gb, b[3])
                return upper if exact is None else exact
            if isinstance(gb, Arc) and isinstance(ga, Circle):
                exact = _exact_arc_disk_contact(gb, b[3], ga, a[3])
                return upper if exact is None else exact
            # An arc endpoint disk is a subset of its stroke, for either sweep.
            if isinstance(ga, Arc) and isinstance(gb, Line):
                exact = _exact_arc_line_contact(ga, a[3], gb, b[3])
                if exact is not None:
                    return exact
                return upper or any(
                    _exact_track_contact(
                        Circle(p, decimal_from_fraction(Fraction(a[3]) / 2)),
                        Decimal(0),
                        gb,
                        b[3],
                    )
                    for p in (ga.start, ga.end)
                )
            if isinstance(gb, Arc) and isinstance(ga, Line):
                exact = _exact_arc_line_contact(gb, b[3], ga, a[3])
                if exact is not None:
                    return exact
                return upper or any(
                    _exact_track_contact(
                        ga,
                        a[3],
                        Circle(p, decimal_from_fraction(Fraction(b[3]) / 2)),
                        Decimal(0),
                    )
                    for p in (gb.start, gb.end)
                )
            ea = _rectangle_edges(ga) if isinstance(ga, m.CopperShape) else None
            eb = _rectangle_edges(gb) if isinstance(gb, m.CopperShape) else None
            if ea is not None or eb is not None:
                edges, other, width = (ea, gb, b[3]) if ea is not None else (eb, ga, a[3])
                assert edges is not None

                def inside(p: Point) -> bool:
                    return min(edge.start.x for edge in edges) <= p.x <= max(
                        edge.start.x for edge in edges
                    ) and min(edge.start.y for edge in edges) <= p.y <= max(
                        edge.start.y for edge in edges
                    )

                if isinstance(other, Arc):
                    exact = _exact_arc_rectangle_contact(other, width, edges)
                    return upper if exact is None else exact
                if isinstance(other, Line | Circle):
                    witnesses = (
                        (other.start, other.end) if isinstance(other, Line) else (other.center,)
                    )
                    return any(inside(p) for p in witnesses) or any(
                        _exact_track_contact(edge, Decimal(0), other, width) for edge in edges
                    )
                if ea is not None and eb is not None:
                    return (
                        any(inside(edge.start) for edge in eb)
                        or any(
                            _exact_track_contact(left, Decimal(0), right, Decimal(0))
                            for left in ea
                            for right in eb
                        )
                        or (
                            min(edge.start.x for edge in eb)
                            <= edges[0].start.x
                            <= max(edge.start.x for edge in eb)
                            and min(edge.start.y for edge in eb)
                            <= edges[0].start.y
                            <= max(edge.start.y for edge in eb)
                        )
                    )
            if isinstance(gb, m.CopperShape) and not isinstance(ga, m.CopperShape):
                ga, gb = gb, ga
            if isinstance(ga, m.CopperShape) and ga.kind == m.ShapeKind.STATIC:
                witnesses = (
                    (gb.start, gb.end)
                    if isinstance(gb, Line | Arc)
                    else (gb.center,)
                    if isinstance(gb, Circle)
                    else ()
                )
                if connected(ga) and any(
                    allegro_copper.contains(p, ga.boundary)
                    and not any(allegro_copper.contains(p, hole) for hole in ga.voids)
                    for p in witnesses
                ):
                    return True
                if upper and isinstance(gb, Line | Circle):
                    radius = Fraction(b[3] if ga is a[2] else a[3]) / 2
                    if isinstance(gb, Circle):
                        radius += Fraction(gb.radius)
                    for hole in ga.voids:
                        if isinstance(hole, Circle) and Fraction(hole.radius) > radius:
                            remaining = Fraction(hole.radius) - radius
                            if all(
                                (Fraction(p.x) - Fraction(hole.center.x)) ** 2
                                + (Fraction(p.y) - Fraction(hole.center.y)) ** 2
                                < remaining**2
                                for p in witnesses
                            ):
                                return False
            # Endpoint disks are exact subsets of a curved track.
            if not upper and isinstance(ga, Line | Arc) and isinstance(gb, Line | Arc):
                return any(
                    _exact_track_contact(
                        Circle(p, decimal_from_fraction(Fraction(a[3]) / 2)),
                        Decimal(0),
                        Circle(q, decimal_from_fraction(Fraction(b[3]) / 2)),
                        Decimal(0),
                    )
                    for p in (ga.start, ga.end)
                    for q in (gb.start, gb.end)
                )
            return upper

        buckets: dict[
            tuple[str, str], list[tuple[Fraction, Fraction, Fraction, Fraction, _TopologyItem]]
        ] = {}
        for item in entries:
            geometry = item[2].boundary if isinstance(item[2], m.CopperShape) else item[2]
            # L1 arc bounds are conservative and require no rounded square roots.
            points: list[Point] = []
            radius = Fraction(item[3]) / 2
            if isinstance(geometry, Circle):
                points = [geometry.center]
                radius += Fraction(geometry.radius)
            elif isinstance(geometry, Line | Arc):
                points = [geometry.start, geometry.end]
                if isinstance(geometry, Arc):
                    points = [geometry.center]
                    radius += abs(Fraction(geometry.start.x) - Fraction(geometry.center.x)) + abs(
                        Fraction(geometry.start.y) - Fraction(geometry.center.y)
                    )
            else:
                for segment in geometry.segments:
                    points.extend((segment.start, segment.end))
                    if isinstance(segment, Cubic):
                        points.extend((segment.control1, segment.control2))
                    if isinstance(segment, Arc):
                        r = abs(Fraction(segment.start.x) - Fraction(segment.center.x)) + abs(
                            Fraction(segment.start.y) - Fraction(segment.center.y)
                        )
                        # This branch is only a broad-phase enclosure.
                        radius = max(radius, r)
                        points.append(segment.center)
            bounds = (
                min(Fraction(p.x) for p in points) - radius,
                max(Fraction(p.x) for p in points) + radius,
                min(Fraction(p.y) for p in points) - radius,
                max(Fraction(p.y) for p in points) + radius,
                item,
            )
            buckets.setdefault((item[0], "" if separation else item[1]), []).append(bounds)
        for bucket in buckets.values():
            active: list[tuple[Fraction, Fraction, Fraction, Fraction, _TopologyItem]] = []
            for current in sorted(bucket, key=lambda entry: (entry[0], entry[4][4])):
                active = [other for other in active if other[1] >= current[0]]
                for other in active:
                    if other[3] < current[2] or current[3] < other[2]:
                        continue
                    if separation:
                        first, second = current[4], other[4]
                        if (
                            first[1] == second[1]
                            or not first[1]
                            or not second[1]
                            or not ({first[4], second[4]} & component_ids)
                        ):
                            continue
                        # A possible target contact requires a proven source contact.
                        if contact(first, second) and not contact(
                            source_by_owner[first[4], first[0]],
                            source_by_owner[second[4], second[0]],
                            upper=False,
                        ):
                            raise PlainEDAError(
                                "BOARD_UNIT_CONVERSION_ROUTE_COLLISION",
                                "Unit quantization may introduce a distinct-net component contact.",
                                "placement.components",
                            )
                        continue
                    a, b = root(current[4][4]), root(other[4][4])
                    if a != b and contact(current[4], other[4]):
                        parents[max(a, b)] = min(a, b)
                active.append(current)
        return [root(index) for index in range(count)]

    if component_ids:
        partition(target_items, upper=True, separation=True)
    before, after = partition(source_items, upper=True), partition(target_items, upper=False)
    retained: dict[int, int] = {}
    for index, component in enumerate(before):
        if retained.setdefault(component, after[index]) != after[index]:
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                "Unit quantization opens a physical same-net partition or its preservation "
                "cannot be proved exactly.",
                "routing",
                "Choose target units and accuracy that preserve physical contacts exactly.",
            )


def _convert_routing(conversion: _Conversion, routing: m.BoardRouting) -> m.BoardRouting:
    """Convert Board routes, vias, and via arrays."""
    routes = tuple(
        _convert_route(conversion, route, route_index)
        for route_index, route in enumerate(routing.routes)
    )
    vias = tuple(
        replace(via, at=conversion.point(via.at, f"routing.vias[index={index},net={via.net}]"))
        for index, via in enumerate(routing.vias)
    )
    seen_via_nets: dict[object, str] = {}
    for via in vias:
        previous_net = seen_via_nets.get(via.at)
        if previous_net is not None and previous_net != via.net:
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_VIA_COLLISION",
                "Unit quantization collapsed distinct-net vias onto the same coordinate.",
                "routing.vias",
            )
        seen_via_nets[via.at] = via.net
    arrays = tuple(
        replace(
            array,
            members=tuple(
                _convert_via_locator(
                    conversion, member, f"routing.via_arrays[{array.name}]", f"members[{index}]"
                )
                for index, member in enumerate(array.members)
            ),
            pitch=(
                conversion.point(array.pitch, f"routing.via_arrays[{array.name}]", "pitch")
                if array.pitch is not None
                else None
            ),
        )
        for array in routing.via_arrays
    )
    return replace(routing, routes=routes, vias=vias, via_arrays=arrays)


def _convert_copper(
    conversion: _Conversion,
    copper: m.BoardCopper,
    properties_by_name: dict[str, m.PropertyDefinition] | None = None,
) -> m.BoardCopper:
    """Convert copper shape boundaries, voids, and parameters, enforcing circular arcs."""
    props_map = properties_by_name or {}

    def copper_geometry(value: Geometry, owner: str, field: str) -> Geometry:
        location = f"{owner}.{field}"
        _require_circular_arcs(value, location, converted=False)
        converted = conversion.geometry(value, owner, field)
        _require_circular_arcs(converted, location, converted=True)
        return converted

    return replace(
        copper,
        shapes=tuple(
            replace(
                shape,
                boundary=copper_geometry(
                    shape.boundary,
                    f"copper.shapes[index={index},net={shape.net}]",
                    "boundary",
                ),
                voids=tuple(
                    copper_geometry(
                        hole,
                        f"copper.shapes[index={index},net={shape.net}]",
                        f"voids[{void_index}]",
                    )
                    for void_index, hole in enumerate(shape.voids)
                ),
                parameters=_convert_shape_policy(
                    conversion,
                    shape.parameters,
                    f"copper.shapes[index={index},net={shape.net}]",
                    "parameters",
                ),
                properties=tuple(
                    _convert_property_value(
                        conversion,
                        prop,
                        f"copper.shapes[index={index},net={shape.net}]",
                        props_map,
                    )
                    for prop in shape.properties
                ),
            )
            for index, shape in enumerate(copper.shapes)
        ),
    )


def _convert_drawing(conversion: _Conversion, drawing: m.BoardDrawing) -> m.BoardDrawing:
    """Convert drawing geometry and text placements/dimensions."""
    return replace(
        drawing,
        geometry=tuple(
            replace(
                item,
                geometry=conversion.drawing_geometry(
                    item.geometry, f"drawing.geometry[index={index}]", "geometry"
                ),
                width=conversion.length(item.width, f"drawing.geometry[index={index}]", "width"),
            )
            for index, item in enumerate(drawing.geometry)
        ),
        texts=tuple(
            replace(
                item,
                at=conversion.point(item.at, f"drawing.texts[{item.text!r}]"),
                height=conversion.length(item.height, f"drawing.texts[{item.text!r}]", "height"),
                width=conversion.length(item.width, f"drawing.texts[{item.text!r}]", "width"),
            )
            for item in drawing.texts
        ),
    )


def _convert_manufacturing(
    conversion: _Conversion, manufacturing: m.BoardManufacturing
) -> m.BoardManufacturing:
    """Convert manufacturing films, backdrill settings, test preparation, and waivers."""
    films = tuple(
        replace(
            item,
            offset=conversion.point(item.offset, f"manufacturing.films[{item.name}]", "offset"),
            undefined_line_width=(
                conversion.length(
                    item.undefined_line_width,
                    f"manufacturing.films[{item.name}]",
                    "undefined_line_width",
                )
                if item.undefined_line_width is not None
                else None
            ),
        )
        for item in manufacturing.films
    )
    backdrill = manufacturing.backdrill
    if backdrill is not None:
        backdrill = replace(
            backdrill,
            maximum_stub=(
                conversion.length(backdrill.maximum_stub, "manufacturing.backdrill", "maximum_stub")
                if backdrill.maximum_stub is not None
                else None
            ),
            oversize=(
                conversion.length(backdrill.oversize, "manufacturing.backdrill", "oversize")
                if backdrill.oversize is not None
                else None
            ),
            overrides=tuple(
                replace(
                    item,
                    via=(
                        _convert_via_locator(
                            conversion,
                            item.via,
                            f"manufacturing.backdrill.overrides[{index}]",
                            "via",
                        )
                        if item.via
                        else None
                    ),
                    maximum_stub=(
                        conversion.length(
                            item.maximum_stub,
                            f"manufacturing.backdrill.overrides[{index}]",
                            "maximum_stub",
                        )
                        if item.maximum_stub is not None
                        else None
                    ),
                )
                for index, item in enumerate(backdrill.overrides)
            ),
        )
    test_preparation = manufacturing.test_preparation
    if test_preparation is not None:
        test_preparation = replace(
            test_preparation,
            **{
                name: (
                    conversion.length(
                        getattr(test_preparation, name), "manufacturing.test_preparation", name
                    )
                    if getattr(test_preparation, name) is not None
                    else None
                )
                for name in ("minimum_pad", "grid", "clearance")
            },
        )
    waivers = tuple(
        replace(
            item,
            at=(
                conversion.point(item.at, f"manufacturing.waivers[{index}]", "at")
                if item.at
                else None
            ),
        )
        for index, item in enumerate(manufacturing.waivers)
    )
    return replace(
        manufacturing,
        films=films,
        backdrill=backdrill,
        test_preparation=test_preparation,
        waivers=waivers,
    )


def _convert_property_value(
    conversion: _Conversion,
    value: m.Property,
    owner: str,
    properties_by_name: dict[str, m.PropertyDefinition],
) -> m.Property:
    """Convert one dimensional property value according to its PropertyDefinition unit."""
    definition = properties_by_name.get(value.name.casefold())
    if (
        definition is None
        or not definition.units
        or not isinstance(value.value, int | Decimal)
        or isinstance(value.value, bool)
    ):
        return value
    units = Units(definition.units, conversion.source.accuracy)
    change = convert_length(
        number(value.value),
        units,
        conversion.target,
        owner=owner,
        field=f"properties[{value.name}]",
        quantization=POLICY_A,
    )
    conversion.report.append(change)
    return replace(value, value=change.emitted)


def _convert_property_definitions(
    conversion: _Conversion, definitions: tuple[m.PropertyDefinition, ...]
) -> tuple[m.PropertyDefinition, ...]:
    """Convert unit-bearing property definition bounds to target units."""
    converted_definitions: list[m.PropertyDefinition] = []
    for item in definitions:
        if not item.units:
            converted_definitions.append(item)
            continue
        if item.units not in {"mm", "mil", "in", "um"}:
            raise PlainEDAError(
                "UNKNOWN_PROPERTY_UNIT",
                "A Board property unit cannot be converted safely.",
                f"properties.definitions[{item.name}].units",
            )
        units = Units(item.units, conversion.source.accuracy)
        owner = f"properties.definitions[{item.name}]"

        def bound(
            value: Decimal | None,
            field: str,
            *,
            bound_owner: str = owner,
            property_units: Units = units,
        ) -> Decimal | None:
            if value is None:
                return None
            change = convert_length(
                value,
                property_units,
                conversion.target,
                owner=bound_owner,
                field=field,
                quantization=POLICY_A,
            )
            conversion.report.append(change)
            return change.emitted

        converted_definitions.append(
            replace(
                item,
                minimum=bound(item.minimum, "minimum"),
                maximum=bound(item.maximum, "maximum"),
                units=conversion.target.name,
            )
        )
    return tuple(converted_definitions)


def _convert_properties_and_owners(
    conversion: _Conversion,
    board_properties: m.BoardProperties,
    logical: m.BoardLogical,
    placement: m.BoardPlacement,
    routing: m.BoardRouting,
) -> tuple[m.BoardProperties, m.BoardLogical, m.BoardPlacement, m.BoardRouting]:
    """Convert property definitions and all unit-bearing property values across sections."""
    properties_by_name = {item.name.casefold(): item for item in board_properties.definitions}
    converted_definitions = _convert_property_definitions(conversion, board_properties.definitions)
    logical = replace(
        logical,
        nets=tuple(
            replace(
                net,
                properties=tuple(
                    _convert_property_value(
                        conversion, value, f"logical.nets[{net.name}]", properties_by_name
                    )
                    for value in net.properties
                ),
            )
            for net in logical.nets
        ),
    )
    placement = replace(
        placement,
        components=tuple(
            replace(
                component,
                properties=tuple(
                    _convert_property_value(
                        conversion,
                        value,
                        f"placement.components[{component.refdes}]",
                        properties_by_name,
                    )
                    for value in component.properties
                ),
                pin_overrides=tuple(
                    replace(
                        override,
                        properties=tuple(
                            _convert_property_value(
                                conversion,
                                value,
                                f"placement.components[{component.refdes}].pins[{override.pin}]",
                                properties_by_name,
                            )
                            for value in override.properties
                        ),
                    )
                    for override in component.pin_overrides
                ),
            )
            for component in placement.components
        ),
    )
    routing = replace(
        routing,
        vias=tuple(
            replace(
                via,
                properties=tuple(
                    _convert_property_value(
                        conversion,
                        value,
                        f"routing.vias[index={index},net={via.net}]",
                        properties_by_name,
                    )
                    for value in via.properties
                ),
            )
            for index, via in enumerate(routing.vias)
        ),
    )
    assignments = tuple(
        replace(
            item,
            properties=tuple(
                _convert_property_value(
                    conversion,
                    value,
                    f"properties.assignments[{item.target}]",
                    properties_by_name,
                )
                for value in item.properties
            ),
        )
        for item in board_properties.assignments
    )
    properties = replace(
        board_properties,
        definitions=converted_definitions,
        values=tuple(
            _convert_property_value(conversion, value, "properties.values", properties_by_name)
            for value in board_properties.values
        ),
        assignments=assignments,
        groups=tuple(
            replace(
                group,
                vias=tuple(
                    _convert_via_locator(
                        conversion, via, f"properties.groups[{group.name}]", f"vias[{index}]"
                    )
                    for index, via in enumerate(group.vias)
                ),
                shapes=tuple(
                    replace(
                        shape,
                        boundary=conversion.geometry(
                            shape.boundary,
                            f"properties.groups[{group.name}].shapes[{index}]",
                            "boundary",
                        ),
                    )
                    for index, shape in enumerate(group.shapes)
                ),
            )
            for group in board_properties.groups
        ),
    )
    return properties, logical, placement, routing


def convert_board_units(
    board: m.Board, target: Units, *, source_only: bool = False
) -> ConvertedBoard:
    """Convert classified Board lengths, retaining loss rows and rejecting unknown owners.

    Source-only conversion may rewrite Board-owned File Footprints as canonical
    owned sources. Native extraction also converts owned embedded Footprints; shared
    Footprint references and unclassified nested owners remain fail-closed.
    """
    source = board.units
    if source == target:
        return ConvertedBoard(board, ())
    conversion = _Conversion(source, target)

    module_definitions = tuple(
        _convert_nested_definition(
            board, definition, conversion, source_only=source_only, module=True
        )
        for definition in board.module_definitions
    )
    via_structure_definitions = tuple(
        _convert_nested_definition(
            board, definition, conversion, source_only=source_only, module=False
        )
        for definition in board.via_structure_definitions
    )
    technology = _convert_technology(conversion, board.technology)
    design = _convert_design(conversion, board.design)
    constraints = _convert_constraints(conversion, board.constraints)
    logical = _convert_logical(conversion, board.logical)
    placement = _convert_placement(conversion, board.placement)
    routing = _convert_routing(conversion, board.routing)
    properties_by_name = {item.name.casefold(): item for item in board.properties.definitions}
    copper = _convert_copper(conversion, board.copper, properties_by_name)
    drawing = _convert_drawing(conversion, board.drawing)
    manufacturing = _convert_manufacturing(conversion, board.manufacturing)
    properties, logical, placement, routing = _convert_properties_and_owners(
        conversion, board.properties, logical, placement, routing
    )

    padstacks, _, _, raw_contact_rows = convert_contact_units(
        board.padstacks, (), (), source, target, default_quantization=POLICY_A
    )
    contact_rows: tuple[LengthConversion, ...] = raw_contact_rows
    conversion.report.extend(
        replace(item, owner="padstacks." + item.owner) for item in contact_rows
    )

    footprints: list[m.FootprintDefinition] = []
    for definition in board.footprints:
        converted, rows = convert_footprint(definition, target, source_only=source_only)
        footprints.append(converted)
        conversion.report.extend(rows)

    result = replace(
        board,
        units=target,
        design=design,
        technology=technology,
        constraints=constraints,
        logical=logical,
        placement=placement,
        routing=routing,
        copper=copper,
        drawing=drawing,
        manufacturing=manufacturing,
        properties=properties,
        footprints=tuple(footprints),
        padstacks=padstacks,
        module_definitions=module_definitions,
        via_structure_definitions=via_structure_definitions,
    )
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, 60)
        ctx.traps[decimal.Inexact] = False
        ctx.traps[decimal.Rounded] = False
        _verify_converted_topology(board, result)
        if any(
            row.quantized and row.owner.startswith(("routing.", "copper.", "padstacks."))
            for row in conversion.report
        ) or (
            any(
                row.quantized and row.owner.startswith(("placement.components[", "footprints["))
                for row in conversion.report
            )
            and bool(_component_contact_items(board, 0))
        ):
            _verify_preserved_partitions(board, result)
    return ConvertedBoard(result, tuple(conversion.report))
