"""Exact via barriers survive routing normalization and source reconstruction."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.routing import normalize
from plaineda.core.geometry import Arc, Line, Point
from tests.fixtures.board_vias import via_board
from tests.support import temporary_directory


class BoardRoutingBarrierTests(unittest.TestCase):
    def test_off_line_via_does_not_bend_route_during_source_normalization(self):
        start = Point(D(0), D(0))
        end = Point(D("1e30"), D("1e30"))
        near = Point(D("500000000000000000000000000000"), D("500000000000000000000000000001"))
        base = via_board()
        route = m.Route("SIG_A", "TOP", D("0.2"), (m.RouteSegment(Line(start, end)),))
        authored = replace(
            base,
            routing=m.BoardRouting(
                routes=(route,),
                vias=(m.Via("SIG_A", near, base.padstacks[0].name, "TOP", "BOTTOM"),),
            ),
        )
        normalized = source.from_data(source.data(authored))
        self.assertEqual(normalized.routing.routes, (route,))
        self.assertEqual(normalized.routing.vias, authored.routing.vias)
        with temporary_directory() as root:
            path = source.write_source(authored, root / "board.toml")
            loaded = source.load(path).value
            self.assertEqual(loaded.routing.routes, (route,))
            self.assertEqual(source.data(loaded), source.data(authored))

    def test_line_barriers_preserve_exact_membership_and_order_at_any_precision(self):
        points = tuple(
            Point(D(value), D(value))
            for value in (
                "0",
                "500000000000000000000000000000",
                "500000000000000000000000000001",
                "500000000000000000000000000002",
                "1e30",
            )
        )
        off_line = Point(points[1].x, points[2].y)
        outside = Point(D("-1"), D("-1"))
        barriers = frozenset((*points, off_line, outside))
        expected = {Line(a, b) for a, b in zip(points, points[1:], strict=False)}
        for precision in (6, 28, 80):
            for reverse in (False, True):
                with self.subTest(precision=precision, reverse=reverse), localcontext() as context:
                    context.prec = precision
                    ends = (points[-1], points[0]) if reverse else (points[0], points[-1])
                    route = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Line(*ends)),))
                    result = normalize((route,), barriers=barriers)
                    self.assertEqual(
                        {segment.geometry for item in result for segment in item.segments}, expected
                    )
                    self.assertEqual(normalize(result, barriers=barriers), result)

    def test_arc_barriers_follow_minor_major_and_wrapped_sweeps_exactly(self):
        ring = tuple(
            Point(D(x), D(y))
            for x, y in ((5, 0), (3, 4), (0, 5), (-3, 4), (-5, 0), (-3, -4), (0, -5), (3, -4))
        )
        center = Point(D(0), D(0))
        for first in range(len(ring)):
            for distance in (1, 3, 4, 7):
                for clockwise in (False, True):
                    step = -1 if clockwise else 1
                    points = tuple(
                        ring[(first + step * i) % len(ring)] for i in range(distance + 1)
                    )
                    with self.subTest(first=first, distance=distance, clockwise=clockwise):
                        route = m.Route(
                            "N",
                            "TOP",
                            D("0.2"),
                            (m.RouteSegment(Arc(points[0], points[-1], center, clockwise)),),
                        )
                        result = normalize((route,), barriers=frozenset(ring))
                        arcs = [segment.geometry for item in result for segment in item.segments]
                        self.assertEqual(len(arcs), distance)
                        for a, b in zip(points, points[1:], strict=False):
                            self.assertEqual(
                                sum(
                                    arc == Arc(a, b, center, clockwise)
                                    or arc == Arc(b, a, center, not clockwise)
                                    for arc in arcs
                                ),
                                1,
                            )

    def test_nearby_barriers_cannot_acquire_false_circle_membership(self):
        radius = D("1000000000000000000000001")
        start, end, center = Point(radius, D(0)), Point(D(0), radius), Point(D(0), D(0))
        near = Point(D("999999999999999999999999"), D("2000000000000.0001"))
        route = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Arc(start, end, center)),))
        self.assertEqual(normalize((route,), barriers=frozenset({near})), normalize((route,)))

    def test_explicit_endpoint_and_fixed_route_scopes_are_not_split(self):
        start, end, center = Point(D(5), D(0)), Point(D(0), D(5)), Point(D(0), D(0))
        route = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Arc(start, end, center)),))
        barriers = frozenset({Point(D(3), D(4))})
        for protected in (
            replace(route, fixed=True),
            replace(route, start_pin="U1.1"),
            replace(route, end_via=m.ViaLocator(end, "V", "TOP", "BOTTOM")),
        ):
            with self.subTest(protected=protected):
                self.assertEqual(normalize((protected,), barriers=barriers), (protected,))

    def test_exact_arc_barriers_survive_translation_small_angles_and_direction(self):
        cases = (
            ("0", "5", (("4", "3"), ("3", "4"))),
            ("100000000000000000000", "5", (("4", "3"), ("3", "4"))),
            ("0", "1000000000000000000000001", (("999999999999999999999999", "2000000000000"),)),
        )
        for origin, radius, offsets in cases:
            center = Point(D(origin), D(origin))
            start = Point(D(origin) + D(radius), D(origin))
            end = Point(D(origin), D(origin) + D(radius))
            barriers = frozenset(Point(D(origin) + D(x), D(origin) + D(y)) for x, y in offsets)
            for clockwise in (False, True):
                with self.subTest(origin=origin, radius=radius, clockwise=clockwise):
                    arc = Arc(end, start, center, True) if clockwise else Arc(start, end, center)
                    route = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(arc),))
                    result = normalize((route,), barriers=barriers)
                    self.assertEqual(len(result), len(barriers) + 1)
                    endpoints = [
                        point
                        for item in result
                        for segment in item.segments
                        for point in (segment.geometry.start, segment.geometry.end)
                    ]
                    for barrier in barriers:
                        self.assertEqual(endpoints.count(barrier), 2)
                    self.assertEqual(normalize(result, barriers=barriers), result)
                    self.assertTrue(
                        all(item.net == "N" and item.width == D("0.2") for item in result)
                    )

    def test_source_roundtrip_keeps_a_translated_arc_via_as_a_route_boundary(self):
        center = Point(D("100000000000000000000"), D("100000000000000000000"))
        start = Point(D("100000000000000000005"), center.y)
        end = Point(center.x, D("100000000000000000005"))
        barrier = Point(D("100000000000000000003"), D("100000000000000000004"))
        base = via_board()
        authored = replace(
            base,
            routing=m.BoardRouting(
                routes=(
                    m.Route("SIG_A", "TOP", D("0.2"), (m.RouteSegment(Arc(start, end, center)),)),
                ),
                vias=(m.Via("SIG_A", barrier, base.padstacks[0].name, "TOP", "BOTTOM"),),
            ),
        )
        document = source.data(authored)
        normalized = source.from_data(document)
        self.assertEqual(len(normalized.routing.routes), 2)
        with temporary_directory() as root:
            path = source.write_source(authored, root / "board.toml")
            loaded = source.load(path).value
            second_path = source.write_source(loaded, root / "second" / "board.toml")
            self.assertEqual(source.load(second_path).document, source.data(loaded))
        self.assertEqual(source.data(loaded), document)
        self.assertEqual(loaded.routing.vias, authored.routing.vias)
        endpoints = {
            point
            for route in loaded.routing.routes
            for segment in route.segments
            for point in (segment.geometry.start, segment.geometry.end)
        }
        self.assertEqual(endpoints, {start, end, barrier})


if __name__ == "__main__":
    unittest.main()
