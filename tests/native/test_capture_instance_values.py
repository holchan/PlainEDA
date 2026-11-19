"""Known Capture limitation: explicit blank placed Values refuse before native I/O."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.runtime import Runtime
from plaineda.schematic.engine import build, write_sources
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.support import temporary_directory


class NativeCaptureInstanceValueTests(unittest.TestCase):
    def test_empty_value_override_is_rejected_before_native_materialization(self):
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
        with temporary_directory() as directory:
            source = write_sources(value, directory / "authored")
            source_digest = content_digest(source.parent)
            destination = directory / "generation-1.dsn"
            state = directory / "state-1"
            # The route must stop before consulting a Cadence runtime.
            capture = NativeCapture(Runtime(directory / "no-cadence-runtime"))
            with self.assertRaises(PlainEDAError) as caught:
                build(source, destination, state, capture)

            self.assertEqual(
                caught.exception.diagnostic.code,
                "CAPTURE_EMPTY_INSTANCE_VALUE_UNSUPPORTED",
            )
            self.assertEqual(caught.exception.diagnostic.location, "Page/R2")
            self.assertFalse(destination.exists())
            self.assertEqual(content_digest(source.parent), source_digest)
            self.assertFalse(tuple(state.rglob("DESIGN.DSN")))


if __name__ == "__main__":
    unittest.main()
