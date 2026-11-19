"""Placed pin observations preserve instance overrides and validate Symbol-derived facts."""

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
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.materialize import _instance_fields, cstring
from plaineda.native.capture.schematics import read_instance, write_instance
from plaineda.native.capture.xml import element, require_definition
from plaineda.schematic.connectivity import resolve_pins
from plaineda.schematic.model import (
    Instance,
    Page,
    PinOverride,
    override_from_data,
)
from plaineda.symbol.model import Display, Font, Pin, Symbol, Unit, View


class CapturePinObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pin = Pin("input", "IN", 0, Point(D(10), D(0)), Point(D(0), D(0)))
        self.symbol = Symbol("gate", "Gate", (Unit("main", (View("normal", (self.pin,)),)),))
        self.instance = Instance("U1", "gate", "main", Point(D(100), D(100)))

    def placed_instance(self) -> tuple[ET.Element, ET.Element]:
        root = ET.Element("Page")
        write_instance(root, self.instance, (self.symbol,), 1)
        instance = root.find("PartInst")
        if instance is None:
            self.fail("The instance writer omitted its PartInst.")
        pin = instance.find("PortInstScalar")
        if pin is None:
            self.fail("The instance writer omitted its placed terminal.")
        return instance, pin

    def test_absent_derived_fields_inherit_the_typed_symbol_pin(self) -> None:
        instance, _ = self.placed_instance()
        observed, _ = read_instance(instance, (self.symbol,))
        self.assertEqual(observed, self.instance)

    def test_explicit_matching_derived_fields_are_accepted(self) -> None:
        instance, pin = self.placed_instance()
        for name, value in (
            ("IsLong", True),
            ("IsClock", False),
            ("IsDot", False),
            ("IsLeftPointing", False),
            ("IsRightPointing", False),
            ("IsNetStyle", False),
            ("IsGlobal", False),
        ):
            element(pin, name, val=value)

        observed, _ = read_instance(instance, (self.symbol,))
        self.assertEqual(observed, self.instance)

    def test_mismatched_derived_pin_presentation_is_refused(self) -> None:
        for name, value in (
            ("IsLong", False),
            ("IsClock", True),
            ("IsDot", True),
            ("IsLeftPointing", True),
            ("IsRightPointing", True),
            ("IsNetStyle", True),
            ("IsGlobal", True),
        ):
            with self.subTest(flag=name):
                instance, pin = self.placed_instance()
                element(pin, name, val=value)
                with self.assertRaises(PlainEDAError) as caught:
                    read_instance(instance, (self.symbol,))
                self.assertEqual(
                    caught.exception.diagnostic.code, "CAPTURE_PIN_PRESENTATION_CONFLICT"
                )
                self.assertIn(name, caught.exception.diagnostic.location)

    def test_instance_pin_display_roundtrips_as_presentation_only(self) -> None:
        display = Display(
            "Number",
            Point(D(3), D(4)),
            rotation=90,
            justification=2,
            font=Font(name="Arial", height=-12, weight=500),
            color=7,
            mode=2,
            value_if_present=True,
        )
        override = PinOverride("input", number="17", displays=(display,))
        instance = Instance("U1", "gate", "main", Point(D(100), D(100)), pins=(override,))
        root = ET.Element("Page")
        write_instance(root, instance, (self.symbol,), 1)
        instance_node = root.find("PartInst")
        if instance_node is None:
            self.fail("The instance writer omitted its PartInst.")

        observed, _ = read_instance(instance_node, (self.symbol,))

        self.assertEqual(observed.pins, (override,))
        self.assertEqual(self.symbol.units[0].views[0].pins[0], self.pin)

    def test_missing_instance_visibility_inherits_an_invisible_definition_pin(self) -> None:
        pin = replace(self.pin, visible=False)
        symbol = replace(
            self.symbol,
            units=(
                replace(
                    self.symbol.units[0],
                    views=(replace(self.symbol.units[0].views[0], pins=(pin,)),),
                ),
            ),
        )
        root = ET.Element("Page")
        write_instance(root, self.instance, (symbol,), 1)
        node = root.find("PartInst")
        placed = node.find("PortInstScalar") if node is not None else None
        if placed is None:
            self.fail("The instance writer omitted its placed terminal.")
        require_definition(placed).attrib.pop("visible")

        observed, _ = read_instance(node, (symbol,))

        self.assertEqual(observed, self.instance)

    def test_partinst_power_pin_setting_explains_visible_global_portinst(self) -> None:
        global_pin = replace(self.pin, global_=True, visible=False)
        symbol = replace(
            self.symbol,
            units=(
                replace(
                    self.symbol.units[0],
                    views=(replace(self.symbol.units[0].views[0], pins=(global_pin,)),),
                ),
            ),
        )
        instance = replace(self.instance, power_pins_visible=True)
        root = ET.Element("Page")
        write_instance(root, instance, (symbol,), 1)
        node = root.find("PartInst")
        if node is None:
            self.fail("The instance writer omitted its PartInst.")
        placed = node.find("PortInstScalar")
        if placed is None:
            self.fail("The instance writer omitted its placed terminal.")
        require_definition(placed).set("visible", "1")

        observed, _ = read_instance(node, (symbol,))

        self.assertEqual(observed, instance)
        self.assertEqual(observed.pins, ())

    def test_unexplained_per_port_visibility_divergence_is_refused(self) -> None:
        instance, pin = self.placed_instance()
        require_definition(pin).set("visible", "0")

        with self.assertRaises(PlainEDAError) as caught:
            read_instance(instance, (self.symbol,))

        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_PIN_VISIBILITY_UNSUPPORTED")
        self.assertIn("U1/input", caught.exception.diagnostic.location)

    def test_power_pins_flag_does_not_explain_non_global_pin_visibility(self) -> None:
        instance, pin = self.placed_instance()
        require_definition(instance).set("powerpinsvisible", "1")
        require_definition(pin).set("visible", "0")

        with self.assertRaises(PlainEDAError) as caught:
            read_instance(instance, (self.symbol,))

        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_PIN_VISIBILITY_UNSUPPORTED")

    def test_source_pin_visibility_override_is_refused_explicitly(self) -> None:
        with self.assertRaises(PlainEDAError) as caught:
            override_from_data(
                Table((
                    ("pin", "input"),
                    ("visible", False),
                ))
            )

        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_PIN_VISIBILITY_UNSUPPORTED")

    def test_global_power_pins_setting_controls_wire_connection(self) -> None:
        global_pin = replace(self.pin, global_=True, visible=False)
        symbol = replace(
            self.symbol,
            units=(
                replace(
                    self.symbol.units[0],
                    views=(replace(self.symbol.units[0].views[0], pins=(global_pin,)),),
                ),
            ),
        )
        hidden = replace(self.instance, power_pins_visible=False)
        shown = replace(self.instance, power_pins_visible=True)
        page = Page("page", "Page")

        self.assertFalse(resolve_pins(page, hidden, symbol)[0].physical)
        self.assertTrue(resolve_pins(page, shown, symbol)[0].physical)

    def test_instance_pin_display_assignment_remains_uncharacterized(self) -> None:
        override = PinOverride("input", displays=(Display("Number", Point(D(3), D(4))),))
        instance = Instance("U1", "gate", "main", Point(D(100), D(100)), pins=(override,))
        root = ET.Element("Page")
        write_instance(root, instance, (self.symbol,), 1)
        instance_node = root.find("PartInst")
        if instance_node is None:
            self.fail("The instance writer omitted its PartInst.")
        placed_pin = instance_node.find("PortInstScalar")
        if placed_pin is None:
            self.fail("The instance writer omitted its placed terminal.")
        display_node = placed_pin.find("PortInstDisplayProp")
        if display_node is None:
            self.fail("The instance writer omitted the pin presentation.")
        definition = display_node.find("Defn")
        if definition is None:
            self.fail("The display writer omitted its definition.")
        definition.set("useredit", "1")

        with self.assertRaises(PlainEDAError) as caught:
            read_instance(instance_node, (self.symbol,))
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_DISPLAY_EDIT_UNCHARACTERIZED"
        )

    def test_native_restore_repairs_only_exact_pin_property_text(self) -> None:
        exact = '  "literal pin annotation"  '
        override = PinOverride(
            "input",
            properties=Table(
                (
                    ("USER_PIN_NOTE", exact),
                )
            ),
        )
        instance = replace(
            self.instance,
            properties=Table((("PSpiceTemplate", 'X^@REFDES "%1" @MODEL'),)),
            pins=(override,),
        )
        root = ET.Element("Page")
        write_instance(root, instance, (self.symbol,), 1)
        native_instance = root.find("PartInst")
        if native_instance is None:
            self.fail("The instance writer omitted its PartInst.")
        observed, _ = read_instance(native_instance, (self.symbol,))
        self.assertEqual(observed.pins, (override,))

        script = "\n".join(_instance_fields(Page("page", "Page", (instance,)), (self.symbol,)))

        self.assertIn("$instance NewPinsIter $status 1 1", script)
        self.assertIn("[$pin GetPinPosition $status] == 0", script)
        self.assertIn("$pin SetEffectivePropStringValue", script)
        self.assertIn(cstring("USER_PIN_NOTE"), script)
        self.assertIn(cstring(exact), script)
        self.assertIn("PSpiceTemplate", script)
        self.assertIn("INSTANCE_PIN_PROPERTY_WRITE_FAILED", script)
        self.assertIn("INSTANCE_PIN_FIELDS_MISSING", script)

    def test_native_restore_skips_plain_pin_properties(self) -> None:
        override = PinOverride(
            "input", properties=Table((("PSpiceModelingAppType", "PwlComparator"),))
        )
        instance = replace(self.instance, pins=(override,))

        self.assertEqual(_instance_fields(Page("page", "Page", (instance,)), (self.symbol,)), [])

    def test_instance_no_connect_override_preserves_definition_and_occurrence(self) -> None:
        definition_pin = replace(self.pin, no_connect=True)
        symbol = replace(
            self.symbol,
            units=(
                replace(
                    self.symbol.units[0],
                    views=(replace(self.symbol.units[0].views[0], pins=(definition_pin,)),),
                ),
            ),
        )
        override = PinOverride("input", no_connect=False)
        instance = replace(self.instance, pins=(override,))
        root = ET.Element("Page")
        write_instance(root, instance, (symbol,), 1)
        instance_node = root.find("PartInst")
        if instance_node is None:
            self.fail("The instance writer omitted its PartInst.")

        observed, _ = read_instance(instance_node, (symbol,))

        self.assertEqual(observed.pins, (override,))
        self.assertTrue(symbol.units[0].views[0].pins[0].no_connect)


if __name__ == "__main__":
    unittest.main()
