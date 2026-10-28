"""Allow reporting noise, reject semantic edits and ambiguous native precision."""

import struct
import sys
import unittest
from decimal import ROUND_UP, Decimal, localcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.numbers import analytic, analytic_literal, grid


class NativeNumberTests(unittest.TestCase):
    def test_analytic_precision_preserves_binary_values_without_snapping_to_grid(self):
        units = Units("mil", 2)
        for raw in (
            "-250.19656165506382",
            "119.09343834493619",
            "4.9995276638452415",
            "0.12795000000000001",
        ):
            with self.subTest(raw=raw):
                value = analytic(Decimal(raw), units)
                self.assertEqual(struct.pack("d", float(raw)), struct.pack("d", float(value)))
                self.assertEqual(Decimal(analytic_literal(value, units)), value)
        self.assertEqual(
            analytic(Decimal("1.0000000000000002"), units), Decimal("1.0000000000000002")
        )
        for raw in ("413.37999999999988", "-413.37999999999988"):
            value = analytic(Decimal(raw), units)
            self.assertEqual(analytic(value, units), value)
            self.assertEqual(Decimal(analytic_literal(value, units)), value)
        with self.assertRaises(PlainEDAError) as caught:
            analytic_literal(Decimal("0.123456789012345678901"), units)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_ANALYTIC_PRECISION_UNSUPPORTED")
        with self.assertRaises(PlainEDAError):
            analytic(True, units)

    def test_float_reporting_is_independent_of_ambient_decimal_context(self):
        with localcontext() as context:
            context.prec = 3
            context.rounding = ROUND_UP
            self.assertEqual(
                grid(Decimal("0.69999999999999996"), Units("mm", 4)), Decimal("0.7000")
            )
            self.assertEqual(
                grid(Decimal("12345.699999999999"), Units("mm", 4)), Decimal("12345.7000")
            )

    def test_real_subgrid_edits_cannot_be_rounded_away(self):
        for value in ("0.70001", "-0.70001", "12345.70001"):
            with self.subTest(value=value), self.assertRaises(PlainEDAError) as failure:
                grid(Decimal(value), Units("mm", 4))
            self.assertEqual(failure.exception.diagnostic.code, "NATIVE_VALUE_OFF_GRID")

    def test_native_float_resolution_must_distinguish_the_design_grid(self):
        with self.assertRaises(PlainEDAError) as failure:
            grid(Decimal("100000000000000000000"), Units("mm", 6))
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_PRECISION_AMBIGUOUS")

    def test_centered_pad_bounds_can_be_half_grid_at_maximum_accuracy(self):
        self.assertEqual(
            grid(Decimal("0.0000005"), Units("mm", 6), extra_digits=1),
            Decimal("0.0000005"),
        )


if __name__ == "__main__":
    unittest.main()
