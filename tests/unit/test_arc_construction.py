"""Construction frames remain bounded and account for each authored contour centre."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Point
from plaineda.native.allegro.arc_construction import _center_origins, inputs, origins


class ArcConstructionTests(unittest.TestCase):
    def test_constructor_inputs_are_bounded_binary_neighbours_without_changing_the_target(self):
        import math

        target = Point(D("2738.5710476149957"), D("10036.561050869226"))
        candidates = inputs(target)
        self.assertEqual(candidates[0], target)
        self.assertEqual(len(candidates), len(set(candidates)))
        self.assertLessEqual(len(candidates), 64)
        self.assertGreater(len(candidates), 32)
        for candidate in candidates:
            for actual, original in ((candidate.x, target.x), (candidate.y, target.y)):
                self.assertEqual(actual, D(str(float(actual))))
                self.assertLessEqual(
                    abs(actual - original), D.from_float(math.ulp(float(original))) * 9
                )

    def test_compound_frames_include_later_centres_and_stay_on_the_declared_grid(self):
        units = Units("mil", 2)
        values = tuple(
            Arc(Point(0, 0), Point(1, 0), Point(D(x), D(y)))
            for x, y in (
                ("303.22", "18751"),
                ("559.2423730933534", "18692.973104506695"),
                ("304.58735370877787", "18475.001540879322"),
                ("47.22558836546363", "18692.96336674073"),
            )
        )
        candidates = origins(values, units)
        self.assertIn(Point(D("47.22"), D("18692.96")), candidates)
        self.assertEqual(len(set(candidates)), len(candidates))
        self.assertLessEqual(len(candidates), 256)
        self.assertIn(Point(D("-0.01"), D(0)), candidates)
        self.assertIn(Point(D(0), D("-2621.44")), candidates)
        established = _center_origins(values[0].center, units)
        self.assertEqual(candidates[: len(established)], established)
        self.assertNotIn(Point(0, 0), candidates)
        for point in candidates:
            self.assertEqual(point.x % units.quantum, 0)
            self.assertEqual(point.y % units.quantum, 0)

    def test_empty_and_zero_centres_do_not_add_construction_frames(self):
        units = Units("mil", 2)
        self.assertEqual(origins((), units), ())
        self.assertEqual(origins((Arc(Point(1, 0), Point(0, 1), Point(0, 0)),), units), ())

    def test_many_centres_do_not_expand_the_native_candidate_budget(self):
        values = tuple(
            Arc(Point(0, 0), Point(1, 0), Point(D(index), D(10000 + index)))
            for index in range(1000)
        )
        self.assertLessEqual(len(origins(values, Units("mil", 2))), 256)
