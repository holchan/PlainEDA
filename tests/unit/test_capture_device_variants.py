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
from plaineda.native.capture.schematics import read_instance, write_instance
from plaineda.native.capture.semantics import schematic_state, symbol_state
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

    def test_single_unit_unknown_device_does_not_fall_back_to_its_only_mapping(self):
        symbol = replace(
            self.symbol,
            units=(self.symbol.units[0],),
            mappings=(self.mappings[0],),
        )
        wrong = Instance("U1", symbol.id, "main", Point(D(0), D(0)), device="B")
        valid = replace(wrong, device="A")
        with self.assertRaises(PlainEDAError) as source_error:
            Schematic(
                "schematic",
                "Schematic",
                (replace(self.page, instances=(wrong,)),),
                (symbol,),
            )
        self.assertEqual(source_error.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

        with self.assertRaises(PlainEDAError) as resolve_error:
            resolve_pins(self.page, wrong, symbol)
        self.assertEqual(resolve_error.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

        root = ET.Element("Page")
        with self.assertRaises(PlainEDAError) as writer_error:
            write_instance(root, wrong, (symbol,), 1)
        self.assertEqual(writer_error.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")
        self.assertEqual(list(root), [])

        wrong_root = ET.Element("Page")
        write_instance(wrong_root, valid, (symbol,), 1)
        wrong_node = wrong_root.find("PartInst")
        self.assertIsNotNone(wrong_node)
        definition = wrong_node.find("Defn")
        self.assertIsNotNone(definition)
        definition.set("deviceDesignator", "B")
        with self.assertRaises(PlainEDAError) as reader_error:
            read_instance(wrong_node, (symbol,))
        self.assertEqual(reader_error.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")

        unmapped = replace(symbol, mappings=())
        self.assertEqual(unit_for_device(unmapped, "native-default"), unmapped.units[0])
        unbound = Instance(
            "U1", unmapped.id, "main", Point(D(0), D(0)), device="native-default"
        )
        Schematic(
            "schematic", "Schematic", (replace(self.page, instances=(unbound,)),), (unmapped,)
        )

    def test_exact_single_device_mapping_is_consistent_through_xml_and_comparison(self):
        symbol = replace(
            self.symbol,
            units=(self.symbol.units[0],),
            mappings=(self.mappings[0],),
        )
        instance = Instance("U1", symbol.id, "main", Point(D(0), D(0)), device="A")
        page = replace(self.page, instances=(instance,))
        authored = Schematic("schematic", "Schematic", (page,), (symbol,))
        resolved = resolve_pins(page, instance, symbol)
        self.assertEqual(tuple(pin.number for pin in resolved), ("1", "2"))
        implicit = replace(instance, device="")
        implicit_page = replace(page, instances=(implicit,))
        implicit_source = replace(authored, pages=(implicit_page,))
        self.assertEqual(
            tuple(pin.number for pin in resolve_pins(implicit_page, implicit, symbol)),
            ("1", "2"),
        )
        self.assertEqual(schematic_state(authored), schematic_state(implicit_source))

        root = ET.Element("Page")
        write_instance(root, instance, (symbol,), 1)
        node = root.find("PartInst")
        self.assertIsNotNone(node)
        observed_instance, _ = read_instance(node, (symbol,))
        observed = replace(authored, pages=(replace(page, instances=(observed_instance,)),))
        self.assertEqual(schematic_state(authored), schematic_state(observed))

        changed_mapping = replace(symbol.mappings[0], numbers=((0, "9"), (1, "2")))
        changed_symbol = replace(symbol, mappings=(changed_mapping,))
        changed = replace(authored, symbols=(changed_symbol,))
        self.assertNotEqual(schematic_state(authored), schematic_state(changed))
        self.assertEqual(
            tuple(pin.number for pin in resolve_pins(page, instance, changed_symbol)),
            ("9", "2"),
        )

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
