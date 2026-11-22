"""Deterministic chains from physical routing, independent of native path partition.

This is geometric normal form, not reconciliation of independently edited designs.
Explicit endpoint assertions and route-wide policies retain their declared scope.
"""

from dataclasses import replace
from decimal import Decimal

from plaineda.board import model as m
from plaineda.board._codec import encode, mergeable
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.core.geometry import Arc, Line, Point


def _point(at: Point) -> tuple[Decimal, Decimal]:
    return at.x, at.y


def _split_segment_at_barriers(
    segment: m.RouteSegment, barriers: frozenset[Point]
) -> list[m.RouteSegment]:
    geom = segment.geometry
    if not isinstance(geom, Line) or not barriers:
        return [segment]
    start, end = geom.start, geom.end
    pts_on_seg: list[Point] = []
    for b in barriers:
        if b in (start, end):
            continue
        cross = (end.x - start.x) * (b.y - start.y) - (end.y - start.y) * (b.x - start.x)
        if (
            cross == 0
            and min(start.x, end.x) <= b.x <= max(start.x, end.x)
            and min(start.y, end.y) <= b.y <= max(start.y, end.y)
        ):
            pts_on_seg.append(b)
    if not pts_on_seg:
        return [segment]
    pts_on_seg.sort(key=lambda p: (p.x - start.x) ** 2 + (p.y - start.y) ** 2)
    chain_pts = [start, *pts_on_seg, end]
    res: list[m.RouteSegment] = []
    for p1, p2 in zip(chain_pts, chain_pts[1:], strict=False):
        res.append(replace(segment, geometry=Line(p1, p2)))
    return res


def _reverse(segment: m.RouteSegment) -> m.RouteSegment:
    geometry = segment.geometry
    reversed_geometry = (
        Line(geometry.end, geometry.start)
        if isinstance(geometry, Line)
        else Arc(geometry.end, geometry.start, geometry.center, not geometry.clockwise)
    )
    return replace(segment, geometry=reversed_geometry)


def normalize(
    routes: tuple[m.Route, ...], *, barriers: frozenset[Point] = frozenset()
) -> tuple[m.Route, ...]:
    """Linear traversal plus sorting; multiplicity survives without authored IDs.

    Chain junctions are derived from exact endpoints. Geometrically crossing
    interiors are not split or interpreted as connectivity here.
    """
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
                    chain[-1] = replace(
                        previous, geometry=Line(previous.geometry.start, next_point)
                    )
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
                chain[0] = replace(
                    chain[0], geometry=Line(chain[-1].geometry.start, chain[0].geometry.end)
                )
                chain.pop()
            if is_cycle and len(chain) > 1:
                k = len(chain)
                candidates: list[list[m.RouteSegment]] = []
                for i in range(k):
                    candidates.append(chain[i:] + chain[:i])
                rev_chain = [_reverse(seg) for seg in reversed(chain)]
                for i in range(k):
                    candidates.append(rev_chain[i:] + rev_chain[:i])
                chain = min(candidates, key=lambda c: tuple(canonical_json(encode(s)) for s in c))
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
