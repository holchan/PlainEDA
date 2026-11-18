"""One logical Unit can select a distinct authored physical pin mapping per device."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture.mapping import cells, device_for, unit_for_device
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import write_symbol
from plaineda.schematic.connectivity import resolve_pins
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View, data, from_data


class CaptureDeviceVariantTests(unittest.TestCase):
    def setUp(self):
        view = View(
            "normal",
            (
                Pin("input", "IN", 0, Point(D(10), D(0)), Point(D(0), D(0))),
                Pin("output", "OUT", 1, Point(D(20), D(0)), Point(D(10), D(0))),
            ),
        )
        self.mappings = (
            PhysicalMapping("main", ((0, "1"), (1, "2")), "A"),
            PhysicalMapping("main", ((0, "3"), (1, "4")), "B"),
            PhysicalMapping("aux", ((0, "5"), (1, "6")), "C"),
        )
        self.symbol = Symbol(
            "device-variants",
            "Device variants",
            (Unit("main", (view,)), Unit("aux", (view,))),
            mappings=self.mappings,
        )
        self.page = Page("page", "Page")

    def schematic(self, instance):
        return Schematic(
            "schematic",
            "Schematic",
            (replace(self.page, instances=(instance,)),),
            (self.symbol,),
        )

    def test_source_roundtrip_and_pin_resolution_select_each_device_mapping(self):
        restored = from_data(data(self.symbol))
        self.assertEqual(restored, self.symbol)
        self.assertEqual(len(cells(restored)), 1)
        self.assertEqual(unit_for_device(restored, "B").id, "main")
        self.assertEqual(device_for(restored, "main", "B"), "B")

        for designator, expected in (("A", ("1", "2")), ("B", ("3", "4"))):
            instance = Instance(
                "U1", restored.id, "main", Point(D(0), D(0)), device=designator
            )
            self.schematic(instance)
            resolved = resolve_pins(self.page, instance, restored)
            self.assertEqual(tuple(pin.number for pin in resolved), expected)

    def test_ambiguous_or_unknown_device_binding_fails_source_validation(self):
        implicit = Instance("U1", self.symbol.id, "main", Point(D(0), D(0)))
        with self.assertRaises(PlainEDAError) as ambiguous:
            self.schematic(implicit)
        self.assertEqual(ambiguous.exception.diagnostic.code, "PHYSICAL_MAPPING_AMBIGUOUS")

        wrong = Instance("U1", self.symbol.id, "main", Point(D(0), D(0)), device="missing")
        with self.assertRaises(PlainEDAError) as unknown:
            self.schematic(wrong)
        self.assertEqual(unknown.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

        with self.assertRaises(PlainEDAError) as direct:
            resolve_pins(self.page, wrong, self.symbol)
        self.assertEqual(direct.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

    def test_device_variant_designators_are_required_and_native_build_stays_gated(self):
        with self.assertRaises(PlainEDAError) as missing_designator:
            replace(
                self.symbol,
                mappings=(
                    self.mappings[0],
                    replace(self.mappings[1], designator=""),
                    self.mappings[2],
                ),
            )
        self.assertEqual(missing_designator.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

        root = ET.Element("Lib")
        with self.assertRaises(PlainEDAError) as uncharacterized:
            write_symbol(root, self.symbol)
        self.assertEqual(
            uncharacterized.exception.diagnostic.code,
            "CAPTURE_DEVICE_VARIANTS_UNCHARACTERIZED",
        )
        self.assertEqual(list(root), [])

    def test_semantic_state_detects_mapping_value_and_unit_binding_changes(self):
        changed_value = replace(
            self.symbol,
            mappings=(
                self.mappings[0],
                replace(self.mappings[1], numbers=((0, "3"), (1, "9"))),
                self.mappings[2],
            ),
        )
        self.assertNotEqual(symbol_state(self.symbol), symbol_state(changed_value))

        changed_binding = replace(
            self.symbol,
            mappings=(
                self.mappings[0],
                replace(self.mappings[1], unit="aux"),
                self.mappings[2],
            ),
        )
        self.assertNotEqual(symbol_state(self.symbol), symbol_state(changed_binding))
