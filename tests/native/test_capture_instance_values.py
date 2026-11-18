"""Opt-in DSN characterization for explicit blank instance values."""

import os
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.port import connect
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.engine import build, extract, load, write_sources
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureInstanceValueTests(unittest.TestCase):
    def test_empty_value_override_survives_save_reopen_and_extraction(self):
        symbol = Symbol(
            "resistor",
            "Resistor",
            (Unit("main", (View("normal", value="R_DEFAULT"),)),),
        )
        value = Schematic(
            "blank-value",
            "Blank value",
            (
                Page(
                    "page",
                    "Page",
                    (
                        Instance(
                            "R1",
                            "resistor",
                            "main",
                            Point(D(100), D(100)),
                            properties=Table((("Value", ""),)),
                        ),
                    ),
                ),
            ),
            (symbol,),
        )
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
            )
        )
        directory = evidence / f"empty-value-{uuid4().hex[:8]}"
        print(f"Capture empty instance value evidence: {directory}", flush=True)
        source = write_sources(value, directory / "authored")
        expected = schematic_state(load(source).value)
        runtime = connect()
        native = directory / "generation-1.dsn"
        build(source, native, directory / "state-1", runtime)
        extracted = extract(
            native,
            directory / "extracted-1",
            directory / "extract-state-1",
            runtime,
        )

        actual = load(extracted).value
        self.assertEqual(expected, schematic_state(actual))
        self.assertEqual(actual.pages[0].instances[0].properties.get("Value"), "")


if __name__ == "__main__":
    unittest.main()
