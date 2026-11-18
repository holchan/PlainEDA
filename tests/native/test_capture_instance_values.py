"""Opt-in DSN characterization for explicit blank instance values."""

import os
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.native.capture.port import connect
from plaineda.native.capture.schematics import read_design
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.engine import build, load, write_sources
from plaineda.schematic.model import Instance, Page, Schematic, symbol_for
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureInstanceValueTests(unittest.TestCase):
    def test_empty_value_override_fails_closed_when_capture_uses_default(self):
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
                        ),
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
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
            )
        )
        directory = evidence / f"empty-value-{uuid4().hex[:8]}"
        print(f"Capture empty instance value evidence: {directory}", flush=True)
        source = write_sources(value, directory / "authored")
        expected = schematic_state(load(source).value)
        source_guard = content_digest(source.parent)
        runtime = connect()
        native = directory / "generation-1.dsn"
        self.assertFalse(native.exists())
        with self.assertRaises(PlainEDAError) as caught:
            build(source, native, directory / "state-1", runtime)

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SEMANTIC_MISMATCH")
        self.assertIn("Reopened DSN differs", caught.exception.diagnostic.message)
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertTrue(source.is_file())
        self.assertFalse(native.exists())

        observations = tuple(
            (directory / "state-1" / "transactions").glob(
                "*/materialize/observer/observed.xml"
            )
        )
        self.assertEqual(len(observations), 1)
        actual = read_design(observations[0])
        by_reference = {instance.reference: instance for instance in actual.pages[0].instances}

        def effective_value(instance: Instance) -> str:
            definition = symbol_for(instance, actual.definitions)
            unit = next(unit for unit in definition.units if unit.id == instance.unit)
            view = next(view for view in unit.views if view.name == instance.view)
            return instance.properties.get("Value", view.value or definition.name)

        self.assertEqual(effective_value(by_reference["R1"]), "Resistor")
        self.assertEqual(effective_value(by_reference["R2"]), "Resistor")
        self.assertNotEqual(expected, schematic_state(actual))


if __name__ == "__main__":
    unittest.main()
