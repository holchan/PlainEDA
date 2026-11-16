"""Placed pin observations must agree with the referenced Symbol interface."""

from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture.schematics import read_instance, write_instance
from plaineda.native.capture.xml import element
from plaineda.schematic.model import Instance
from plaineda.symbol.model import Pin, Symbol, Unit, View


class CapturePinObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pin = Pin("input", "IN", 0, Point(10, 0), Point(0, 0))
        self.symbol = Symbol("gate", "Gate", (Unit("main", (View("normal", (self.pin,)),)),))
        self.instance = Instance("U1", "gate", "main", Point(100, 100))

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


if __name__ == "__main__":
    unittest.main()
