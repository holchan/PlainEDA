"""Max's adaptive arc projection stays under the authored design grid."""

import math
import unittest
from decimal import Decimal as D

from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Cubic, Line, Path, Point
from plaineda.native.max.projection import project


def bezier(curve: Cubic, t: float) -> tuple[float, float]:
    u = 1 - t
    weights = (u**3, 3 * u**2 * t, 3 * u * t**2, t**3)
    points = (curve.start, curve.control1, curve.control2, curve.end)
    return (
        sum(weight * float(point.x) for weight, point in zip(weights, points, strict=True)),
        sum(weight * float(point.y) for weight, point in zip(weights, points, strict=True)),
    )


class MaxProjectionTests(unittest.TestCase):
    def test_adaptive_arc_fitting_uses_fewer_curves_with_subgrid_hausdorff_bound(self):
        for unit, accuracy, radius, sweep_degrees in (
            ("mm", 4, 1.0, 90),
            ("mm", 4, 10.0, 270),
            ("mil", 3, 10.0, 270),
            ("in", 4, 1.0, 180),
        ):
            with self.subTest(unit=unit, accuracy=accuracy, radius=radius, sweep=sweep_degrees):
                units = Units(unit, accuracy)
                sweep = math.radians(sweep_degrees)
                start = Point(D(str(radius)), D(0))
                end = Point(
                    D(str(radius * math.cos(sweep))),
                    D(str(radius * math.sin(sweep))),
                )
                center = Point(D(0), D(0))
                arc = Arc(start, end, center)
                trailing_line = Line(end, Point(end.x + D(1), end.y))
                projected = project(Path((arc, trailing_line)), units)
                curves = tuple(
                    segment for segment in projected.segments if isinstance(segment, Cubic)
                )

                baseline_count = math.ceil(abs(sweep) / math.radians(1))
                self.assertLess(len(curves), baseline_count)
                self.assertEqual(projected.segments[-1], trailing_line)

                start_angle = math.atan2(float(start.y - center.y), float(start.x - center.x))
                end_angle = math.atan2(float(end.y - center.y), float(end.x - center.x))
                observed_sweep = (end_angle - start_angle) % (2 * math.pi)
                delta = observed_sweep / len(curves)
                measured_hausdorff = 0.0
                for index, curve in enumerate(curves):
                    for sample in range(1025):
                        t = sample / 1024
                        angle = start_angle + delta * (index + t)
                        exact = (
                            float(center.x) + radius * math.cos(angle),
                            float(center.y) + radius * math.sin(angle),
                        )
                        fitted = bezier(curve, t)
                        measured_hausdorff = max(
                            measured_hausdorff,
                            math.hypot(exact[0] - fitted[0], exact[1] - fitted[1]),
                        )
                analytic_bound = math.sqrt(2) * radius * delta**4 / 384
                grid = float(units.quantum)
                self.assertLessEqual(measured_hausdorff, analytic_bound + 1e-12)
                self.assertLess(analytic_bound, grid)
                self.assertLess(measured_hausdorff, grid)


if __name__ == "__main__":
    unittest.main()
