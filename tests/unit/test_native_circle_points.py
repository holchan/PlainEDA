"""Circle construction derives exact endpoints instead of changing the radius."""

import math
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Circle, Point
from plaineda.native.allegro.circle_points import anchor
from plaineda.native.allegro.geometry_comparator import verify
from plaineda.native.allegro.voids import circle_path


class CircleEndpointTests(unittest.TestCase):
    def test_an_oblique_grid_endpoint_preserves_the_analytic_circle(self):
        units = Units("mil", 2)
        circle = Circle(Point(D(0), D(0)), D("14.422205101855956"))
        point = anchor(circle, units)
        self.assertIsNotNone(point)
        self.assertEqual(point.x, point.x.quantize(units.quantum))
        self.assertEqual(point.y, point.y.quantize(units.quantum))
        persisted = Circle(circle.center, D(str(math.hypot(float(point.x), float(point.y)))))
        verify(circle, persisted, units, "circle:analytic")
        with self.assertRaises(PlainEDAError):
            verify(circle, Circle(circle.center, D("14.42")), units, "circle:quantized")
        program = "\n".join(circle_path(circle, D(0), units))
        self.assertIn("axlPathArcCenter", program)
        self.assertNotIn("axlPathStartCircle", program)
        self.assertEqual(circle.radius, D("14.422205101855956"))

    def test_existing_exact_axis_circles_keep_the_usual_constructor(self):
        circle = Circle(Point(D("1.25"), D("-0.75")), D(2))
        self.assertIsNone(anchor(circle, Units("mm", 4)))
        self.assertIn("axlPathStartCircle", "\n".join(circle_path(circle, D(0), Units("mm", 4))))

    def test_radius_prediction_uses_native_database_units_at_an_analytic_center(self):
        units = Units("mil", 2)
        source = Circle(Point(D("413.39"), D("413.3799999999999")), D("236.2200002116671"))
        point = anchor(source, units)
        self.assertIsNotNone(point)
        dbu = 10**units.accuracy
        dx = round(float(point.x) * dbu) - float(source.center.x) * dbu
        dy = round(float(point.y) * dbu) - float(source.center.y) * dbu
        persisted = Circle(source.center, D(str(math.sqrt(dx * dx + dy * dy) / dbu)))
        verify(source, persisted, units, "circle:dbu-distance")

    def test_an_unrepresentable_subgrid_circle_is_not_rounded_into_another_circle(self):
        with self.assertRaises(PlainEDAError) as failure:
            anchor(Circle(Point(D(0), D(0)), D("0.001")), Units("mil", 2))
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_CIRCLE_PRECISION_UNSUPPORTED")


if __name__ == "__main__":
    unittest.main()
