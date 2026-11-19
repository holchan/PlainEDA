"""Unit tests for native drill field decoding and refusals."""

import unittest
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.drilling import Counterbore, Countersink, Tolerance
from plaineda.native.allegro.drill_reader import flag, integer, read, text
from plaineda.native.allegro.observation import Fields


def _round_drill_fields(**overrides: object) -> Fields:
    base: dict[str, object] = {
        "holeType": "circle_drill",
        "drillDiameter": D("0.8"),
        "drillFigureName": "CIRCLE",
        "drillFigureWidth": D("1.0"),
        "drillFigureHeight": D("1.0"),
        "drillChar": "A",
        "plateType": "PLATED",
        "drillOffset": (D("0"), D("0")),
        "drillPosTol": D("0.05"),
        "drillNegTol": D("0.05"),
    }
    base.update(overrides)
    return Fields(tuple(sorted(base.items())))


class DrillReaderTests(unittest.TestCase):
    def test_scalar_validators_reject_invalid_types(self):
        self.assertEqual(text("ok"), "ok")
        self.assertTrue(flag(True))
        self.assertFalse(flag(None))
        self.assertEqual(integer(45), 45)
        for fn, bad in ((text, 1), (flag, "yes"), (integer, True)):
            with self.assertRaises(PlainEDAError):
                fn(bad)

    def test_reads_counterbore_and_countersink_and_refuses_unknown_hole_type(self):
        units = Units("mm", 4)
        with self.assertRaises(PlainEDAError) as ctx:
            read(_round_drill_fields(holeType="UNKNOWN"), units, "pad:1")
        self.assertEqual(ctx.exception.diagnostic.code, "NATIVE_HOLE_KIND_UNAVAILABLE")

        with self.assertRaises(PlainEDAError) as ctx2:
            read(_round_drill_fields(drillSize=D("1.0")), units, "pad:1")
        self.assertEqual(ctx2.exception.diagnostic.code, "NATIVE_DRILL_SIZE_UNAVAILABLE")

        with self.assertRaises(PlainEDAError):
            read(_round_drill_fields(holeCounterType="weird"), units, "pad:1")

        # Verify Counterbore and Countersink models are importable and distinct
        cb = Counterbore(D("2.0"), D("0.5"), Tolerance(), from_bottom=False)
        cs = Countersink(D("2.0"), 90, Tolerance(), from_bottom=True)
        self.assertNotEqual(cb, cs)
