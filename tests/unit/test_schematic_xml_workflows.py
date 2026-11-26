"""Occurrence XML locators follow effective placed terminal names."""

from __future__ import annotations

import shutil
import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.occurrences import read, write
from plaineda.native.capture.schematics import read_design, write_design
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.connectivity import compile
from plaineda.schematic.engine import load, write_source
from plaineda.schematic.model import (
    Instance,
    OccurrenceOverride,
    Page,
    PinOverride,
    Schematic,
    TerminalOccurrenceOverride,
)
from plaineda.symbol.model import Pin, Symbol, Unit, View
from tests.support import temporary_directory


class SchematicXmlWorkflowTests(unittest.TestCase):
    def design(self, name="RENAMED[3..0]", member=3):
        at = Point(D(0), D(0))
        pin = Pin("bus", "D[1..0]", 0, at, at, bus=True)
        symbol = Symbol("gate", "Gate", (Unit("main", (View("normal", (pin,)),)),))
        instance = Instance("U1", "gate", "main", at, pins=(PinOverride("bus", name=name),))
        terminal = TerminalOccurrenceOverride("bus", Table((("Bias", " 0A "),)), member, number="")
        return Schematic(
            "s",
            "S",
            (Page("p", "Page", (instance,)),),
            (symbol,),
            occurrence_overrides=(OccurrenceOverride(("p", "U1"), pins=(terminal,)),),
        )

    def xml(self, value):
        root = ET.Element("Design")
        write(root, value, {("p", "U1"): 10})
        return root.find("Occurrences")

    def test_expanded_instance_bus_members_roundtrip(self):
        value = self.design()
        compile(value)
        root = self.xml(value)
        locator = root.find("./InstOccurrence/InstOccurrence/PortOccurrence/Defn")
        self.assertEqual(locator.get("refPortName"), "RENAMED[3..0]")
        self.assertEqual(locator.get("refBusMemberName"), "RENAMED0")
        self.assertEqual(
            read(root, value, {("main", "10"): ("p", "U1")}), value.occurrence_overrides
        )

    def test_named_locator_aliases_use_instance_names(self):
        value = self.design("RENAMED[1..0]", 1)
        for key_type, key in (
            ("PinPosition", "0"),
            ("PortName", "RENAMED0"),
            ("PinName", "RENAMED[1..0]"),
            ("", "RENAMED[1..0]"),
        ):
            with self.subTest(key_type=key_type):
                root = self.xml(value)
                locator = root.find("./InstOccurrence/InstOccurrence/PortOccurrence/Defn")
                locator.set("keyType", key_type)
                locator.set("refKey", key)
                locator.set("refPortName", "RENAMED[1..0]")
                locator.set("refBusMemberName", "RENAMED0")
                self.assertEqual(
                    read(root, value, {("main", "10"): ("p", "U1")}), value.occurrence_overrides
                )

    def test_shrunk_instance_bus_refuses_out_of_range_before_xml(self):
        value = self.design("RENAMED[0..0]", 1)
        root = ET.Element("Design")
        with self.assertRaises(PlainEDAError) as caught:
            write(root, value, {("p", "U1"): 10})
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        self.assertEqual(list(root), [])

    def test_definition_member_name_does_not_alias_a_renamed_instance_member(self):
        value = self.design("RENAMED[1..0]", 1)
        root = self.xml(value)
        locator = root.find("./InstOccurrence/InstOccurrence/PortOccurrence/Defn")
        locator.set("refBusMemberName", "D0")
        with self.assertRaises(PlainEDAError) as caught:
            read(root, value, {("main", "10"): ("p", "U1")})
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")

    def test_scalar_occurrence_can_restore_definition_name_without_losing_no_connect(self):
        value = self.design()
        symbol = value.symbols[0]
        pin = replace(symbol.units[0].views[0].pins[0], name="BASE", bus=False)
        symbol = replace(symbol, units=(Unit("main", (View("normal", (pin,)),)),))
        instance = replace(
            value.pages[0].instances[0], pins=(PinOverride("bus", name="PLACED", no_connect=True),)
        )
        override = OccurrenceOverride(
            ("p", "U1"), pins=(TerminalOccurrenceOverride("bus", name="BASE"),)
        )
        value = replace(
            value,
            symbols=(symbol,),
            pages=(replace(value.pages[0], instances=(instance,)),),
            occurrence_overrides=(override,),
        )
        root = self.xml(value)
        restored = read(root, value, {("main", "10"): ("p", "U1")})
        self.assertEqual(restored, (override,))
        observed = replace(value, occurrence_overrides=restored)
        self.assertEqual(compile(observed), compile(value))
        self.assertEqual(len(compile(observed).no_connect), 1)

    def test_renamed_pin_name_collision_still_refuses_ambiguous_locator(self):
        value = self.design("RENAMED[1..0]", 1)
        symbol = value.symbols[0]
        first = symbol.units[0].views[0].pins[0]
        second = replace(first, id="other", position=1, name="OTHER[1..0]")
        symbol = replace(symbol, units=(Unit("main", (View("normal", (first, second)),)),))
        instance = replace(
            value.pages[0].instances[0],
            pins=(
                PinOverride("bus", name="RENAMED[1..0]"),
                PinOverride("other", name="RENAMED[1..0]"),
            ),
        )
        value = replace(
            value, symbols=(symbol,), pages=(replace(value.pages[0], instances=(instance,)),)
        )
        root = self.xml(value)
        locator = root.find("./InstOccurrence/InstOccurrence/PortOccurrence/Defn")
        locator.set("keyType", "PortName")
        with self.assertRaises(PlainEDAError) as caught:
            read(root, value, {("main", "10"): ("p", "U1")})
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")

    def test_source_relocation_and_complete_strict_xml_fixed_points(self):
        value = self.design()
        with temporary_directory() as directory:
            original = directory / "original"
            source = write_source(value, original / "schematic.toml")
            self.assertEqual(load(source).value, value)
            relocated = directory / "relocated"
            shutil.copytree(original, relocated)
            shutil.rmtree(original)
            rebuilt = load(relocated / "schematic.toml").value
            self.assertEqual(rebuilt, value)
            native = directory / "design.xml"
            write_design(rebuilt, native)
            observed = read_design(native)
            self.assertEqual(schematic_state(observed), schematic_state(value))
            canonical = write_source(observed, directory / "canonical" / "schematic.toml")
            reloaded = load(canonical).value
            self.assertEqual(reloaded, observed)
            second = write_source(reloaded, directory / "second" / "schematic.toml")
            self.assertEqual(
                {
                    path.relative_to(canonical.parent): path.read_bytes()
                    for path in canonical.parent.rglob("*.toml")
                },
                {
                    path.relative_to(second.parent): path.read_bytes()
                    for path in second.parent.rglob("*.toml")
                },
            )
            write_design(reloaded, native)
            self.assertEqual(schematic_state(read_design(native)), schematic_state(observed))


if __name__ == "__main__":
    unittest.main()
