"""Deterministic chains from physical routing, independent of native path partition.

This is geometric normal form, not reconciliation of independently edited designs.
Explicit endpoint assertions and route-wide policies retain their declared scope.
"""

from bisect import bisect_left, bisect_right
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

from plaineda.board import model as m
from plaineda.board._codec import encode, mergeable
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json
from plaineda.core.geometry import Arc, Line, Point, minimum_rotation_index


def _point(at: Point) -> tuple[Decimal, Decimal]:
    return at.x, at.y


def _angle_key(
    start: Point, point: Point, center: Point, clockwise: bool
) -> tuple[int, Fraction]:
    """Order a point on the directed revolution beginning at ``start``."""
    sx = Fraction(start.x) - Fraction(center.x)
    sy = Fraction(start.y) - Fraction(center.y)
    dx = Fraction(point.x) - Fraction(center.x)
    dy = Fraction(point.y) - Fraction(center.y)
    dot = sx * dx + sy * dy
    cross = sx * dy - sy * dx
    if clockwise:
        cross = -cross
    position = dot / (abs(dot) + abs(cross))
    return (0, -position) if cross >= 0 else (1, position)


def _fraction_decimal(value: Fraction) -> Decimal:
    """Convert a finite decimal Fraction without using the active precision."""
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ValueError("A Board decimal must have a finite decimal representation")
    scale = max(twos, fives)
    numerator = value.numerator * (2 ** (scale - twos)) * (5 ** (scale - fives))
    coefficient = tuple(int(digit) for digit in str(abs(numerator)))
    return Decimal((int(numerator < 0), coefficient, -scale))


def _circular_route_projection(route: m.Route, barriers: frozenset[Point]) -> Table | None:
    """Return the seam-independent semantic row for one eligible circular route."""
    if (
        route.start_pin
        or route.end_pin
        or route.start_via
        or route.end_via
        or route.fixed
        or route.dynamic_fillet is not None
        or not route.segments
    ):
        return None
    if any(
        segment.taper
        or segment.static_fillet
        or segment.route_tab
        or segment.fixed
        or not isinstance(segment.geometry, Arc)
        for segment in route.segments
    ):
        return None
    first = route.segments[0].geometry
    assert isinstance(first, Arc)
    if first.start in barriers or first.end in barriers:
        return None
    if route.segments[-1].geometry.end != first.start:
        return None
    degree: dict[Point, int] = {}
    center = first.center
    clockwise = first.clockwise
    effective_width = route.width
    radius_squared: Fraction | None = None
    for segment in route.segments:
        geometry = segment.geometry
        assert isinstance(geometry, Arc)
        if geometry.center != center or geometry.clockwise != clockwise:
            return None
        if geometry.start in barriers or geometry.end in barriers:
            return None
        width = segment.width if segment.width is not None else route.width
        if width != effective_width:
            return None
        for point in (geometry.start, geometry.end):
            degree[point] = degree.get(point, 0) + 1
        start_x = Fraction(geometry.start.x) - Fraction(center.x)
        start_y = Fraction(geometry.start.y) - Fraction(center.y)
        end_x = Fraction(geometry.end.x) - Fraction(center.x)
        end_y = Fraction(geometry.end.y) - Fraction(center.y)
        current = start_x * start_x + start_y * start_y
        if current != end_x * end_x + end_y * end_y:
            return None
        if radius_squared is None:
            radius_squared = current
        elif radius_squared != current:
            return None
    if any(value != 2 for value in degree.values()):
        return None

    # Pick an exact ray which does not contain an endpoint. Its signed crossing
    # count is the winding number of the closed chain, so extra revolutions and
    # a reversed out-and-back pair remain distinct without trigonometry.
    ray: Point | None = None
    for y in range(len(degree) + 1):
        x = 1
        if all(
            (Fraction(point.x) - Fraction(center.x)) * y
            != (Fraction(point.y) - Fraction(center.y)) * x
            for point in degree
        ):
            ray = Point(center.x + Decimal(x), center.y + Decimal(y))
            break
    if ray is None:
        return None
    winding = 0
    for segment in route.segments:
        geometry = segment.geometry
        assert isinstance(geometry, Arc)
        ray_key = _angle_key(geometry.start, ray, center, geometry.clockwise)
        end_key = _angle_key(geometry.start, geometry.end, center, geometry.clockwise)
        if (0, Fraction(-1)) < ray_key < end_key:
            winding += -1 if geometry.clockwise else 1
    if abs(winding) != 1 or radius_squared is None:
        return None
    return Table(
        (
            ("center", (center.x, center.y)),
            ("layer", route.layer),
            ("net", route.net),
            ("radius_squared", _fraction_decimal(radius_squared)),
            ("width", effective_width),
        )
    )


def semantic_route_projection(
    routes: tuple[m.Route, ...], *, barriers: frozenset[Point] = frozenset()
) -> tuple[m.Route | Table, ...]:
    """Normalize routing and replace only isolated one-turn circular components."""
    normalized = normalize(routes, barriers=barriers)
    junction_degree: dict[tuple[str, str, Point], int] = {}
    for route in normalized:
        for segment in route.segments:
            for point in (segment.geometry.start, segment.geometry.end):
                key = (route.net, route.layer, point)
                junction_degree[key] = junction_degree.get(key, 0) + 1
    junctions: dict[tuple[str, str], frozenset[Point]] = {}
    for (net, layer, point), degree in junction_degree.items():
        if degree > 2:
            junctions[net, layer] = junctions.get((net, layer), frozenset()) | {point}
    result: list[m.Route | Table] = []
    for route in normalized:
        route_barriers = barriers | junctions.get((route.net, route.layer), frozenset())
        projected = _circular_route_projection(route, route_barriers)
        result.append(projected if projected is not None else route)
    return tuple(result)


def semantic_route_data(
    routes: tuple[m.Route, ...], *, barriers: frozenset[Point] = frozenset()
) -> tuple[Value, ...]:
    """Encode normalized routes using the seam-independent circular projection."""
    return tuple(
        item if isinstance(item, Table) else encode(item)
        for item in semantic_route_projection(routes, barriers=barriers)
    )


def validate_arcs(routes: tuple[m.Route, ...]) -> None:
    """Refuse unequal route arc radii before normalization can erase a joint."""
    for route_index, route in enumerate(routes):
        for segment_index, segment in enumerate(route.segments):
            geometry = segment.geometry
            if not isinstance(geometry, Arc):
                continue
            cx, cy = Fraction(geometry.center.x), Fraction(geometry.center.y)
            start_squared = (Fraction(geometry.start.x) - cx) ** 2 + (
                Fraction(geometry.start.y) - cy
            ) ** 2
            end_squared = (Fraction(geometry.end.x) - cx) ** 2 + (
                Fraction(geometry.end.y) - cy
            ) ** 2
            if start_squared != end_squared:
                raise PlainEDAError(
                    "BOARD_INVALID_ROUTE_ARC",
                    "Board route arcs require exactly equal start and end radii; "
                    "normalization will not repair authored geometry.",
                    f"routing.routes[{route_index}].segments[{segment_index}]",
                )


def _split_segment_at_barriers(
    segment: m.RouteSegment, barriers: frozenset[Point]
) -> list[m.RouteSegment]:
    geom = segment.geometry
    if not barriers:
        return [segment]
    start, end = geom.start, geom.end
    if isinstance(geom, Line):
        sx, sy = Fraction(start.x), Fraction(start.y)
        dx, dy = Fraction(end.x) - sx, Fraction(end.y) - sy
        pts_on_seg: list[Point] = []
        for b in barriers:
            if b in (start, end):
                continue
            cross = dx * (Fraction(b.y) - sy) - dy * (Fraction(b.x) - sx)
            if (
                cross == 0
                and min(start.x, end.x) <= b.x <= max(start.x, end.x)
                and min(start.y, end.y) <= b.y <= max(start.y, end.y)
            ):
                pts_on_seg.append(b)
        if not pts_on_seg:
            return [segment]
        pts_on_seg.sort(key=lambda p: dx * (Fraction(p.x) - sx) + dy * (Fraction(p.y) - sy))
        chain_pts = [start, *pts_on_seg, end]
        res: list[m.RouteSegment] = []
        for p1, p2 in zip(chain_pts, chain_pts[1:], strict=False):
            res.append(replace(segment, geometry=Line(p1, p2)))
        return res

    center = geom.center
    cw = geom.clockwise
    sx = Fraction(start.x) - Fraction(center.x)
    sy = Fraction(start.y) - Fraction(center.y)
    r_sq = sx * sx + sy * sy

    def angle_key(point: Point) -> tuple[int, Fraction]:
        dx = Fraction(point.x) - Fraction(center.x)
        dy = Fraction(point.y) - Fraction(center.y)
        dot = sx * dx + sy * dy
        cross = sx * dy - sy * dx
        if cw:
            cross = -cross
        # The normalized dot decreases on the first half-turn and increases
        # on the second, giving exact angular order without trigonometry.
        position = dot / (abs(dot) + abs(cross))
        return (0, -position) if cross >= 0 else (1, position)

    end_key = angle_key(end)
    pts_on_arc: list[tuple[tuple[int, Fraction], Point]] = []
    for b in barriers:
        if b in (start, end):
            continue
        dx = Fraction(b.x) - Fraction(center.x)
        dy = Fraction(b.y) - Fraction(center.y)
        b_r_sq = dx * dx + dy * dy
        if b_r_sq != r_sq:
            continue
        key = angle_key(b)
        if (0, Fraction(-1)) < key < end_key:
            pts_on_arc.append((key, b))

    if not pts_on_arc:
        return [segment]

    pts_on_arc.sort(key=lambda item: item[0])
    chain_pts = [start] + [p for _, p in pts_on_arc] + [end]
    res_arc: list[m.RouteSegment] = []
    for p1, p2 in zip(chain_pts, chain_pts[1:], strict=False):
        res_arc.append(replace(segment, geometry=Arc(p1, p2, center, cw)))
    return res_arc


def _reverse(segment: m.RouteSegment) -> m.RouteSegment:
    geometry = segment.geometry
    reversed_geometry = (
        Line(geometry.end, geometry.start)
        if isinstance(geometry, Line)
        else Arc(geometry.end, geometry.start, geometry.center, not geometry.clockwise)
    )
    return replace(segment, geometry=reversed_geometry)


def _rotation_is_less(
    left: tuple[str, ...], left_index: int, right: tuple[str, ...], right_index: int
) -> bool:
    """Compare two cyclic key sequences without materializing either rotation."""
    count = len(left)
    for offset in range(count):
        first = left[(left_index + offset) % count]
        second = right[(right_index + offset) % count]
        if first != second:
            return first < second
    return False


def _split_at_endpoints(edges: list[m.RouteSegment]) -> list[m.RouteSegment]:
    endpoints = sorted(
        {point for edge in edges for point in (edge.geometry.start, edge.geometry.end)},
        key=lambda point: point.x,
    )
    coordinates = [Fraction(point.x) for point in endpoints]
    result: list[m.RouteSegment] = []
    for edge in edges:
        geometry = edge.geometry
        if isinstance(geometry, Line):
            low_x, high_x = sorted((Fraction(geometry.start.x), Fraction(geometry.end.x)))
            low_y, high_y = sorted((Fraction(geometry.start.y), Fraction(geometry.end.y)))
        else:
            center_x, center_y = Fraction(geometry.center.x), Fraction(geometry.center.y)
            # The L1 radius bounds the entire sweep without roots or decimal rounding.
            radius = abs(Fraction(geometry.start.x) - center_x) + abs(
                Fraction(geometry.start.y) - center_y
            )
            low_x, high_x = center_x - radius, center_x + radius
            low_y, high_y = center_y - radius, center_y + radius
        selected = endpoints[bisect_left(coordinates, low_x) : bisect_right(coordinates, high_x)]
        candidates = frozenset(point for point in selected if low_y <= point.y <= high_y)
        result.extend(_split_segment_at_barriers(edge, candidates))
    return result


def normalize(
    routes: tuple[m.Route, ...], *, barriers: frozenset[Point] = frozenset()
) -> tuple[m.Route, ...]:
    """Exact endpoint splitting and traversal without authored IDs.

    Chain junctions are derived from exact endpoints. Geometrically crossing
    interiors are not split or interpreted as connectivity here.
    """
    validate_arcs(routes)
    preserved: list[m.Route] = []
    buckets: dict[tuple[str, str], list[m.RouteSegment]] = {}
    for route in routes:
        # Managed transitions have oriented ownership. Preserve their scope until
        # a canonical orientation for that specific managed feature is proved.
        protected = (
            route.start_pin
            or route.end_pin
            or route.start_via
            or route.end_via
            or route.fixed
            or route.dynamic_fillet
            or any(
                segment.taper or segment.static_fillet or segment.route_tab or segment.fixed
                for segment in route.segments
            )
        )
        if protected:
            preserved.append(route)
            continue
        bucket = buckets.setdefault((route.net, route.layer), [])
        for raw_segment in route.segments:
            for segment in _split_segment_at_barriers(raw_segment, barriers):
                selected = replace(segment, width=segment.width or route.width)
                if _point(selected.geometry.end) < _point(selected.geometry.start):
                    selected = _reverse(selected)
                bucket.append(selected)

    for (net, layer), edges in sorted(buckets.items()):
        edges = _split_at_endpoints(edges)
        edges.sort(key=lambda segment: canonical_json(encode(segment)))
        adjacent: dict[Point, list[int]] = {}
        for index, edge in enumerate(edges):
            adjacent.setdefault(edge.geometry.start, []).append(index)
            adjacent.setdefault(edge.geometry.end, []).append(index)
        visited: set[int] = set()

        def walk(
            start: Point,
            first: int,
            *,
            is_cycle: bool = False,
            edges: list[m.RouteSegment] = edges,
            adjacent: dict[Point, list[int]] = adjacent,
            visited: set[int] = visited,
            net: str = net,
            layer: str = layer,
        ) -> m.Route:
            chain: list[m.RouteSegment] = []
            at, index = start, first
            while index not in visited:
                visited.add(index)
                edge = edges[index]
                if edge.geometry.start != at:
                    edge = _reverse(edge)
                next_point = edge.geometry.end
                if chain and at not in barriers and mergeable(chain[-1], edge):
                    previous = chain[-1]
                    if isinstance(previous.geometry, Line):
                        new_geom = Line(previous.geometry.start, next_point)
                    else:
                        new_geom = Arc(
                            previous.geometry.start,
                            next_point,
                            previous.geometry.center,
                            previous.geometry.clockwise,
                        )
                    chain[-1] = replace(previous, geometry=new_geom)
                else:
                    chain.append(edge)
                if len(adjacent[next_point]) != 2 or next_point in barriers:
                    break
                following = [item for item in adjacent[next_point] if item not in visited]
                if not following:
                    break
                at, index = next_point, following[0]
            if (
                is_cycle
                and len(chain) > 1
                and chain[0].geometry.start not in barriers
                and mergeable(chain[-1], chain[0])
            ):
                if isinstance(chain[0].geometry, Line):
                    new_geom = Line(chain[-1].geometry.start, chain[0].geometry.end)
                else:
                    new_geom = Arc(
                        chain[-1].geometry.start,
                        chain[0].geometry.end,
                        chain[0].geometry.center,
                        chain[0].geometry.clockwise,
                    )
                chain[0] = replace(chain[0], geometry=new_geom)
                chain.pop()
            if is_cycle and len(chain) > 1:
                rev_chain = [_reverse(seg) for seg in reversed(chain)]
                forward_keys = tuple(canonical_json(encode(segment)) for segment in chain)
                reverse_keys = tuple(canonical_json(encode(segment)) for segment in rev_chain)
                forward_index = minimum_rotation_index(forward_keys)
                reverse_index = minimum_rotation_index(reverse_keys)
                if _rotation_is_less(
                    reverse_keys, reverse_index, forward_keys, forward_index
                ):
                    chain = rev_chain[reverse_index:] + rev_chain[:reverse_index]
                else:
                    chain = chain[forward_index:] + chain[:forward_index]
            width = chain[0].width
            if width is None:
                raise PlainEDAError(
                    "BOARD_INVALID_ROUTE", "A normalized physical route requires an exact width."
                )
            segments = tuple(
                replace(edge, width=None if edge.width == width else edge.width) for edge in chain
            )
            return m.Route(net, layer, width, segments)

        for at in sorted(adjacent, key=_point):
            if len(adjacent[at]) == 2 and at not in barriers:
                continue
            for index in adjacent[at]:
                if index not in visited:
                    preserved.append(walk(at, index))
        # Remaining components are closed loops. Edge order and orientation make
        # the selected start deterministic without adding a ring/path identity.
        for index, edge in enumerate(edges):
            if index not in visited:
                preserved.append(walk(edge.geometry.start, index, is_cycle=True))
    return tuple(sorted(preserved, key=lambda route: canonical_json(encode(route))))
