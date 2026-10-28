"""Native registration roundoff stays explicit and cannot hide ordinary edits."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.native.allegro.geometry_comparator import verify as ordinary
from plaineda.native.allegro.registered_geometry import verify


class RegisteredGeometryTests(unittest.TestCase):
    def test_cancellation_roundoff_has_a_frame_bound_and_explicit_field_record(self):
        units = Units("mil", 2)
        start, end = Point(D("-74.64"), D("-91.54")), Point(D("74.65"), D("-91.54"))
        expected = Curve(
            (Arc(start, end, Point(D("0.005"), D("-0.003575436575374")), True), Line(end, start)),
            True,
        )
        arc = expected.segments[0]
        observed = replace(
            expected,
            segments=(
                replace(arc, center=Point(D("0.005"), D("-0.0035754365753746242"))),
                expected.segments[1],
            ),
        )
        frame = Point(D("0.01"), D("13.28"))
        with self.assertRaises(PlainEDAError):
            ordinary(expected, observed, units, "master:arc")
        records = verify(expected, observed, units, "master:arc", (frame,))
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0].field.endswith("center.y"))
        self.assertLess(records[0].bound, D("0.000000000001"))
        self.assertEqual(records[0].source, arc.center.y)
        self.assertEqual(records[0].persisted, observed.segments[0].center.y)
        with self.assertRaises(PlainEDAError):
            verify(expected, observed, units, "master:arc", ())
        for changed in (
            replace(
                observed,
                segments=(
                    replace(
                        observed.segments[0], center=Point(D("0.005"), D("-0.003575436575474"))
                    ),
                    observed.segments[1],
                ),
            ),
            replace(
                observed,
                segments=(replace(observed.segments[0], clockwise=False), observed.segments[1]),
            ),
        ):
            with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                verify(expected, changed, units, "master:arc", (frame,))


if __name__ == "__main__":
    unittest.main()
