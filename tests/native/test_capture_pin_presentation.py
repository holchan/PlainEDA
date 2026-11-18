"""Prepared native check for placed Pin presentation fidelity."""

from __future__ import annotations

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
from plaineda.schematic.model import Instance, Page, PinOverride, Schematic
from plaineda.symbol.model import (
    Display,
    ElectricalType,
    Font,
    PhysicalMapping,
    Pin,
    Symbol,
    Unit,
    View,
)


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCapturePinPresentationTests(unittest.TestCase):
    def test_placed_pin_presentation_survives_reopen_and_source_only_generation_two(self) -> None:
        pin = Pin(
            "input",
            "IN",
            0,
            Point(D(20), D(0)),
            Point(D(0), D(0)),
            electrical=ElectricalType.INPUT,
            long=False,
            clock=True,
            dot=True,
            left_pointing=True,
            net_style=True,
        )
        symbol = Symbol(
            "presented-pin",
            "Presented pin",
            (Unit("main", (View("normal", (pin,)),)),),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        instance_pin = PinOverride(
            "input",
            number="1",
            # PSpice values can contain significant surrounding whitespace and
            # literal quotes; XMATIC may alter these while importing DSN XML.
            properties=Table(
                (("USER_PIN_NOTE", '  "literal pin annotation"  '),)
            ),
            displays=(
                Display("Name", Point(D(5), D(6)), font=Font(italic=True)),
                Display("Number", Point(D(3), D(4))),
            ),
        )
        value = Schematic(
            "pin-presentation",
            "Pin presentation",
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
                            properties=Table(
                                (
                                    ("PSpiceModelingAppType", "PwlComparator"),
                                    ("PSpiceTemplate", 'X^@REFDES "%1" @MODEL'),
                                )
                            ),
                            pins=(instance_pin,),
                        ),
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
        directory = base / uuid4().hex[:10]
        print(f"Capture placed Pin presentation evidence: {directory}", flush=True)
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
            observed_instance = observed.pages[0].instances[0]
            observed_instance_properties = dict(observed_instance.properties.entries)
            expected_instance_properties = dict(value.pages[0].instances[0].properties.entries)
            self.assertEqual(
                {
                    name: observed_instance_properties[name]
                    for name in expected_instance_properties
                },
                expected_instance_properties,
            )
            self.assertEqual(
                {
                    name: content
                    for name, content in observed_instance_properties.items()
                    if name not in expected_instance_properties
                },
                {"PCB Footprint": ""},
            )
            observed_override = observed_instance.pins[0]
            self.assertEqual(observed_override.number, instance_pin.number)
            self.assertEqual(observed_override.properties, instance_pin.properties)
            self.assertEqual(
                {display.property: display for display in observed_override.displays},
                {display.property: display for display in instance_pin.displays},
            )
            observed_pin = observed.definitions[0].units[0].views[0].pins[0]
            self.assertEqual(
                (
                    observed_pin.long,
                    observed_pin.clock,
                    observed_pin.dot,
                    observed_pin.left_pointing,
                    observed_pin.right_pointing,
                    observed_pin.net_style,
                ),
                (False, True, True, True, False, True),
            )
            native.rename(directory / f"unavailable-{generation}.dsn")
            self.assertNotEqual(previous_source.parent, source.parent)


if __name__ == "__main__":
    unittest.main()
