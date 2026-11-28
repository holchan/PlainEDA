"""Arc partitioning preserves exact Board route geometry and sweep multiplicity."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board._codec import mergeable
from plaineda.board.routing import normalize
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Point
from tests.support import temporary_directory


class BoardArcNormalizationTests(unittest.TestCase):
    def test_translated_arc_partition_has_one_canonical_source(self):
        center = Point(D("100000000000000000000"), D("100000000000000000000"))
        start = Point(D("100000000000000000005"), center.y)
        joint = Point(D("100000000000000000003"), D("100000000000000000004"))
        end = Point(center.x, D("100000000000000000005"))
        whole = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Arc(start, end, center)),))
        split = replace(
            whole,
            segments=(
                m.RouteSegment(Arc(start, joint, center)),
                m.RouteSegment(Arc(joint, end, center)),
            ),
        )
        base = source.from_data(source.blank())
        base = replace(base, logical=m.BoardLogical((m.Net("N"),)))
        whole_board = replace(base, routing=m.BoardRouting((whole,)))
        split_board = replace(base, routing=m.BoardRouting((split,)))
        self.assertEqual(source.data(split_board), source.data(whole_board))
        with temporary_directory() as root:
            path = source.write_source(split_board, root / "board.toml")
            loaded = source.load(path).value
            self.assertEqual(source.data(loaded), source.data(whole_board))
            self.assertEqual(normalize(loaded.routing.routes), loaded.routing.routes)

    def test_exact_sweep_order_does_not_erase_full_or_extra_revolutions(self):
        ring = tuple(
            Point(D(x), D(y))
            for x, y in ((5, 0), (3, 4), (0, 5), (-3, 4), (-5, 0), (-3, -4), (0, -5), (3, -4))
        )
        center = Point(D(0), D(0))
        for clockwise in (False, True):
            step = -1 if clockwise else 1
            for start in range(8):
                for first_sweep in range(1, 8):
                    for second_sweep in range(1, 8):
                        a = ring[start]
                        b = ring[(start + step * first_sweep) % 8]
                        c = ring[(start + step * (first_sweep + second_sweep)) % 8]
                        with self.subTest(
                            clockwise=clockwise,
                            start=start,
                            sweeps=(first_sweep, second_sweep),
                        ):
                            first = m.RouteSegment(Arc(a, b, center, clockwise))
                            second = m.RouteSegment(Arc(b, c, center, clockwise))
                            self.assertEqual(
                                mergeable(first, second), first_sweep + second_sweep < 8
                            )

    def test_zero_sweep_arc_is_not_hidden_by_coalescing(self):
        center = Point(D(0), D(0))
        first = m.RouteSegment(Arc(Point(D(5), D(0)), Point(D(3), D(0)), center))
        second = m.RouteSegment(Arc(first.geometry.end, Point(D(0), D(5)), center))
        self.assertFalse(mergeable(first, second))
        route = m.Route("N", "TOP", D("0.2"), (first, second))
        with self.assertRaises(PlainEDAError) as caught:
            normalize((route,))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ARC")

    def test_near_full_revolution_keeps_its_exact_gap(self):
        center = Point(D(0), D(0))
        radius = D("1.0000000000000000000000000000000000000001")
        a = Point(radius, D(0))
        b = Point(radius.copy_negate(), D(0))
        c = Point(D("0.9999999999999999999999999999999999999999"), D("-2e-20"))
        route = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (m.RouteSegment(Arc(a, b, center)), m.RouteSegment(Arc(b, c, center))),
        )
        expected = replace(route, segments=(m.RouteSegment(Arc(a, c, center)),))
        self.assertEqual(normalize((route,)), normalize((expected,)))


if __name__ == "__main__":
    unittest.main()
