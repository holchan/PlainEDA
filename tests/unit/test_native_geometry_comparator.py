"""Native roundoff is explicit, bounded, and cannot conceal geometry edits."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Circle, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.native.allegro.geometry_comparator import verify
from plaineda.native.allegro.voids import circle_path


class NativeGeometryComparatorTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mil", 2)
        self.circle = Circle(
            Point(D("-149.74259842519686"), D("41.46173228346456")), D("5.002598725121572")
        )

    def test_circle_radius_normalization_reports_source_persisted_and_bound(self):
        self.assertIsNone(verify(self.circle, self.circle, self.units, "art:circle"))
        native = replace(self.circle, radius=D("5.00259872512159"))
        with localcontext() as context:
            context.prec = 3
            result = verify(self.circle, native, self.units, "art:circle")
        self.assertIsNotNone(result)
        self.assertEqual(result.source, self.circle.radius)
        self.assertEqual(result.persisted, native.radius)
        self.assertLess(result.bound, D("0.000000000001"))
        self.assertEqual(result.document().get("classification"), "CANONICALIZED_EQUIVALENT")

    def test_circle_roundoff_cannot_hide_real_radius_center_or_path_edits(self):
        for geometry in (
            replace(self.circle, radius=self.circle.radius + D("0.000000000001")),
            replace(self.circle, radius=self.circle.radius + self.units.quantum),
            replace(
                self.circle,
                center=Point(self.circle.center.x + D("0.00000000000001"), self.circle.center.y),
            ),
            Curve((Line(Point(D(0), D(0)), Point(D(1), D(0))),)),
        ):
            with self.subTest(geometry=geometry), self.assertRaises(PlainEDAError):
                verify(self.circle, geometry, self.units, "art:circle")
        huge = Circle(Point(D("100000000000000000000"), D(0)), D(1))
        with self.assertRaises(PlainEDAError):
            verify(huge, replace(huge, radius=D(2)), self.units, "art:circle")
        small = Circle(Point(D(0), D(0)), D("0.000000001"))
        with self.assertRaises(PlainEDAError):
            verify(
                small,
                replace(small, radius=small.radius + D("0.0000000000000001")),
                self.units,
                "art:circle",
            )

    def test_circular_shape_path_uses_analytic_constructor_and_float_width(self):
        program = "\n".join(circle_path(self.circle, D(0), self.units))
        self.assertIn("axlPathStartCircle", program)
        self.assertIn("5.002598725121572) 0.0)", program)
        self.assertNotIn("axlPathArcCenter", program)
        with self.assertRaises(PlainEDAError):
            circle_path(self.circle, D("0.00001"), self.units)

    def test_arc_construction_does_not_allow_small_analytic_centre_changes(self):
        for start, end, center, changed in (
            (
                ("5089.2", "-229.53"),
                ("5130.93", "-229.53"),
                ("5110.065", "-229.5266750529482"),
                "-229.52667505294824",
            ),
            (
                ("9476.03", "2007.79"),
                ("9472.87", "2006.25"),
                ("9475.594372824353", "2004.6718064123643"),
                "2004.6718064123647",
            ),
        ):
            arc = Arc(Point(*map(D, start)), Point(*map(D, end)), Point(*map(D, center)))
            expected = Curve((arc,))
            actual = Curve((replace(arc, center=Point(arc.center.x, D(changed))),))
            self.assertIsNone(verify(expected, expected, self.units, "art:arc"))
            with self.assertRaises(PlainEDAError) as mismatch:
                verify(expected, actual, self.units, "art:arc")
            self.assertEqual(mismatch.exception.diagnostic.code, "NATIVE_GEOMETRY_MISMATCH")
