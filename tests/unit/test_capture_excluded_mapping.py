"""Offline ownership regressions for Capture device-level excluded pin positions."""

import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D

from plaineda.core.geometry import Point
from plaineda.native.capture.symbols import read_symbol, write_symbol
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View


class CaptureExcludedMappingTests(unittest.TestCase):
    def test_excluded_positions_remain_scoped_to_their_physical_device(self) -> None:
        pins = (
            Pin("signal", "SIG", 0, Point(D(0), D(0)), Point(D(10), D(0))),
            Pin("supply", "VDD", 1, Point(D(0), D(20)), Point(D(10), D(20))),
        )
        symbol = Symbol(
            "two-device-package",
            "Two device package",
            (
                Unit("A", (View("normal", pins),)),
                Unit("B", (View("normal", pins),)),
            ),
            mappings=(
                PhysicalMapping("A", ((0, "1"), (1, "2")), "A", excluded=(1,)),
                PhysicalMapping("B", ((0, "1"), (1, "2")), "B", excluded=(0,)),
            ),
            numbering=1,
        )
        root = ET.Element("Library")
        write_symbol(root, symbol)
        package = root.find("Package")
        self.assertIsNotNone(package)
        actual = read_symbol(package)
        self.assertEqual(
            {mapping.unit: mapping.excluded for mapping in actual.mappings},
            {"A": (1,), "B": (0,)},
        )

        parts = {
            node.find("Defn").get("designator"): node
            for node in package.findall("./LibPart/PhysicalPart")
        }
        self.assertEqual(set(parts), {"A", "B"})
        excluded_a = parts["A"].find("PinShared/Defn")
        excluded_b = parts["B"].find("PinShared/Defn")
        self.assertIsNotNone(excluded_a)
        self.assertIsNotNone(excluded_b)
        self.assertEqual(excluded_a.get("position"), "1")
        self.assertEqual(excluded_b.get("position"), "0")

        # Alter one Device only: extraction must not leak its flag to the sibling.
        excluded_a.set("shared", "0")
        changed = read_symbol(package)
        self.assertEqual(
            {mapping.unit: mapping.excluded for mapping in changed.mappings},
            {"A": (), "B": (0,)},
        )


if __name__ == "__main__":
    unittest.main()
