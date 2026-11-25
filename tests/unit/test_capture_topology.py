"""Native fact comparisons reject topology differences and never classify names by spelling."""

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
from plaineda.native.capture.schematics import read_design, write_design
from plaineda.native.capture.topology import (
    NativePin,
    NativeReference,
    NativeWire,
    Observation,
    decode,
    verify,
)
from plaineda.schematic.connectivity import compile, resolve_pins, transform
from plaineda.schematic.model import Alias, Instance, Page, Scene, Schematic, Wire
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.support import temporary_directory


class NativeTopologyTests(unittest.TestCase):
    def test_pin_fact_requires_independent_device_membership_flag(self):
        fields = ["main", "Page", "U1", "0", "P", "1", "130", "140", "", "0", "1", "", "1"]

        def packet(values):
            return "PLAINEDA_FACT\tPIN\t" + "\t".join(v.encode().hex() for v in values)

        self.assertTrue(decode(packet(fields)).pins[0].excluded)
        for bad in (fields[:-1], [*fields[:-1], "2"]):
            with self.subTest(bad=bad), self.assertRaises(PlainEDAError):
                decode(packet(bad))

    def setUp(self):
        self.at = Point(D(130), D(140))
        pin = Pin("p", "P", 0, Point(D(20), D(30)), Point(D(30), D(40)))
        view = View("normal", (pin,), bounds=(Point(D(0), D(0)), Point(D(40), D(40))))
        symbol = Symbol(
            "s",
            "Symbol",
            (Unit("main", (view,)),),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        wire = Wire((self.at, Point(D(190), D(140))))
        instance = Instance("U1", "s", "main", Point(D(100), D(100)), primitive=None)
        self.schematic = Schematic("s", "S", (Page("p", "Page", (instance,), (wire,)),), (symbol,))
        self.pin = NativePin("main", "Page", "U1", 0, "P", "1", self.at, 1, False, True)
        self.wire = NativeWire(
            "main", "Page", self.at, Point(D(190), D(140)), 1, "N1", "", "N1", False
        )
        from plaineda.native.capture.topology import NativeReference

        self.reference = NativeReference("main", "Page", "U1", "", False)
        self.observation = Observation((self.pin,), (self.wire,), (), (self.reference,))

    def test_native_partition_and_coordinates_pass(self):
        verify(self.schematic, self.observation)

    def test_no_connect_marker_and_passing_conductor_are_preserved_independently(self):
        original = self.schematic.definitions[0]
        unit = original.units[0]
        view = unit.views[0]
        definition = replace(
            original,
            units=(
                replace(
                    unit, views=(replace(view, pins=(replace(view.pins[0], no_connect=True),)),)
                ),
            ),
        )
        value = replace(self.schematic, symbols=(definition,))
        connectivity = compile(value)
        self.assertEqual(len(connectivity.no_connect), 1)
        self.assertEqual(len(connectivity.nets), 1)
        self.assertEqual(connectivity.nets[0].pins, ())
        self.assertEqual(len(connectivity.nets[0].wires), 1)
        verify(value, replace(self.observation, pins=(replace(self.pin, no_connect=True),)))

    def test_excluded_terminals_keep_full_independent_context_without_electrical_membership(self):
        original = self.schematic.definitions[0]
        definition = replace(original, mappings=(replace(original.mappings[0], excluded=(0,)),))
        value = replace(self.schematic, symbols=(definition,))
        instance = value.pages[0].instances[0]
        self.assertEqual(resolve_pins(value.pages[0], instance, definition), ())
        raw = resolve_pins(value.pages[0], instance, definition, include_excluded=True)
        self.assertEqual(len(raw), 1)
        self.assertTrue(raw[0].excluded)
        self.assertFalse(raw[0].physical)
        actual = replace(self.observation, pins=(replace(self.pin, excluded=True),))
        verify(value, actual)
        for pins in ((), (self.pin,), (replace(self.pin, excluded=True, number="99"),)):
            with self.subTest(pins=pins), self.assertRaises(PlainEDAError):
                verify(value, replace(actual, pins=pins))

    def test_dangling_pin_is_a_singleton_without_a_native_net(self):
        page = replace(self.schematic.pages[0], wires=())
        verify(
            replace(self.schematic, pages=(page,)),
            Observation((replace(self.pin, group=0),), (), (), (self.reference,)),
        )

    def test_native_disconnected_pin_and_wrong_coordinates_fail(self):
        for pin in (
            replace(self.pin, group=0),
            replace(self.pin, at=Point(D(131), D(140))),
            replace(self.pin, no_connect=True),
            replace(self.pin, number="2"),
        ):
            with self.assertRaises(PlainEDAError):
                verify(self.schematic, replace(self.observation, pins=(pin,)))

    def test_wrong_page_or_instance_owner_is_not_accepted_as_the_same_pin(self):
        for pin in (
            replace(self.pin, page="OtherPage"),
            replace(self.pin, reference="U2"),
            replace(self.pin, scene="other"),
        ):
            with self.subTest(pin=pin), self.assertRaises(PlainEDAError):
                verify(self.schematic, replace(self.observation, pins=(pin,)))

    def test_plain_named_alias_scope_is_page_local_even_within_scene(self):
        pages = (
            Page(
                "first",
                "first",
                wires=(
                    Wire(
                        (Point(D(0), D(0)), Point(D(10), D(0))),
                        aliases=(Alias("LOCAL_SIGNAL", Point(D(0), D(0))),),
                    ),
                    Wire(
                        (Point(D(0), D(20)), Point(D(10), D(20))),
                        aliases=(Alias("LOCAL_SIGNAL", Point(D(0), D(20))),),
                    ),
                ),
            ),
            Page(
                "second",
                "second",
                wires=(
                    Wire(
                        (Point(D(0), D(40)), Point(D(10), D(40))),
                        aliases=(Alias("LOCAL_SIGNAL", Point(D(0), D(40))),),
                    ),
                ),
            ),
        )
        same_scene = Schematic(
            "scope",
            "Scope",
            pages,
            root="same",
            scenes=(Scene("same", ("first", "second")),),
        )
        distinct_scenes = replace(
            same_scene,
            scenes=(Scene("same", ("first",)), Scene("other", ("second",))),
        )
        joined = compile(same_scene)
        separate = compile(distinct_scenes)
        self.assertEqual(len(joined.nets), 2)
        self.assertEqual(sorted(len(net.wires) for net in joined.nets), [1, 2])
        self.assertEqual(len(separate.nets), 2)
        self.assertEqual({net.names for net in separate.nets}, {("LOCAL_SIGNAL",)})

    def test_native_wire_gap_fails_even_with_correct_endpoints(self):
        pieces = (
            replace(self.wire, end=Point(D(150), D(140))),
            replace(self.wire, start=Point(D(160), D(140))),
        )
        with self.assertRaises(PlainEDAError):
            verify(self.schematic, replace(self.observation, wires=pieces))

    def test_generated_net_names_require_provenance_even_when_starting_n(self):
        with temporary_directory() as directory:
            xml = directory / "plan.xml"
            write_design(self.schematic, xml)
            root = ET.parse(xml)
            root.getroot().find(".//NetScalar/Defn").set("name", "N1")
            root.write(xml, encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                read_design(xml)
            self.assertEqual(len(read_design(xml, self.observation).pages), 1)
            authored = replace(self.wire, authored_name="N1")
            with self.assertRaises(PlainEDAError):
                read_design(xml, replace(self.observation, wires=(authored,)))

    def test_eight_native_measured_transforms(self):
        bounds = (Point(D(0), D(0)), Point(D(40), D(40)))
        expected = ((30, 40), (10, 40), (40, 10), (40, 30), (10, 0), (30, 0), (0, 30), (0, 10))
        for index, (rotation, mirror) in enumerate(
            (r, m) for r in (0, 90, 180, 270) for m in (False, True)
        ):
            self.assertEqual(
                transform(Point(D(30), D(40)), Point(D(0), D(0)), rotation, mirror, bounds),
                Point(*map(D, expected[index])),
            )

    def test_dbo_primitive_flag_mismatch_is_rejected(self):
        contradictory = replace(
            self.observation,
            pins=(replace(self.observation.pins[0], primitive=False), *self.observation.pins[1:]),
        )
        with self.assertRaises(PlainEDAError) as caught:
            verify(self.schematic, contradictory)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_TOPOLOGY_MISMATCH")

    def test_local_unit_drawn_inst_reference_inventory_and_negative_controls(self):
        local_pin = Pin("in", "IN", 0, Point(D(0), D(0)), Point(D(0), D(0)))
        local_unit = Unit(
            "local",
            (View("normal", (local_pin,), bounds=(Point(D(0), D(0)), Point(D(20), D(20)))),),
        )
        local_inst = Instance("X1", local_unit, "local", Point(D(200), D(200)), primitive=True)
        local_schematic = Schematic(
            "s",
            "S",
            (Page("p", "Page", (local_inst,)),),
        )
        local_pin_fact = NativePin(
            "main", "Page", "X1", 0, "IN", "", Point(D(200), D(200)), 0, False, True
        )
        local_ref = NativeReference("main", "Page", "X1", "", False)
        verify(local_schematic, Observation((local_pin_fact,), (), (), (local_ref,)))

        for bad_refs in (
            (),
            (local_ref, NativeReference("main", "Page", "X2", "", False)),
            (NativeReference("main", "Page", "X1", "", True),),
            (NativeReference("main", "Page", "X1", "A", False),),
        ):
            with self.subTest(bad_refs=bad_refs), self.assertRaises(PlainEDAError) as caught:
                verify(local_schematic, Observation((local_pin_fact,), (), (), bad_refs))
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_TOPOLOGY_MISMATCH")


if __name__ == "__main__":
    unittest.main()
