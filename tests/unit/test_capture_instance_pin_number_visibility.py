"""Capture PortInst number visibility must agree with its SymbolPin owner."""

from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture.schematics import read_instance, write_instance
from plaineda.schematic.model import Instance
from plaineda.symbol.model import Pin, Symbol, Unit, View


class CaptureInstancePinNumberVisibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pin = Pin(
            "input",
            "IN",
            0,
            Point(D(10), D(0)),
            Point(D(0), D(0)),
            number_visible=False,
        )
        self.symbol = Symbol(
            "gate", "Gate", (Unit("main", (View("normal", (self.pin,)),)),)
        )
        self.instance = Instance("U1", "gate", "main", Point(D(100), D(100)))

    def test_absent_number_visibility_inherits_the_definition(self) -> None:
        root = ET.Element("Page")
        write_instance(root, self.instance, (self.symbol,), 1)
        node = root.find("./PartInst")
        if node is None:
            self.fail("The instance writer omitted its PartInst.")

        observed, _ = read_instance(node, (self.symbol,))

        self.assertEqual(observed, self.instance)

    def test_explicit_matching_number_visibility_is_accepted(self) -> None:
        root = ET.Element("Page")
        write_instance(root, self.instance, (self.symbol,), 1)
        node = root.find("./PartInst")
        if node is None:
            self.fail("The instance writer omitted its PartInst.")
        placed = node.find("PortInstScalar")
        if placed is None:
            self.fail("The instance writer omitted its placed pin.")
        from plaineda.native.capture.xml import element

        element(placed, "IsNumberVisible", val=False)

        observed, _ = read_instance(node, (self.symbol,))

        self.assertEqual(observed, self.instance)

    def test_conflicting_number_visibility_is_refused(self) -> None:
        # The default definition says the number is visible; the occurrence's
        # explicitly persisted cache may not contradict that owner fact.
        visible_pin = Pin("input", "IN", 0, Point(D(10), D(0)), Point(D(0), D(0)))
        symbol = Symbol(
            "gate", "Gate", (Unit("main", (View("normal", (visible_pin,)),)),)
        )
        root = ET.Element("Page")
        write_instance(root, self.instance, (symbol,), 1)
        node = root.find("./PartInst")
        if node is None:
            self.fail("The instance writer omitted its PartInst.")
        placed = node.find("PortInstScalar")
        if placed is None:
            self.fail("The instance writer omitted its placed pin.")
        from plaineda.native.capture.xml import element

        element(placed, "IsNumberVisible", val=False)

        with self.assertRaises(PlainEDAError) as caught:
            read_instance(node, (symbol,))

        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_PIN_PRESENTATION_CONFLICT"
        )
        self.assertIn("IsNumberVisible", caught.exception.diagnostic.location)


if __name__ == "__main__":
    unittest.main()
