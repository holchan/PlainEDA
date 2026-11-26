"""Native contact numbers retain exact grid and angle semantics in caller contexts."""

import unittest
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from fractions import Fraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import Units
from plaineda.native.allegro.contacts import angle, coordinate, point


class NativeContactNumberTests(unittest.TestCase):
    def contexts(self):
        for precision in (1, 3, 28):
            for rounding in (ROUND_DOWN, ROUND_UP):
                for trapped in (False, True):
                    yield precision, rounding, trapped

    def test_exact_native_grid_decisions_preserve_caller_state(self):
        values = tuple(
            Decimal(value)
            for value in ("0", "-0.0000", "12.125", "-12.125", "1e100", "0.0001", "0.00001")
        )
        for unit in ("mm", "mil", "in", "um"):
            for accuracy in (0, 2, 4, 6):
                units = Units(unit, accuracy)
                for value in values:
                    exact = (Fraction(value) * 10**accuracy).denominator == 1
                    for precision, rounding, trapped in self.contexts():
                        with (
                            self.subTest(
                                units=units, value=value, precision=precision, trapped=trapped
                            ),
                            localcontext() as context,
                        ):
                            context.prec = precision
                            context.rounding = rounding
                            context.Emin, context.Emax, context.clamp = -1, 0, 1
                            for signal in context.traps:
                                context.traps[signal] = trapped
                            context.clear_flags()
                            before = context.copy()
                            if exact:
                                self.assertEqual(
                                    Fraction(coordinate(value, units)), Fraction(value)
                                )
                            else:
                                with self.assertRaises(PlainEDAError) as refused:
                                    coordinate(value, units)
                                self.assertEqual(
                                    refused.exception.diagnostic.code, "OFF_NATIVE_GRID"
                                )
                            self.assertFalse(any(context.flags.values()))
                            self.assertEqual(context.traps, before.traps)
                            self.assertEqual(
                                (context.prec, context.rounding, context.Emin, context.Emax),
                                (before.prec, before.rounding, before.Emin, before.Emax),
                            )

    def test_grid_valid_angles_are_exact_half_open_turns(self):
        for text in ("383.125", "-383.125", "-336.875", "360", "-720", "0.0001", "1e100"):
            value = Decimal(text)
            expected = Fraction(value) % 360
            for precision, rounding, trapped in self.contexts():
                with (
                    self.subTest(value=value, precision=precision, trapped=trapped),
                    localcontext() as context,
                ):
                    context.prec = precision
                    context.rounding = rounding
                    context.Emin, context.Emax, context.clamp = -1, 0, 1
                    for signal in context.traps:
                        context.traps[signal] = trapped
                    context.clear_flags()
                    result = angle(value)
                    self.assertEqual(Fraction(result), expected)
                    self.assertGreaterEqual(result, 0)
                    self.assertLess(result, 360)
                    self.assertFalse(any(context.flags.values()))

    def test_angles_keep_the_existing_four_decimal_grid(self):
        for text in ("0.00001", "383.12501", "-0.00001"):
            with self.subTest(value=text), self.assertRaises(PlainEDAError) as refused:
                angle(Decimal(text))
            self.assertEqual(refused.exception.diagnostic.code, "OFF_NATIVE_GRID")

    def test_nonfinite_and_out_of_bounds_values_keep_explicit_diagnostics(self):
        for text in ("NaN", "Infinity", "-Infinity", "1e101", "1e-101"):
            with self.subTest(value=text), self.assertRaises(PlainEDAError) as refused:
                coordinate(Decimal(text), Units("mm", 4))
            self.assertEqual(refused.exception.diagnostic.code, "INVALID_NUMBER")

    def test_point_emission_is_exact_and_does_not_round_to_the_grid(self):
        value = Point(Decimal("12.125"), Decimal("-0.0001"))
        with localcontext() as context:
            context.prec, context.Emax = 1, 0
            context.clear_flags()
            self.assertEqual(point(value, Units("mm", 4)), "(list 12.125 -0.0001)")
            self.assertFalse(any(context.flags.values()))
        with self.assertRaises(PlainEDAError):
            point(value, Units("mm", 2))


if __name__ == "__main__":
    unittest.main()
