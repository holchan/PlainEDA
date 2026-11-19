"""Native source/reopen oracle for Capture pin-number visibility ownership."""

from __future__ import annotations

import os
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Point
from plaineda.native.capture.port import connect
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.engine import build, extract, load, write_sources
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import ElectricalType, PhysicalMapping, Pin, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCapturePinNumberVisibilityTests(unittest.TestCase):
    def test_pin_number_visibility_survives_reopen_and_source_only_generation_two(self) -> None:
        pins = (
            Pin(
                "hidden-number",
                "DATA",
                0,
                Point(D(20), D(0)),
                Point(D(0), D(0)),
                electrical=ElectricalType.INPUT,
                number_visible=False,
            ),
            Pin(
                "shown-number",
                "CLK",
                1,
                Point(D(20), D(20)),
                Point(D(0), D(20)),
                electrical=ElectricalType.INPUT,
                number_visible=True,
            ),
        )
        symbol = Symbol(
            "pin-number-visibility",
            "Pin Number Visibility",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            pins,
                            numbers_visible=True,
                            names_visible=True,
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
        )
        value = Schematic(
            "pin-number-visibility",
            "Pin Number Visibility",
            (Page("page", "Page", (Instance("U1", symbol.id, "main", Point(D(100), D(100))),)),),
            (symbol,),
        )
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT",
                str(Path.home() / "Documents/PlainEDA-Engineering/scratch/task179-native"),
            )
        )
        directory = base / uuid4().hex[:10]
        print(f"Capture Pin number-visibility evidence: {directory}", flush=True)
        runtime = connect()
        source = write_sources(value, directory / "authored")
        expected = schematic_state(value)

        for generation in (1, 2):
            native = directory / f"generation-{generation}.dsn"
            build(source, native, directory / f"state-{generation}", runtime)
            previous_source = source
            source = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            observed = load(source).value
            self.assertEqual(schematic_state(observed, expected=value), expected)
            observed_view = observed.definitions[0].units[0].views[0]
            self.assertEqual(
                tuple(pin.number_visible for pin in observed_view.pins), (False, True)
            )
            self.assertTrue(observed_view.numbers_visible)
            native.rename(directory / f"unavailable-{generation}.dsn")
            self.assertNotEqual(previous_source.parent, source.parent)


if __name__ == "__main__":
    unittest.main()
