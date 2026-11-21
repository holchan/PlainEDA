"""Local definition ownership and hierarchy-scoped native occurrence locators."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import plaineda.schematic.model as schematic_model
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps
from plaineda.core.geometry import Point
from plaineda.native.capture.occurrences import paths, read
from plaineda.native.capture.schematics import read_local_instance, write_local_instance
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.xml import element
from plaineda.schematic.engine import load_page
from plaineda.schematic.model import (
    Instance,
    OccurrenceOverride,
    Page,
    Scene,
    Schematic,
    instance_data,
    instance_from_data,
)
from plaineda.symbol.model import Pin, Unit, View
from tests.support import temporary_directory


class LocalDefinitionTests(unittest.TestCase):
    def setUp(self):
        at = Point(D(0), D(0))
        self.unit = Unit(
            "local",
            (
                View(
                    "normal",
                    (Pin("IN", "IN", 0, at, at, left_pointing=True, right_pointing=True),),
                    bounds=(at, Point(D(100), D(100))),
                ),
            ),
        )
        self.instance = Instance(
            "X1",
            self.unit,
            "local",
            Point(D(100), D(100)),
            primitive=False,
            contents="child",
            name="Block",
        )

    def test_inline_unit_uses_the_shared_instance_codec(self):
        self.assertEqual(instance_from_data(instance_data(self.instance)), self.instance)
        with temporary_directory() as directory:
            from plaineda.schematic.model import page_data

            source = directory / "page.toml"
            source.write_text(
                dumps(page_data(Page("p", "Page", (self.instance,)))), encoding="utf-8"
            )
            page = load_page(source).value
            self.assertEqual(page.instances[0].definition, self.unit)
            self.assertEqual(page.symbols, ())

    def test_local_unit_selector_is_not_an_implicit_native_part_value(self):
        selected = replace(self.unit, id="amplifier-block")
        instance = replace(
            self.instance, definition=selected, unit=selected.id, contents="", primitive=True
        )
        root = ET.Element("Page")
        write_local_instance(root, instance, 1000)
        observed = read_local_instance(root.find("DrawnInst"))[0]
        authored = Schematic("s", "S", (Page("p", "Page", (instance,)),))
        rebuilt = replace(authored, pages=(replace(authored.pages[0], instances=(observed,)),))
        self.assertEqual(schematic_state(authored), schematic_state(rebuilt))
        changed = replace(observed, properties=Table((("Value", selected.id),)))
        self.assertNotEqual(
            schematic_state(authored),
            schematic_state(
                replace(rebuilt, pages=(replace(rebuilt.pages[0], instances=(changed,)),))
            ),
        )

    def test_false_bundle_default_roundtrips_and_true_bundle_refuses(self):
        root = ET.Element("Page")
        write_local_instance(root, self.instance, 1000)
        local = root.find("DrawnInst")
        self.assertEqual(read_local_instance(local)[0], self.instance)
        local.find("Defn").set("IsBundleBlock", "1")
        with self.assertRaises(PlainEDAError) as error:
            read_local_instance(local)
        self.assertEqual(error.exception.diagnostic.code, "CAPTURE_BUNDLE_BLOCK_UNSUPPORTED")

    def test_duplicate_package_reference_allows_distinct_explicit_devices(self):
        first = replace(self.instance, device="A")
        second = replace(self.instance, device="B")
        self.assertEqual(len(Page("p", "Page", (first, second)).instances), 2)
        with self.assertRaises(PlainEDAError):
            Page("p", "Page", (first, first))

    def test_local_pin_direction_flags_fail_closed_before_write_and_after_read(self):
        for left, right in ((False, False), (False, True), (True, False)):
            pin = replace(self.unit.views[0].pins[0], left_pointing=left, right_pointing=right)
            unit = replace(self.unit, views=(replace(self.unit.views[0], pins=(pin,)),))
            instance = replace(self.instance, definition=unit)
            root = ET.Element("Page")

            with self.subTest(left=left, right=right), self.assertRaises(PlainEDAError) as error:
                write_local_instance(root, instance, 1000)

            self.assertEqual(
                error.exception.diagnostic.code, "CAPTURE_LOCAL_PIN_DIRECTION_UNSUPPORTED"
            )
            self.assertEqual(len(root), 0)

        valid_root = ET.Element("Page")
        write_local_instance(valid_root, self.instance, 1000)
        drawn = valid_root.find("DrawnInst")
        assert drawn is not None
        pin_node = drawn.find("PortInstScalar")
        assert pin_node is not None
        left_flag = pin_node.find("IsLeftPointing")
        assert left_flag is not None
        left_definition = left_flag.find("Defn")
        assert left_definition is not None
        left_definition.set("val", "0")

        with self.assertRaises(PlainEDAError) as read_error:
            read_local_instance(drawn)

        self.assertEqual(
            read_error.exception.diagnostic.code, "CAPTURE_LOCAL_PIN_DIRECTION_UNSUPPORTED"
        )


class ScopedOccurrenceTests(unittest.TestCase):
    def setUp(self):
        at = Point(D(0), D(0))
        unit = Unit("local")
        self.parent = Instance("X1", unit, "local", at, primitive=False, contents="child")
        self.leaf = Instance("R1", unit, "local", at)
        self.value = Schematic(
            "s",
            "S",
            (
                Page("p", "Parent", (self.parent,)),
                Page("c", "Child", (self.leaf,)),
            ),
            scenes=(Scene("main", ("p",)), Scene("child", ("c",))),
        )

    def test_occurrence_override_paths_compare_components_without_delimiter_collision(self):
        first = OccurrenceOverride(("page/a", "c"), Table())
        second = OccurrenceOverride(("page", "a/c"), Table())
        self.assertEqual("/".join(first.path), "/".join(second.path))

        value = replace(self.value, occurrence_overrides=(first, second))

        self.assertEqual(schematic_model.from_data(schematic_model.data(value)), value)

    def test_duplicate_occurrence_override_component_paths_are_rejected(self):
        override = OccurrenceOverride(("page/a", "c"), Table())

        with self.assertRaises(PlainEDAError) as error:
            replace(self.value, occurrence_overrides=(override, override))

        self.assertEqual(error.exception.diagnostic.code, "DUPLICATE_ID")

    def test_repeated_native_id_selects_the_current_hierarchy_scene(self):
        root = ET.Element("Occurrences")
        ET.SubElement(root, "Defn")
        top = element(root, "InstOccurrence", refInstId=-1)
        parent = element(top, "InstOccurrence", refInstId=1)
        child = element(parent, "InstOccurrence", refInstId=1)
        element(child, "OccUserProp", name="Tolerance", val="5%")
        result = read(root, self.value, {("main", "1"): ("p", "X1"), ("child", "1"): ("c", "R1")})
        self.assertEqual(result[0].path, ("p", "X1", "c", "R1"))
        self.assertEqual(result[0].properties, Table((("Tolerance", "5%"),)))

    def test_cycle_and_missing_child_refuse_without_native_work(self):
        for contents, expected in (("missing", "REFERENCE_NOT_FOUND"), ("main", "HIERARCHY_CYCLE")):
            page = replace(
                self.value.pages[0], instances=(replace(self.parent, contents=contents),)
            )
            value = replace(self.value, pages=(page, self.value.pages[1]))
            with self.assertRaises(PlainEDAError) as error:
                paths(value)
            self.assertEqual(error.exception.diagnostic.code, expected)

    def test_native_port_name_bus_member_locator_keeps_only_sparse_terminal_properties(self):
        at = Point(D(0), D(0))
        bus = Pin("bus", "N[3:0]", 0, at, at, bus=True)
        unit = Unit("local", (View("normal", (bus,)),))
        page = replace(self.value.pages[0], instances=(replace(self.parent, definition=unit),))
        value = replace(self.value, pages=(page, self.value.pages[1]))
        root = ET.Element("Occurrences")
        ET.SubElement(root, "Defn")
        top = element(root, "InstOccurrence", refInstId=-1)
        parent = element(top, "InstOccurrence", refInstId=1)
        terminal = element(
            parent,
            "PortOccurrence",
            keyType="PortName",
            refKey="1",
            refPortName="N0",
            refBusMemberName="N0",
        )
        element(terminal, "OccUserProp", name="Name", val="N0")
        element(terminal, "OccUserProp", name="ID", val="123")
        locations = {("main", "1"): ("p", "X1")}
        self.assertEqual(read(root, value, locations), ())
        element(terminal, "OccUserProp", name="BiasValue Current", val="0A")
        result = read(root, value, locations)
        self.assertEqual(result[0].pins[0].pin, "bus")
        self.assertEqual(result[0].pins[0].member, 3)
        self.assertEqual(result[0].pins[0].properties, Table((("BiasValue Current", "0A"),)))
        terminal.find("Defn").set("refBusMemberName", "OTHER0")
        with self.assertRaises(PlainEDAError):
            read(root, value, locations)


if __name__ == "__main__":
    unittest.main()
