"""Validation tests for exact numeric values shared by Board constraints."""

import unittest
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError


class BoardConstraintValueValidationTests(unittest.TestCase):
    def test_relative_delay_requires_an_exact_finite_number_but_preserves_sign(self):
        self.assertEqual(
            m.ConstraintValues(relative_delay=D("-0.125")).relative_delay,
            D("-0.125"),
        )
        for value in (True, 1.25, D("NaN"), D("sNaN"), D("Infinity"), D("-Infinity")):
            for field in ("relative_delay", "minimum_width"):
                with self.subTest(value=value, field=field), self.assertRaises(PlainEDAError):
                    m.ConstraintValues(**{field: value})
        with self.assertRaises(PlainEDAError):
            m.ConstraintValues(minimum_width=D("-0.125"))


if __name__ == "__main__":
    unittest.main()
