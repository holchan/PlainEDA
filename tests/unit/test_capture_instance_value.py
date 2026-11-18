"""Schematic instance values preserve sparse overrides against Symbol defaults."""

import sys
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.schematics import read_instance, write_instance
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import Symbol, Unit, View


class CaptureInstanceValueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.symbol = Symbol(
            "resistor",
            "Resistor",
            (Unit("main", (View("normal", value="R_DEFAULT"),)),),
        )
        self.instance = Instance("R1", "resistor", "main", Point(D(100), D(100)))

    def design(self, instance: Instance) -> Schematic:
        return Schematic(
            "design",
            "Design",
            (Page("page", "Page", (instance,)),),
            (self.symbol,),
        )

    def test_empty_value_override_survives_reader_and_is_semantically_distinct(self):
        authored = self.design(
            Instance(
                "R1",
                "resistor",
                "main",
                Point(D(100), D(100)),
                properties=Table((("Value", ""),)),
            )
        )
        root = ET.Element("Page")
        write_instance(root, authored.pages[0].instances[0], authored.definitions, 1)
        node = root.find("PartInst")
        self.assertIsNotNone(node)
        part_value = node.find("PartValue/Defn")
        self.assertIsNotNone(part_value)
        self.assertEqual(part_value.get("name"), "")

        observed_instance, _ = read_instance(node, authored.definitions)
        self.assertEqual(observed_instance.properties.get("Value"), "")
        observed = self.design(observed_instance)
        self.assertEqual(schematic_state(authored), schematic_state(observed))

        part_value.set("name", "R_DEFAULT")
        default_instance, _ = read_instance(node, authored.definitions)
        self.assertIsNone(default_instance.properties.get("Value"))
        self.assertNotEqual(
            schematic_state(authored), schematic_state(self.design(default_instance))
        )

    def test_default_part_value_does_not_create_a_false_override(self):
        root = ET.Element("Page")
        write_instance(root, self.instance, (self.symbol,), 1)
        node = root.find("PartInst")
        self.assertIsNotNone(node)
        part_value = node.find("PartValue/Defn")
        self.assertIsNotNone(part_value)
        self.assertEqual(part_value.get("name"), "R_DEFAULT")

        observed, _ = read_instance(node, (self.symbol,))

        self.assertIsNone(observed.properties.get("Value"))
        self.assertEqual(
            schematic_state(self.design(self.instance)),
            schematic_state(self.design(observed)),
        )

    def test_missing_native_part_value_uses_the_effective_symbol_default(self):
        root = ET.Element("Page")
        write_instance(root, self.instance, (self.symbol,), 1)
        node = root.find("PartInst")
        self.assertIsNotNone(node)
        part_value = node.find("PartValue")
        self.assertIsNotNone(part_value)
        node.remove(part_value)

        observed, _ = read_instance(node, (self.symbol,))

        self.assertIsNone(observed.properties.get("Value"))
        self.assertEqual(
            schematic_state(self.design(self.instance)),
            schematic_state(self.design(observed)),
        )


if __name__ == "__main__":
    unittest.main()
