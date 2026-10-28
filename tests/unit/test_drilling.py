"""Manufacturing metadata must remain explicit and reject lossy constructor cases."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Padstack
from plaineda.footprint.drilling import (
    Counterbore,
    DrillSymbol,
    Manufacturing,
    Multidrill,
    Tolerance,
    slot_symbol,
)
from plaineda.native.allegro.drilling import plan, verify
from plaineda.native.allegro.observation import Fields


class DrillingTests(unittest.TestCase):
    def test_null_dimensions_and_slot_characters_remain_explicit_and_validated(self):
        null = DrillSymbol("NULL", D(95), D(95), "M")
        self.assertEqual(DrillSymbol.read(null.document()), null)
        self.assertEqual(null.document().require("width"), D(95))
        for width, height, shape in (
            (D(2), D(4), "OBLONG_Y"),
            (D(4), D(2), "OBLONG_X"),
            (D(2), D(2), "OBLONG_X"),
        ):
            symbol = replace(slot_symbol("OVAL_SLOT", width, height), characters="OD")
            self.assertEqual(symbol.shape, shape)
            document = table(freeze({"width": width, "height": height})).with_field(
                "symbol", symbol.document()
            )
            value = Manufacturing.read(document, "OVAL_SLOT")
            self.assertEqual(value.symbol, symbol)
            self.assertIn(
                '?drillChar "OD"',
                plan(
                    Drill("OVAL_SLOT", width, height, "PLATED", Point(D(0), D(0)), value),
                    Units("mil", 2),
                ),
            )
        for width, height in ((D(-1), D(1)), (D(1), D(-1))):
            with self.assertRaises(PlainEDAError):
                DrillSymbol("NULL", width, height)

    def test_manufacturing_fields_have_conditional_ownership_and_bounded_layouts(self):
        def recipe(drill):
            return table(
                freeze(
                    {
                        "schema": "plaineda/footprint-padstack/1",
                        "id": "padstack:drilled",
                        "name": "Drilled",
                        "usage": "THROUGH",
                        "drill": drill,
                        "pads": [],
                    }
                )
            )

        base = {"kind": "CIRCLE_DRILL", "diameter": D("0.5"), "plating": "PLATED"}
        valid = base | {"tolerance": [D("0.03"), D("0.04")], "actual": {"diameter": D("0.58")}}
        self.assertEqual(
            Padstack.read(recipe(valid)).drill.manufacturing.tolerance,
            Tolerance(D("0.03"), D("0.04")),
        )
        for drill in (
            base | {"tolerance": [D("0.03"), D("-0.04")]},
            base | {"actual": {"width": 1, "height": 2}},
            base
            | {"counter": {"kind": "BORE", "diameter": D("0.4"), "depth": 1, "from_bottom": True}},
            base
            | {
                "counter": {
                    "kind": "SINK",
                    "diameter": 1,
                    "angle": 90,
                    "depth": 1,
                    "from_bottom": False,
                }
            },
            base | {"symbol": {"shape": "CIRCLE", "width": 1, "height": 1, "characters": "ABCD"}},
            base | {"backdrill": {"diameter": D("0.3"), "symbol": {"shape": "NULL"}}},
            base
            | {"multidrill": {"rows": 101, "columns": 100, "clearance_x": 1, "clearance_y": 1}},
        ):
            with self.subTest(drill=drill), self.assertRaises(PlainEDAError):
                Padstack.read(recipe(drill))
        for data in (
            (0, 1, D(1), D(1), False),
            (1, 2, D(0), D(1), False),
            (2, 1, D(1), D(0), False),
        ):
            with self.assertRaises(PlainEDAError):
                Multidrill(*data)
        self.assertEqual(Multidrill(1, 3, D(20), D(0), False).clearance_y, D(0))
        self.assertEqual(Multidrill(3, 1, D(0), D(20), False).clearance_x, D(0))
        drill = Drill(
            "CIRCLE_DRILL",
            D("0.5"),
            D("0.5"),
            "PLATED",
            Point(D(0), D(0)),
            Manufacturing(counter=Counterbore(D(1), D("0.25"), Tolerance(), False)),
        )
        with self.assertRaisesRegex(PlainEDAError, "side"):
            plan(drill, Units("mm", 4))
        drill = replace(
            drill,
            manufacturing=Manufacturing(
                counter=Counterbore(D(1), D("0.250123"), Tolerance(), True)
            ),
        )
        self.assertIn("0.250123", plan(drill, Units("mm", 4)))
        self.assertIn("?holeCounterFromBottom t", plan(drill, Units("mm", 4)))

    def test_actual_hole_and_tolerance_mutations_are_independently_detected(self):
        data = {
            "kind": "CIRCLE_DRILL",
            "diameter": D("0.5"),
            "plating": "PLATED",
            "tool_size": "T05",
            "tolerance": [D("0.03"), D("0.04")],
            "actual": {"diameter": D("0.58"), "tolerance": [D("0.02"), D("0.03")]},
        }
        manufacturing = Manufacturing.read(table(freeze(data)), "CIRCLE_DRILL")
        drill = Drill(
            "CIRCLE_DRILL", D("0.5"), D("0.5"), "PLATED", Point(D(0), D(0)), manufacturing
        )
        fields = dict(
            drillToolSize="T05",
            holeTolerance=(D("0.03"), D("0.04")),
            holeToleranceY=(D(0), D(0)),
            drillNonStandard=None,
            drillFigureName="NULL",
            drillFigureWidth=D(0),
            drillFigureHeight=D(0),
            drillChar="",
            actualHoleDiameter=D("0.58"),
            actualHoleTolerance=(D("0.02"), D("0.03")),
            actualSlotWidth=D(0),
            actualSlotHeight=D(0),
            actualSlotHeightTolerance=(D(0), D(0)),
            holeCounterType=None,
            holeCounterDiameter=D(0),
            holeCounterDepth=D(0),
            holeCounterAngle=0,
            holeCounterFromBottom=None,
            holeCounterTolerance=(D(0), D(0)),
            backdrillDiameter=None,
            backdrillFigureName=None,
            backdrillFigureChar=None,
            backdrillFigureWidth=None,
            backdrillFigureHeight=None,
            multiDrillData=None,
        )
        verify(drill, Fields(tuple(fields.items())), Units("mm", 4), "test")
        for changes in (
            {"actualHoleDiameter": D("0.57")},
            {"holeTolerance": (D("0.04"), D("0.03"))},
            {"actualHoleTolerance": (D(0), D(0))},
            {"drillToolSize": "T06"},
            {"multiDrillData": (2, 3, D(1), D(1), True)},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                verify(drill, Fields(tuple((fields | changes).items())), Units("mm", 4), "test")


if __name__ == "__main__":
    unittest.main()
