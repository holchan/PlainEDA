"""Board CSet validation, topology, and characterized region geometry helpers."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from plaineda.board import model as m
from plaineda.core.constraints import RuleCatalog, RuleScope, RuleType
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Geometry, Line, Path, Point
from plaineda.footprint.constraints import (
    CONSTRAINTS_SCHEMA,
    Constraints,
    cset_catalog,
)

_UNVERIFIED_PHYSICAL_ZERO_RULES = frozenset(
    {"width_max", "dp_neck_gap", "dp_primary_gap", "necklength_max"}
)
_NATIVE_CONTEXT = "board_brd_25.1_s010"


def _require_board_cset_rule(
    catalog: RuleCatalog, family: str, rule_name: str, location: str
) -> None:
    """Require owner-specific native evidence before emitting a Board CSet rule."""
    spec = catalog.find(family, rule_name)
    if _NATIVE_CONTEXT not in spec.verified_contexts:
        raise PlainEDAError(
            "BOARD_CSET_RULE_UNVERIFIED",
            f"Constraint rule {rule_name!r} has no verified Board route for the current "
            "native profile.",
            location,
            "Keep the source unchanged; this rule remains gated until its Board owner is "
            "characterized.",
        )


def topology(board: m.Board) -> tuple[tuple[str, ...], tuple[str, ...]]:
    layers = tuple(
        dict.fromkeys(
            name for stackup in board.technology.effective_stackups for name in stackup.layers
        )
    ) or tuple(layer.name for layer in board.technology.effective_layers)
    if not layers:
        layers = ("TOP", "BOTTOM")
    eligible = tuple(
        layer.name
        for layer in board.technology.effective_layers
        if layer.name in layers
        and layer.function in {m.LayerFunction.SIGNAL, m.LayerFunction.PLANE}
    )
    return layers, eligible


def validate_zero_special_values(board: m.Board) -> None:
    """Refuse Board builds whose zero-special semantics are characterized only for Footprint."""
    for index, cset in enumerate(board.constraints.csets):
        authored_groups = [("rules", cset.rules)]
        authored_groups.extend(
            (f"layers[{group_index}]", group.rules)
            for group_index, group in enumerate(cset.layers)
        )
        for group_name, rules in authored_groups:
            for rule in rules:
                if (
                    cset.family == "physical"
                    and rule.name in _UNVERIFIED_PHYSICAL_ZERO_RULES
                    and isinstance(rule.value, int | Decimal)
                    and not isinstance(rule.value, bool)
                    and rule.value == 0
                ):
                    raise PlainEDAError(
                        "BOARD_CSET_ZERO_SEMANTICS_UNVERIFIED",
                        "Zero-means-unused behavior for this Physical rule is characterized "
                        "for Footprint, not for Board. The Board builder refuses this explicit "
                        "zero until its native meaning is verified.",
                        f"constraints.csets[{index}].{group_name}.{rule.name}",
                        "The source remains valid and unchanged; omitting the value preserves "
                        "Board defaults or inheritance and is not an equivalent conversion.",
                    )


def cset_state(board: m.Board, *, allow_physical_via_lists: bool = False) -> Constraints:
    unsupported = tuple(
        item.family
        for item in board.constraints.csets
        if item.family not in {"physical", "spacing", "same_net", "electrical"}
    )
    if unsupported:
        raise PlainEDAError(
            "BOARD_CSET_FAMILY_UNSUPPORTED",
            "This Board CSet family has no native transport.",
            unsupported[0],
        )
    validate_zero_special_values(board)
    catalog = cset_catalog()
    for index, cset in enumerate(board.constraints.csets):
        authored_groups = [("rules", cset.rules)]
        authored_groups.extend(
            (f"layers[{group_index}]", group.rules)
            for group_index, group in enumerate(cset.layers)
        )
        for group_name, rules in authored_groups:
            for rule in rules:
                if allow_physical_via_lists and cset.family == "physical" and rule.name == "vias":
                    if isinstance(rule.value, tuple) and any(":" in name for name in rule.value):
                        raise PlainEDAError(
                            "BOARD_CSET_VIA_NAME_UNREPRESENTABLE",
                            "A Via List name cannot contain the native ':' separator.",
                            f"constraints.csets[{index}].{group_name}.{rule.name}",
                        )
                    continue
                if cset.family == "electrical":
                    continue
                _require_board_cset_rule(
                    catalog,
                    cset.family,
                    rule.name,
                    f"constraints.csets[{index}].{group_name}.{rule.name}",
                )
        if cset.family == "electrical":
            if cset.layers:
                raise PlainEDAError(
                    "BOARD_ELECTRICAL_CSET_LAYERS_UNSUPPORTED",
                    "Electrical CSet layer scopes are not characterized.",
                    f"constraints.csets[{index}].layers",
                )
            if not cset.locked:
                raise PlainEDAError(
                    "BOARD_CSET_FAMILY_UNSUPPORTED",
                    "Electrical CSet definitions in this Board profile must be locked.",
                    f"constraints.csets[{index}].locked",
                )
            for rule in cset.rules:
                try:
                    spec = catalog.find("electrical", rule.name)
                except PlainEDAError as exc:
                    raise PlainEDAError(
                        "BOARD_ELECTRICAL_CSET_VALUES_UNSUPPORTED",
                        "Only the characterized global Electrical Maximum_Via_Count value "
                        "is supported.",
                        f"constraints.csets[{index}].rules.{rule.name}",
                    ) from exc
                if (
                    spec.value_type is not RuleType.INTEGER
                    or spec.scope is not RuleScope.GLOBAL_CSET
                ):
                    raise PlainEDAError(
                        "BOARD_ELECTRICAL_CSET_VALUES_UNSUPPORTED",
                        "Only the characterized global Electrical Maximum_Via_Count value "
                        "is supported.",
                        f"constraints.csets[{index}].rules.{rule.name}",
                    )
    return Constraints(csets=board.constraints.csets, source_schema=CONSTRAINTS_SCHEMA)


def require_supported_relations(board: m.Board) -> None:
    """Permit only characterized global and Region-owned constraint relations."""
    if not board.constraints.class_pairs and not board.constraints.regions:
        return
    _require_region_shape_count_profile(board.constraints.regions)
    from plaineda.board.validation import normalized_csets

    classes = {value.name: value for value in board.constraints.net_classes}
    csets = normalized_csets(board)
    region_names = {value.name for value in board.constraints.regions}
    for index, pair in enumerate(board.constraints.class_pairs):
        location = f"constraints.class_pairs[{index}]"
        first, second = (classes.get(name) for name in pair.classes)
        if (
            first is None
            or second is None
            or first.domain != m.NetClassDomain.SPACING
            or second.domain != m.NetClassDomain.SPACING
        ):
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "This Board profile supports only global or Region-scoped Class-Class relations "
                "between two Spacing NetClasses.",
                location,
                "Physical, SameNet, Electrical, and mixed-domain relations remain fail-closed.",
            )
        if pair.region is not None and pair.region not in region_names:
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "A regional Class-Class relation must name the declared Region owner.",
                f"{location}.region={pair.region}",
            )
        if pair.classes[0] == pair.classes[1] and not any(
            net.classes.spacing == pair.classes[0] for net in board.logical.nets
        ):
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "A Spacing self-pair requires a directly populated Spacing NetClass.",
                f"{location}.classes={pair.classes[0]}",
            )
        matching = tuple(
            value for value in csets if value.name == pair.cset and value.family == "spacing"
        )
        if len(matching) != 1:
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "A Class-Class relation must reference exactly one Spacing CSet.",
                f"{location}.cset={pair.cset}",
                "Physical, SameNet, or ambiguous CSet owners remain fail-closed.",
            )

    if not board.constraints.regions:
        return
    regions = board.constraints.regions
    folded_names = [region.name.casefold() for region in regions]
    if len(folded_names) != len(set(folded_names)):
        raise _region_unsupported(
            "Region names must be unique under native case normalization.", "constraints.regions"
        )

    bounds: list[tuple[str, tuple[Decimal, Decimal, Decimal, Decimal]]] = []
    for region in regions:
        location = f"constraints.regions[{region.name}]"
        if region.name != region.name.upper():
            raise _region_unsupported(
                "Allegro persists Region names in uppercase; source must use that observed name.",
                f"{location}.name",
            )
        if region.layers != ("CONSTRAINT REGION/OUTER_LAYERS",):
            raise _region_unsupported(
                "Each characterized Region uses CONSTRAINT REGION/OUTER_LAYERS.",
                f"{location}.layers",
            )
        if len(region.shapes) > 1 and (
            len(region.class_rules) != 1
            or region.class_rules[0].domain is not m.NetClassDomain.PHYSICAL
        ):
            raise _region_unsupported(
                "A multi-shape Region requires exactly one Physical Region-Class relation.",
                f"{location}.class_rules",
            )
        shape_bounds: list[tuple[Decimal, Decimal, Decimal, Decimal]] = []
        has_unqualified_geometry = False
        for shape_index, shape in enumerate(region.shapes):
            shape_location = f"{location}.shapes[{shape_index}]"
            if shape.layer != "CONSTRAINT REGION/OUTER_LAYERS":
                raise _region_unsupported(
                    "Every Region shape uses CONSTRAINT REGION/OUTER_LAYERS.",
                    f"{shape_location}.layer",
                )
            if characterized_region_rectangle(shape.geometry):
                shape_bounds.append(_rectangle_bounds(shape.geometry))
                continue
            if not characterized_region_general_geometry(shape.geometry):
                raise _region_unsupported(
                    "Region geometry must be a rectangle, a circle, a simple closed line-only "
                    "polygon, or a closed circular arc sector with two radial lines.",
                    f"{shape_location}.geometry",
                )
            has_unqualified_geometry = True
        if has_unqualified_geometry and (len(regions) != 1 or len(region.shapes) != 1):
            raise _region_unsupported(
                "Nonrectangular Region geometry is only represented by one shape in one Region "
                "while its native behavior remains unqualified.",
                f"{location}.shapes",
            )
        for first_index, first in enumerate(shape_bounds):
            for second in shape_bounds[first_index + 1 :]:
                if _closed_rectangles_intersect(first, second):
                    raise _region_unsupported(
                        "Shapes owned by one Region must be disjoint in this profile.",
                        f"{location}.shapes",
                    )
        if len(region.class_rules) > 1:
            raise _region_unsupported(
                "Each Region may own at most one Region-Class relation in this profile.",
                f"{location}.class_rules",
            )
        if not has_unqualified_geometry:
            bounds.extend((region.name, shape_bounds_item) for shape_bounds_item in shape_bounds)
        for index, rule in enumerate(region.class_rules):
            rule_location = f"{location}.class_rules[{index}]"
            net_class = classes.get(rule.class_name)
            if (
                rule.domain not in {m.NetClassDomain.PHYSICAL, m.NetClassDomain.SPACING}
                or net_class is None
            ):
                raise _region_unsupported(
                    "Only Physical or Spacing Region-Class relations are characterized.",
                    rule_location,
                )
            if net_class.domain != rule.domain:
                raise _region_unsupported(
                    "The Region-Class domain must match its NetClass.",
                    f"{rule_location}.class={rule.class_name}",
                )
            membership_field = (
                "physical" if rule.domain is m.NetClassDomain.PHYSICAL else "spacing"
            )
            if not any(
                getattr(net.classes, membership_field) == rule.class_name
                for net in board.logical.nets
            ):
                raise _region_unsupported(
                    "Allegro retains a NetClass only when it has direct Net membership.",
                    f"{rule_location}.class={rule.class_name}",
                )
            allowed_families = (
                {"physical"}
                if rule.domain is m.NetClassDomain.PHYSICAL
                else {"spacing", "same_net"}
            )
            matching = tuple(
                value
                for value in csets
                if value.name == rule.cset and value.family in allowed_families
            )
            if len(matching) != 1:
                raise _region_unsupported(
                    "A Region-Class relation must name exactly one compatible CSet.",
                    f"{rule_location}.cset={rule.cset}",
                )

    for first_index, (first_name, first) in enumerate(bounds):
        for second_name, second in bounds[first_index + 1 :]:
            if first_name == second_name:
                # Same-owner overlap was reported above with the more precise child path.
                continue
            if _closed_rectangles_intersect(first, second):
                raise _region_unsupported(
                    "Shapes owned by different Regions must be disjoint because overlapping "
                    "Region-Class precedence is uncharacterized.",
                    f"constraints.regions[{first_name},{second_name}]",
                )


def _require_region_shape_count_profile(regions: tuple[m.Region, ...]) -> None:
    """Keep supported Region child counts to the characterized collection profiles."""
    if not regions:
        return
    region_count = len(regions)
    shape_counts = tuple(len(region.shapes) for region in regions)
    supported = (
        (region_count == 1 and 1 <= shape_counts[0] <= 3)
        or (region_count == 2 and shape_counts in {(1, 1), (2, 2)})
        or (3 <= region_count <= 5 and all(count == 1 for count in shape_counts))
    )
    if supported:
        return
    raise _region_unsupported(
        "Region shape collections are characterized only as one Region with one to three "
        "rectangles (or one circle/simple line polygon), two Regions with one rectangle each or "
        "exactly two rectangles each, or three to five Regions with one rectangle each.",
        "constraints.regions",
    )


def region_class_native_family(board: m.Board, rule: m.RegionClassRule) -> str:
    """Resolve a Region-Class CSet to the exact Allegro classTable field family."""
    from plaineda.board.validation import normalized_csets

    allowed: set[str] = set()
    if rule.domain is m.NetClassDomain.PHYSICAL:
        allowed = {"physical"}
    elif rule.domain is m.NetClassDomain.SPACING:
        allowed = {"spacing", "same_net"}
    matching = tuple(
        cset
        for cset in normalized_csets(board)
        if cset.name == rule.cset and cset.family in allowed
    )
    if len(matching) != 1:
        raise PlainEDAError(
            "BOARD_REGION_CLASS_CSET_UNSUPPORTED",
            "A Region-Class relation must resolve to one characterized native CSet field.",
            f"{rule.domain.value}:{rule.cset}",
        )
    return matching[0].family


def _region_unsupported(message: str, location: str) -> PlainEDAError:
    return PlainEDAError(
        "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        message,
        location,
        "Keep the source; this Allegro profile is limited to the independently "
        "characterized Region slice.",
    )


def characterized_region_rectangle(boundary: object) -> bool:
    if not isinstance(boundary, Path) or not boundary.closed or len(boundary.segments) != 4:
        return False
    if not all(isinstance(segment, Line) for segment in boundary.segments):
        return False
    points = tuple(segment.start for segment in boundary.segments)
    if len(set(points)) != 4:
        return False
    if any(
        (segment.start.x != segment.end.x and segment.start.y != segment.end.y)
        for segment in boundary.segments
    ):
        return False
    xs = {point.x for point in points}
    ys = {point.y for point in points}
    if len(xs) != 2 or len(ys) != 2:
        return False
    corners = {(x, y) for x in xs for y in ys}
    return {(point.x, point.y) for point in points} == corners


def characterized_region_general_geometry(boundary: object) -> bool:
    """Accept circles, simple line polygons, and circular arc sectors.

    Allegro's Region APIs accept shape members, and the shared shape writer can
    construct these boundaries. Native save/reopen is still required before
    treating any newly added boundary family as qualified.
    """
    if isinstance(boundary, Circle):
        return True
    if characterized_region_arc_sector(boundary):
        return True
    if (
        not isinstance(boundary, Path)
        or not boundary.closed
        or len(boundary.segments) < 3
        or not all(isinstance(segment, Line) for segment in boundary.segments)
    ):
        return False

    points = tuple(segment.start for segment in boundary.segments)
    if len(points) != len(set(points)) or _polygon_area_twice(points) == 0:
        return False
    count = len(points)
    for index, current in enumerate(points):
        previous = points[index - 1]
        following = points[(index + 1) % count]
        if (
            _orientation(previous, current, following) == 0
            and not _on_segment(previous, following, current)
        ):
            return False
    for first in range(count):
        first_end = (first + 1) % count
        for second in range(first + 1, count):
            second_end = (second + 1) % count
            if first_end == second or second_end == first:
                continue
            if _line_segments_intersect(
                points[first], points[first_end], points[second], points[second_end]
            ):
                return False
    return True


def characterized_region_arc_sector(boundary: object) -> bool:
    """Recognize one exact circular arc closed by its two radii to the center."""
    if not isinstance(boundary, Path) or not boundary.closed or len(boundary.segments) != 3:
        return False
    arcs = tuple(segment for segment in boundary.segments if isinstance(segment, Arc))
    lines = tuple(segment for segment in boundary.segments if isinstance(segment, Line))
    if len(arcs) != 1 or len(lines) != 2:
        return False
    arc = arcs[0]
    start_radius = (arc.start.x - arc.center.x) ** 2 + (arc.start.y - arc.center.y) ** 2
    end_radius = (arc.end.x - arc.center.x) ** 2 + (arc.end.y - arc.center.y) ** 2
    if start_radius == 0 or start_radius != end_radius:
        return False
    expected_radii = {
        frozenset((arc.start, arc.center)),
        frozenset((arc.end, arc.center)),
    }
    actual_radii = {frozenset((line.start, line.end)) for line in lines}
    return len(expected_radii) == 2 and actual_radii == expected_radii


def normalize_region_arc_sector(boundary: Geometry) -> Geometry:
    """Normalize ring start and winding without changing sector geometry."""
    if not characterized_region_arc_sector(boundary):
        return boundary
    assert isinstance(boundary, Path)
    segments = tuple(
        segment for segment in boundary.segments if isinstance(segment, (Arc, Line))
    )
    if len(segments) != len(boundary.segments):
        return boundary

    def key(segment: Arc | Line) -> tuple[object, ...]:
        if isinstance(segment, Arc):
            return (
                0,
                segment.start.x,
                segment.start.y,
                segment.end.x,
                segment.end.y,
                segment.center.x,
                segment.center.y,
                segment.clockwise,
            )
        return (1, segment.start.x, segment.start.y, segment.end.x, segment.end.y)

    rotations = tuple(
        candidate[index:] + candidate[:index]
        for candidate in (
            segments,
            tuple(
                Arc(segment.end, segment.start, segment.center, not segment.clockwise)
                if isinstance(segment, Arc)
                else Line(segment.end, segment.start)
                for segment in reversed(segments)
            ),
        )
        for index in range(len(candidate))
    )
    canonical = min(rotations, key=lambda candidate: tuple(key(segment) for segment in candidate))
    return replace(boundary, segments=canonical)


def _polygon_area_twice(points: tuple[Point, ...]) -> Decimal:
    return sum(
        (
            first.x * second.y - second.x * first.y
            for first, second in zip(points, (*points[1:], points[0]), strict=True)
        ),
        Decimal(0),
    )


def _orientation(first: Point, second: Point, third: Point) -> int:
    cross = (second.x - first.x) * (third.y - first.y) - (second.y - first.y) * (third.x - first.x)
    return (cross > 0) - (cross < 0)


def _on_segment(first: Point, second: Point, point: Point) -> bool:
    return min(first.x, second.x) <= point.x <= max(first.x, second.x) and min(
        first.y, second.y
    ) <= point.y <= max(first.y, second.y)


def _line_segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    ab_c = _orientation(a, b, c)
    ab_d = _orientation(a, b, d)
    cd_a = _orientation(c, d, a)
    cd_b = _orientation(c, d, b)
    if ab_c == 0 and _on_segment(a, b, c):
        return True
    if ab_d == 0 and _on_segment(a, b, d):
        return True
    if cd_a == 0 and _on_segment(c, d, a):
        return True
    if cd_b == 0 and _on_segment(c, d, b):
        return True
    return ab_c * ab_d < 0 and cd_a * cd_b < 0


def _rectangle_bounds(boundary: object) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Return min/max X/Y after the strict rectangular boundary predicate succeeds."""
    if not isinstance(boundary, Path):
        raise _region_unsupported("Region boundaries must be rectangular paths.", "boundary")
    points = tuple(segment.start for segment in boundary.segments)
    xs = tuple(point.x for point in points)
    ys = tuple(point.y for point in points)
    return min(xs), max(xs), min(ys), max(ys)


def _closed_rectangles_intersect(
    first: tuple[Decimal, Decimal, Decimal, Decimal],
    second: tuple[Decimal, Decimal, Decimal, Decimal],
) -> bool:
    """Treat shared edges and corners as intersections of closed Region shapes."""
    return max(first[0], second[0]) <= min(first[1], second[1]) and max(
        first[2], second[2]
    ) <= min(first[3], second[3])
