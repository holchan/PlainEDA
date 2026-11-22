"""Convert the typed physical dimensions owned by an extracted Board."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from math import isqrt

from plaineda.board import model as m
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
from plaineda.footprint.contacts import convert_contact_units
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import convert_sources_units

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
        if not row.owner.startswith(shared_owner_prefixes)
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
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    ):
        return True
    return False


def _segment_distance_sq(p1: Point, p2: Point, q1: Point, q2: Point) -> Decimal:
    if _segments_intersect(p1, p2, q1, q2):
        return Decimal(0)
    return min(
        _dist_point_to_segment_sq(p1, q1, q2),
        _dist_point_to_segment_sq(p2, q1, q2),
        _dist_point_to_segment_sq(q1, p1, p2),
        _dist_point_to_segment_sq(q2, p1, p2),
    )


def _segments_collide(
    s1: m.RouteSegment, w1: Decimal, s2: m.RouteSegment, w2: Decimal
) -> bool:
    g1, g2 = s1.geometry, s2.geometry
    if isinstance(g1, Line) and isinstance(g2, Line):
        threshold = (w1 + w2) / Decimal(2)
        min_x1 = min(g1.start.x, g1.end.x) - threshold
        max_x1 = max(g1.start.x, g1.end.x) + threshold
        min_y1 = min(g1.start.y, g1.end.y) - threshold
        max_y1 = max(g1.start.y, g1.end.y) + threshold
        min_x2 = min(g2.start.x, g2.end.x)
        max_x2 = max(g2.start.x, g2.end.x)
        min_y2 = min(g2.start.y, g2.end.y)
        max_y2 = max(g2.start.y, g2.end.y)
        if max_x2 < min_x1 or min_x2 > max_x1 or max_y2 < min_y1 or min_y2 > max_y1:
            return False
        dist_sq = _segment_distance_sq(g1.start, g1.end, g2.start, g2.end)
        return dist_sq <= threshold * threshold
    return False


def _routes_collide(route_a: m.Route, route_b: m.Route) -> bool:
    for s1 in route_a.segments:
        w1 = s1.width or route_a.width
        for s2 in route_b.segments:
            w2 = s2.width or route_b.width
            if _segments_collide(s1, w1, s2, w2):
                return True
    return False


def _convert_routing(conversion: _Conversion, routing: m.BoardRouting) -> m.BoardRouting:
    """Convert Board routes, vias, and via arrays."""
    routes = tuple(
        _convert_route(conversion, route, route_index)
        for route_index, route in enumerate(routing.routes)
    )
    for i, r1 in enumerate(routes):
        orig_r1 = routing.routes[i]
        for j in range(i + 1, len(routes)):
            r2 = routes[j]
            orig_r2 = routing.routes[j]
            if r1.layer != r2.layer or r1.net == r2.net:
                continue
            if _routes_collide(r1, r2):
                if not _routes_collide(orig_r1, orig_r2):
                    raise PlainEDAError(
                        "BOARD_UNIT_CONVERSION_ROUTE_COLLISION",
                        f"Unit quantization caused distinct-net tracks '{r1.net}' and '{r2.net}' "
                        f"to collide on layer '{r1.layer}'.",
                        f"routing.routes[index={i},net={r1.net}]",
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
    return ConvertedBoard(result, tuple(conversion.report))
