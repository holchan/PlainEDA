"""Bounded Board CSet transport through Allegro's design-owned CSet APIs."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal

from plaineda.board import model as m
from plaineda.core.constraints import (
    ConstraintRuleValue,
    CSet,
    CSetLayerGroup,
    RuleCatalog,
    RuleScope,
    RuleType,
)
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Scalar
from plaineda.core.geometry import Arc, Circle, Geometry, Line, Path, Point
from plaineda.core.values import Units
from plaineda.footprint.constraints import (
    CONSTRAINTS_SCHEMA,
    LEGACY_SCHEMA,
    Constraints,
    cset_catalog,
)
from plaineda.native.allegro import constraints as native
from plaineda.native.allegro.observation import Observation

_SOURCE_FAMILIES = {native_family: source for source, native_family in native.CSET_FAMILIES.items()}
_UNVERIFIED_PHYSICAL_ZERO_RULES = frozenset(
    {"width_max", "dp_neck_gap", "dp_primary_gap", "necklength_max"}
)
_ELECTRICAL_MODE_CHECKS = frozenset(
    {"Impedance", "Maximum_Via_Count", "Relative_Propagation_Delay"}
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


def _state(board: m.Board, *, allow_physical_via_lists: bool = False) -> Constraints:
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


def plan(board: m.Board, *, allow_physical_via_lists: bool = False) -> tuple[str, ...]:
    require_supported_relations(board)
    if board.constraints.sets:
        raise PlainEDAError(
            "BOARD_UNSUPPORTED_CAPABILITY",
            "Typed Board ConstraintValues do not have a characterized native transport.",
            "constraints.sets",
        )
    result: list[str] = []
    if board.constraints.csets:
        layers, eligible = topology(board)
        state = _state(board, allow_physical_via_lists=allow_physical_via_lists)
        electrical_csets = tuple(cset for cset in state.csets if cset.family == "electrical")
        generic_state = replace(
            state,
            csets=tuple(cset for cset in state.csets if cset.family != "electrical"),
        )
        result.extend(
            native.plan(
                generic_state,
                units=board.units,
                layers=layers,
                eligible_layers=eligible,
            )
        )
        for cset in electrical_csets:
            cset_name = native.string(cset.name)
            result.extend(
                (
                    f"(setq pedaConstraint (axlCNSEcsetCreate {cset_name}))",
                    '(unless pedaConstraint (error "CONSTRAINT_CREATE_FAILED"))',
                )
            )
            for rule in cset.rules:
                result.append(
                    f"(unless (axlCNSEcsetValueSet {cset_name} '{rule.name} "
                    f"{native.literal(rule.value)}) (error \"CONSTRAINT_VALUE_FAILED\"))"
                )
            if cset.locked:
                result.append(
                    f"(unless (axlCNSCsetLock 'electrical {cset_name} t) "
                    '(error "CONSTRAINT_LOCK_FAILED"))'
                )
    if board.constraints.modes:
        modes = _profiled_modes(board.constraints.modes)
        result.extend(native.plan(Constraints(modes=modes, source_schema=LEGACY_SCHEMA)))
    return tuple(result)


def required_mode_apis(modes: tuple[m.ConstraintMode, ...]) -> tuple[str, ...]:
    """Return exactly the Allegro setters emitted for the selected mode families."""
    profiled = _profiled_modes(modes)
    setters = tuple(
        native.GENERIC_FAMILIES[mode.family][2]
        if mode.family in native.GENERIC_FAMILIES
        else "axlCNSEcsetModeSet"
        for mode in profiled
    )
    return tuple(dict.fromkeys(setters))


def _profiled_modes(modes: tuple[m.ConstraintMode, ...]) -> tuple[m.ConstraintMode, ...]:
    known = native.generic_modes()
    for mode in modes:
        if mode.family == "Electrical":
            # Keep Board Electrical modes restricted to named checks in this
            # product profile; Allegro's available checks vary by installation.
            if (
                mode.name not in _ELECTRICAL_MODE_CHECKS
                or mode.name not in native.DEFAULT_MODES
            ):
                raise PlainEDAError(
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                    "Only characterized Electrical Impedance, Maximum_Via_Count, and "
                    "Relative_Propagation_Delay checks are supported.",
                    mode.name,
                )
            if mode.value not in {"on", "off", "batch"}:
                raise PlainEDAError(
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                    "Electrical check modes accept only on, off or batch.",
                    f"{mode.name}={mode.value}",
                )
            continue
        if mode.family not in native.GENERIC_FAMILIES:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "Only Physical, Spacing, SameNet, and documented Electrical Impedance and "
                "Maximum_Via_Count and Relative_Propagation_Delay modes are supported.",
                mode.family,
            )
        if (mode.family, mode.name) not in known:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "The check name is not in the characterized Allegro mode profile.",
                f"{mode.family}.{mode.name}",
            )
        if mode.value not in {"on", "off"}:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "Physical, Spacing and SameNet check modes accept only on or off here.",
                f"{mode.family}.{mode.name}={mode.value}",
            )
    return modes


def _vias(value: Scalar, name: str) -> Scalar | tuple[str, ...]:
    if name != "vias":
        return value
    if not isinstance(value, str):
        raise PlainEDAError("BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via lists must be strings.")
    if value in {"", "VIA:"}:
        return ()
    if not value.startswith("VIA:") or not value.endswith(":"):
        raise PlainEDAError("BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via list syntax is unknown.")
    names = tuple(value[4:-1].split(":"))
    if any(not item for item in names):
        raise PlainEDAError(
            "BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via list has an empty member."
        )
    return names


def read_state(observed: Observation, units: Units, board: m.Board) -> m.BoardConstraints:
    """Decode Board CSet values and per-check modes as separate native owners."""
    definitions, modes = native.read_generic(observed, units)
    modes = (*modes, *native.read_electrical_modes(observed))
    try:
        modes = _profiled_modes(modes)
    except PlainEDAError as exc:
        raise PlainEDAError(
            "BOARD_NATIVE_CONSTRAINT_MODE_UNCLASSIFIED",
            "The observed mode cannot be represented by the characterized Board profile.",
            exc.diagnostic.location,
        ) from exc
    owner_locators: list[tuple[m.EntityId, str]] = []
    for item in observed.objects:
        attributes = dict(item.attributes.entries)
        name = attributes.get("name")
        if attributes.get("objType") == "net" and isinstance(name, str) and name:
            owner_locators.append((m.EntityId(f"net:{name}"), item.locator))
    root_attributes = dict(observed.object(observed.root).attributes.entries)
    inventory = dict(observed.inventory)
    net_class_owner_locators: tuple[str, ...] = ()
    if "ecsets" in root_attributes or "electrical_constraints" in inventory:
        # NetClass CSet links live on native group owners and are decoded by the
        # typed NetClass reader, not by the design/Net assignment reader below.
        from plaineda.native.allegro.board.connections import read_net_classes

        net_classes, _memberships = read_net_classes(observed)
        net_class_names = {net_class.name for net_class in net_classes}
        net_class_owner_locators = tuple(
            item.locator
            for item in observed.objects
            if dict(item.attributes.entries).get("name") in net_class_names
            and dict(item.attributes.entries).get("objType") in {"group", "netclass"}
            and "groupMembers" in dict(item.attributes.entries)
        )
    electrical = (
        native.read(
            observed,
            units,
            tuple(owner_locators),
            net_class_owner_locators=net_class_owner_locators,
        ).state.definitions
        if "ecsets" in root_attributes or "electrical_constraints" in inventory
        else ()
    )
    layers, eligible = topology(board)
    allowed_layers = set(layers)
    catalog = cset_catalog()
    electrical_csets: list[CSet] = []
    for definition in electrical:
        if definition.family != "Electrical":
            continue
        rules: list[ConstraintRuleValue] = []
        for value in definition.values:
            try:
                spec = catalog.find("electrical", value.name)
            except PlainEDAError as exc:
                raise PlainEDAError(
                    "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                    "This Electrical CSet value has no characterized typed Board route.",
                    f"{definition.name}.{value.name}",
                ) from exc
            if value.layer or spec.scope is not RuleScope.GLOBAL_CSET:
                raise PlainEDAError(
                    "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                    "Electrical CSet values must use a characterized CSet-wide owner.",
                    f"{definition.name}.{value.name}",
                )
            electrical_value: Scalar = value.value
            if spec.value_type is RuleType.INTEGER:
                if (
                    isinstance(electrical_value, Decimal)
                    and electrical_value == electrical_value.to_integral_value()
                ):
                    electrical_value = int(electrical_value)
                if type(electrical_value) is not int or electrical_value < 0:
                    raise PlainEDAError(
                        "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                        "Native Maximum_Via_Count must be an exact non-negative integer.",
                        f"{definition.name}.{value.name}={electrical_value}",
                    )
            else:
                raise PlainEDAError(
                    "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                    "This Electrical CSet value has no characterized typed Board route.",
                    f"{definition.name}.{value.name}",
                )
            rules.append(ConstraintRuleValue(value.name, electrical_value))
        electrical_csets.append(
            CSet(definition.name, "electrical", tuple(rules), locked=definition.locked)
        )
    result: list[CSet] = []
    for definition in definitions:
        family = _SOURCE_FAMILIES.get(definition.family)
        if family is None:
            raise PlainEDAError(
                "BOARD_NATIVE_CSET_UNCLASSIFIED", "Unknown native CSet family.", definition.family
            )
        common: dict[str, ConstraintRuleValue] = {}
        per_layer: dict[str, dict[str, ConstraintRuleValue]] = defaultdict(dict)
        global_values: dict[str, set[Scalar | tuple[str, ...]]] = defaultdict(set)
        for value in definition.values:
            spec = catalog.find(family, value.name)
            selected: Scalar | tuple[str, ...] = value.value
            if value.name == "vias":
                selected = _vias(selected, value.name)
            rule = ConstraintRuleValue(value.name, selected)
            if spec.scope is RuleScope.GLOBAL_CSET:
                global_values[value.name].add(selected)
                continue
            layer = value.layer.rsplit("/", 1)[-1]
            if layer not in allowed_layers:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_LAYER_UNSUPPORTED",
                    "Native CSet values refer to a layer outside the Board stackups.",
                    value.layer,
                )
            if value.name in per_layer[layer]:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_UNCLASSIFIED",
                    "Native layer aliases produce a repeated CSet owner.",
                    f"{definition.name}.{layer}.{value.name}",
                )
            per_layer[layer][value.name] = rule

        for name, values in global_values.items():
            if len(values) != 1:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_UNCLASSIFIED",
                    "A global CSet value differs between native layer queries.",
                    f"{definition.name}.{name}",
                )
            common[name] = ConstraintRuleValue(name, next(iter(values)))

        if eligible:
            candidates = set(per_layer[eligible[0]])
            for layer in eligible[1:]:
                candidates.intersection_update(per_layer[layer])
            for name in sorted(candidates):
                values = {per_layer[layer][name].value for layer in eligible}
                if len(values) == 1:
                    value = next(iter(values))
                    common[name] = ConstraintRuleValue(name, value)
                    for layer in eligible:
                        del per_layer[layer][name]

        grouped: dict[tuple[ConstraintRuleValue, ...], list[str]] = defaultdict(list)
        layer_order = {name: index for index, name in enumerate(layers)}
        for layer, layer_rules in per_layer.items():
            if layer_rules:
                grouped[
                    tuple(layer_rules[name] for name in sorted(layer_rules))
                ].append(layer)
        groups = tuple(
            CSetLayerGroup(tuple(sorted(names, key=layer_order.__getitem__)), rules)
            for rules, names in sorted(
                grouped.items(),
                key=lambda item: (
                    tuple(layer_order[name] for name in sorted(item[1])),
                    tuple((rule.name, repr(rule.value)) for rule in item[0]),
                ),
            )
        )
        result.append(
            CSet(
                definition.name,
                family,
                tuple(common[name] for name in sorted(common)),
                groups,
                definition.locked,
            )
        )
    return m.BoardConstraints(
        csets=tuple(
            sorted(
                (*result, *electrical_csets),
                key=lambda value: (value.family, value.name),
            )
        ),
        modes=modes,
    )


def read(observed: Observation, units: Units, board: m.Board) -> tuple[CSet, ...]:
    """Read the existing CSet-only view for callers that do not need mode state."""
    return read_state(observed, units, board).csets


def signature(
    board: m.Board, csets: tuple[CSet, ...] | None = None
) -> tuple[tuple[object, ...], ...]:
    """Compare sparse source CSets after native-profile default canonicalization."""
    layers, eligible = topology(board)
    selected = board.constraints.csets if csets is None else csets
    generic_selected = tuple(cset for cset in selected if cset.family != "electrical")
    signature_state = Constraints(csets=generic_selected, source_schema=CONSTRAINTS_SCHEMA)
    generic = native.cset_signature(
        signature_state, board.units, layers=layers, eligible_layers=eligible
    )
    electrical = tuple(
        (
            "Electrical",
            cset.name,
            cset.locked,
            tuple((rule.name, rule.value) for rule in cset.rules),
        )
        for cset in selected
        if cset.family == "electrical"
    )
    return tuple(sorted((*generic, *electrical)))
