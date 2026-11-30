"""Unit tests for the NativeCapture port adapter."""

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

from plaineda.application import capture_bindings
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.schematics import read_design
from plaineda.native.capture.semantics import schematic_state, symbol_state
from plaineda.native.capture.symbols import read_library, write_library
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.schematic.source import load as load_schematic
from plaineda.symbol import engine as symbol_engine
from plaineda.symbol.model import Symbol, Unit, View
from plaineda.symbol.source import load_collection
from tests.support import temporary_directory

EXAMPLES = Path(__file__).resolve().parents[2] / "docs/examples"


class NativeCapturePortTests(unittest.TestCase):
    def test_symbol_plan_preserves_named_physical_pin_mappings_and_views(self):
        value = load_collection(EXAMPLES / "symbol/dual-amplifier/symbol.toml").value
        with temporary_directory() as root:
            path = root / "library.xml"
            planned = NativeCapture(MagicMock()).plan_symbols(value, path)
            reopened = read_library(path)
            self.assertEqual(planned, reopened)

        self.assertEqual(
            tuple(symbol_state(item) for item in value.symbols),
            tuple(symbol_state(item) for item in reopened.symbols),
        )
        symbol = reopened.symbols[0]
        units = {unit.id: unit for unit in symbol.units}
        named_numbers = {
            mapping.designator: {
                pin.name: dict(mapping.numbers)[pin.position]
                for pin in units[mapping.unit].views[0].pins
            }
            for mapping in symbol.mappings
        }
        self.assertEqual(
            named_numbers,
            {
                "A": {"+": "3", "-": "2", "OUT": "1"},
                "B": {"+": "5", "-": "6", "OUT": "7"},
            },
        )
        changed_mapping = replace(symbol.mappings[0], numbers=((0, "99"), (1, "2"), (2, "1")))
        changed = replace(symbol, mappings=(changed_mapping, *symbol.mappings[1:]))
        self.assertNotEqual(symbol_state(reopened.symbols[0]), symbol_state(changed))
        self.assertEqual(tuple(view.name for view in units["A"].views), ("normal", "convert"))

    def test_schematic_plan_reopens_placed_instance_references(self):
        value = load_schematic(EXAMPLES / "schematic/two-channels/schematic.toml").value
        with temporary_directory() as root:
            path = root / "design.xml"
            NativeCapture(MagicMock()).plan_schematic(value, path)
            reopened = read_design(path)

        self.assertEqual(schematic_state(value), schematic_state(reopened))
        references = {instance.reference for page in reopened.pages for instance in page.instances}
        self.assertEqual(references, {"X1", "X2", "R1"})
        channel = next(page for page in reopened.pages if page.name == "Channel")
        self.assertEqual(tuple(instance.reference for instance in channel.instances), ("R1",))

    def test_changed_xml_pin_mapping_refuses_before_native_materialization(self):
        class ChangedMappingCapture:
            def plan_symbols(self, value, path):
                planned = NativeCapture(MagicMock()).plan_symbols(value, path)
                symbol = planned.symbols[0]
                mapping = replace(symbol.mappings[0], numbers=((0, "99"), (1, "2"), (2, "1")))
                changed = replace(symbol, mappings=(mapping, *symbol.mappings[1:]))
                write_library(replace(planned, symbols=(changed, *planned.symbols[1:])), path)
                return read_library(path)

            def materialize_symbols(self, *args, **kwargs):
                raise AssertionError("A changed XML plan must refuse before materialization.")

        with temporary_directory() as root:
            destination = root / "previous.olb"
            destination.write_bytes(b"previous library")
            with self.assertRaises(PlainEDAError) as caught:
                symbol_engine.build(
                    EXAMPLES / "symbol/dual-amplifier/symbol.toml",
                    destination,
                    root / "state",
                    ChangedMappingCapture(),
                    capture_bindings().symbol_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "BUILD_PLAN_MISMATCH")
            self.assertEqual(destination.read_bytes(), b"previous library")

    def test_plan_schematic_refuses_empty_placed_value(self):
        runtime = MagicMock()
        port = NativeCapture(runtime)
        resistor = Symbol("resistor", "Resistor", (Unit("A", (View("normal"),)),))
        sch = Schematic(
            "s1",
            "S1",
            pages=(
                Page(
                    "p1",
                    "Top",
                    instances=(
                        Instance(
                            "U1",
                            "resistor",
                            "A",
                            Point(0, 0),
                            properties=Table((("Value", ""),)),
                        ),
                    ),
                ),
            ),
            symbols=(resistor,),
        )
        with temporary_directory() as root:
            with self.assertRaises(PlainEDAError) as ctx:
                port.plan_schematic(sch, root / "plan.xml")
            self.assertEqual(
                ctx.exception.diagnostic.code, "CAPTURE_EMPTY_INSTANCE_VALUE_UNSUPPORTED"
            )
