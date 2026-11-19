"""Native source/reopen oracle for instance-owned Capture PortInst visibility."""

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
from plaineda.schematic.model import Instance, Page, PinOverride, Schematic
from plaineda.symbol.model import ElectricalType, Pin, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureInstancePinVisibilityTests(unittest.TestCase):
    def test_instance_portinst_visibility_survives_reopen_and_source_only_generation_two(self):
        pin = Pin(
            "input",
            "IN",
            0,
            Point(D(20), D(0)),
            Point(D(0), D(0)),
            electrical=ElectricalType.INPUT,
        )
        symbol = Symbol(
            "pin-visibility", "Pin Visibility", (Unit("main", (View("normal", (pin,)),)),)
        )
        value = Schematic(
            "instance-pin-visibility",
            "Instance Pin Visibility",
            (
                Page(
                    "page",
                    "Page",
                    (
                        Instance(
                            "U1",
                            symbol.id,
                            "main",
                            Point(D(100), D(100)),
                            pins=(PinOverride(pin.id, visible=False),),
                        ),
                        Instance("U2", symbol.id, "main", Point(D(200), D(100))),
                    ),
                ),
            ),
            (symbol,),
        )
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT",
                str(Path.home() / "Documents/PlainEDA-Engineering/scratch/task179-native"),
            )
        )
        directory = base / f"instance-pin-visibility-{uuid4().hex[:10]}"
        print(f"Capture instance pin-visibility evidence: {directory}", flush=True)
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
            instances = {instance.reference: instance for instance in observed.pages[0].instances}
            self.assertEqual(instances["U1"].pins, (PinOverride(pin.id, visible=False),))
            self.assertEqual(instances["U2"].pins, ())
            native.rename(directory / f"unavailable-{generation}.dsn")
            self.assertNotEqual(previous_source.parent, source.parent)
            if generation == 1:
                previous_source.parent.rename(directory / "unavailable-source-1")


if __name__ == "__main__":
    unittest.main()
