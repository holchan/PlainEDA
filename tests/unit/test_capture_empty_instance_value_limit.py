"""Fail-closed boundary for a placed Value Capture cannot persist exactly."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.runtime import Runtime
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.support import temporary_directory


def scenario() -> Schematic:
    symbol = Symbol(
        "resistor",
        "Resistor",
        (
            Unit(
                "main",
                (
                    View(
                        "normal",
                        pins=(
                            Pin("IN", "IN", 0, Point(0, 0), Point(0, 0)),
                            Pin("GND", "GND", 1, Point(20, 0), Point(20, 0)),
                        ),
                    ),
                ),
            ),
        ),
        mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
    )
    return Schematic(
        "blank-value",
        "Blank value",
        (
            Page(
                "page",
                "Page",
                (
                    Instance("R1", "resistor", "main", Point(D(100), D(100))),
                    Instance(
                        "R2",
                        "resistor",
                        "main",
                        Point(D(200), D(100)),
                        properties=Table((("Value", ""),)),
                    ),
                ),
            ),
        ),
        (symbol,),
    )


class CaptureEmptyInstanceValueLimitTests(unittest.TestCase):
    def test_missing_or_nonempty_value_keeps_existing_plan_path(self):
        authored = scenario()
        page = authored.pages[0]
        missing = replace(
            authored,
            pages=(
                replace(
                    page,
                    instances=(
                        page.instances[0],
                        replace(page.instances[1], properties=Table()),
                    ),
                ),
            ),
        )
        nonempty = replace(
            authored,
            pages=(
                replace(
                    page,
                    instances=(
                        page.instances[0],
                        replace(
                            page.instances[1],
                            properties=Table((("Value", "R-220"),)),
                        ),
                    ),
                ),
            ),
        )
        capture = NativeCapture(Runtime(Path("C:/unused-runtime")))
        with temporary_directory() as root:
            missing_plan = capture.plan_schematic(missing, root / "missing.xml")
            nonempty_plan = capture.plan_schematic(nonempty, root / "nonempty.xml")
        self.assertEqual(missing_plan.pages[0].instances[1].properties, Table())
        self.assertEqual(
            nonempty_plan.pages[0].instances[1].properties,
            Table((("Value", "R-220"),)),
        )


if __name__ == "__main__":
    unittest.main()
