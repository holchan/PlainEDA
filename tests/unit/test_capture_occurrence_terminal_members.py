"""Occurrence terminals are validated before the writer publishes any XML."""

from __future__ import annotations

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
from plaineda.native.capture.occurrences import read as read_occurrences
from plaineda.native.capture.occurrences import write as write_occurrences
from plaineda.native.capture.xml import element
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.hierarchy import resolve
from plaineda.schematic.model import (
    Instance,
    OccurrenceOverride,
    Page,
    Scene,
    Schematic,
    TerminalOccurrenceOverride,
)
from plaineda.schematic.model import data as schematic_data
from plaineda.schematic.model import from_data as schematic_from_data
from plaineda.symbol.model import Pin, Unit, View


class CaptureOccurrenceTerminalMemberTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pin = Pin("a", "A", 0, Point(D(0), D(0)), Point(D(10), D(0)))
        self.unit = Unit("local", (View("normal", (self.pin,)),))
        self.instance = Instance("D1", self.unit, "local", Point(D(0), D(0)), primitive=True)
        self.page = Page("p", "P", (self.instance,))

    def design(self, terminal: TerminalOccurrenceOverride) -> Schematic:
        return Schematic(
            "s",
            "S",
            (self.page,),
            scenes=(Scene("main", ("p",)),),
            occurrence_overrides=(OccurrenceOverride(("p", "D1"), pins=(terminal,)),),
        )

    def assert_refused_without_tree(self, terminal: TerminalOccurrenceOverride) -> None:
        value = self.design(terminal)
        parent = ET.Element("Design")
        with self.assertRaises(PlainEDAError) as caught:
            write_occurrences(parent, value, {("p", "D1"): 10})
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        self.assertEqual(list(parent), [])

    def test_missing_terminal_is_refused_before_any_occurrence_node(self) -> None:
        self.assert_refused_without_tree(TerminalOccurrenceOverride("missing", number="9"))

    def test_scalar_terminal_member_is_refused_before_any_occurrence_node(self) -> None:
        self.assert_refused_without_tree(
            TerminalOccurrenceOverride("a", member=0, number="9")
        )

    def test_bus_member_outside_the_valid_range_is_refused_before_any_node(self) -> None:
        bus_pin = Pin(
            "v", "D[1..0]", 0, Point(D(0), D(0)), Point(D(10), D(0)), bus=True
        )
        value = self.design(TerminalOccurrenceOverride("v", member=2, number="9"))
        value = replace(
            value,
            pages=(
                Page(
                    "p",
                    "P",
                    (Instance("D1", Unit("local", (View("normal", (bus_pin,)),)), "local",
                              Point(D(0), D(0)), primitive=True),),
                ),
            ),
        )
        parent = ET.Element("Design")
        with self.assertRaises(PlainEDAError) as caught:
            write_occurrences(parent, value, {("p", "D1"): 10})
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        self.assertEqual(list(parent), [])

    def test_valid_bus_member_writes_the_selected_member_and_semantic_fixed_point(self) -> None:
        bus_pin = Pin(
            "v", "D[1..0]", 0, Point(D(0), D(0)), Point(D(10), D(0)), bus=True
        )
        value = replace(
            self.design(
                TerminalOccurrenceOverride("v", member=1, number="2")
            ),
            pages=(
                Page(
                    "p",
                    "P",
                    (Instance("D1", Unit("local", (View("normal", (bus_pin,)),)), "local",
                              Point(D(0), D(0)), primitive=True),),
                ),
            ),
        )
        parent = ET.Element("Design")
        write_occurrences(parent, value, {("p", "D1"): 10})
        member = parent.find("./Occurrences/InstOccurrence/InstOccurrence/PortOccurrence/Defn")
        self.assertIsNotNone(member)
        assert member is not None
        self.assertEqual(member.get("refBusMemberName"), "D0")
        self.assertEqual(schematic_from_data(schematic_data(value)), value)
        resolved = resolve(value, compile_connectivity(value))
        self.assertEqual(
            sorted((pin.pin, pin.number) for net in resolved.nets for pin in net.pins),
            [("v/member-0", ""), ("v/member-1", "2")],
        )

    def test_multiple_bus_members_on_same_pin_preserve_distinct_member_names_and_roundtrip(
        self,
    ) -> None:
        bus_pin = Pin(
            "v", "D[1..0]", 0, Point(D(0), D(0)), Point(D(10), D(0)), bus=True
        )
        value = replace(
            self.design(TerminalOccurrenceOverride("v", member=0, number="1")),
            pages=(
                Page(
                    "p",
                    "P",
                    (
                        Instance(
                            "D1",
                            Unit("local", (View("normal", (bus_pin,)),)),
                            "local",
                            Point(D(0), D(0)),
                            primitive=True,
                        ),
                    ),
                ),
            ),
            occurrence_overrides=(
                OccurrenceOverride(
                    ("p", "D1"),
                    pins=(
                        TerminalOccurrenceOverride("v", member=0, number="1"),
                        TerminalOccurrenceOverride("v", member=1, number="2"),
                    ),
                ),
            ),
        )
        parent = ET.Element("Design")
        write_occurrences(parent, value, {("p", "D1"): 10})
        members = [
            defn.get("refBusMemberName")
            for defn in parent.findall(
                "./Occurrences/InstOccurrence/InstOccurrence/PortOccurrence/Defn"
            )
        ]
        self.assertEqual(members, ["D1", "D0"])
        occ_root = parent.find("Occurrences")
        self.assertIsNotNone(occ_root)
        restored = read_occurrences(occ_root, value, {("main", "10"): ("p", "D1")})
        self.assertEqual(restored, value.occurrence_overrides)

    def _port_occurrence_xml(
        self, key_type: str, ref_key: str, ref_port_name: str, ref_bus_member_name: str = ""
    ) -> ET.Element:
        root = ET.Element("Occurrences")
        ET.SubElement(root, "Defn")
        top = element(root, "InstOccurrence", refInstId=-1)
        inst = element(top, "InstOccurrence", refInstId=10)
        port = element(
            inst,
            "PortOccurrence",
            keyType=key_type,
            refKey=ref_key,
            refPortName=ref_port_name,
            refBusMemberName=ref_bus_member_name,
        )
        element(port, "OccUserProp", name="Number", val="9", useredit=0)
        return root

    def test_unknown_terminal_key_type_is_refused_as_uncharacterized(self) -> None:
        value = self.design(TerminalOccurrenceOverride("a", number="9"))
        occ_root = self._port_occurrence_xml("PinNumber", "1", "A")
        with self.assertRaises(PlainEDAError) as caught:
            read_occurrences(occ_root, value, {("main", "10"): ("p", "D1")})
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_OCCURRENCE_OVERRIDE_UNCHARACTERIZED"
        )

    def test_ambiguous_terminal_name_locator_is_refused_as_ambiguous(self) -> None:
        dup_unit = Unit(
            "local",
            (
                View(
                    "normal",
                    (
                        Pin("g1", "GND", 0, Point(D(0), D(0)), Point(D(10), D(0))),
                        Pin("g2", "GND", 1, Point(D(0), D(20)), Point(D(10), D(20))),
                    ),
                ),
            ),
        )
        value = replace(
            self.design(TerminalOccurrenceOverride("g1", number="9")),
            pages=(
                Page(
                    "p",
                    "P",
                    (Instance("D1", dup_unit, "local", Point(D(0), D(0)), primitive=True),),
                ),
            ),
        )
        for key_type in ("PinName", "PortName", ""):
            occ_root = self._port_occurrence_xml(key_type, "GND", "GND")
            with self.assertRaises(PlainEDAError) as caught:
                read_occurrences(occ_root, value, {("main", "10"): ("p", "D1")})
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")

    def test_empty_port_name_locator_does_not_match_unnamed_pin(self) -> None:
        unnamed_unit = Unit(
            "local",
            (View("normal", (Pin("u", "", 0, Point(D(0), D(0)), Point(D(10), D(0))),)),),
        )
        value = replace(
            self.design(TerminalOccurrenceOverride("u", number="9")),
            pages=(
                Page(
                    "p",
                    "P",
                    (Instance("D1", unnamed_unit, "local", Point(D(0), D(0)), primitive=True),),
                ),
            ),
        )
        occ_root = self._port_occurrence_xml("PortName", "", "", "")
        with self.assertRaises(PlainEDAError) as caught:
            read_occurrences(occ_root, value, {("main", "10"): ("p", "D1")})
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
