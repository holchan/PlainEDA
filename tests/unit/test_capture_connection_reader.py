"""Capture Port connections validate their native electrical type enumeration."""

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
from plaineda.native.capture.schematics import read_connection, write_connection
from plaineda.native.capture.symbols import PIN_TYPES
from plaineda.schematic.model import Connection, ConnectionRole
from plaineda.symbol.model import Role, Symbol


class CaptureConnectionReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.definition = Symbol("port", "PORT", role=Role.PORT)
        self.connection = Connection(
            ConnectionRole.PORT,
            "IN",
            self.definition.id,
            Point(D(0), D(0)),
        )

    def observed_connection(self, type_code: int):
        root = ET.Element("Page")
        write_connection(root, self.connection, (self.definition,), 1)
        node = root.find("Port")
        if node is None:
            self.fail("The connection writer omitted its Port.")
        definition = node.find("Defn")
        if definition is None:
            self.fail("The connection writer omitted its definition.")
        definition.set("type", str(type_code))
        return read_connection(node, (self.definition,))

    def test_all_characterized_port_electrical_types_are_decoded(self) -> None:
        for type_code, expected in enumerate(PIN_TYPES):
            with self.subTest(type_code=type_code):
                self.assertEqual(self.observed_connection(type_code).electrical, expected)

    def test_negative_or_out_of_range_port_type_refuses_instead_of_wrapping(self) -> None:
        for type_code in (-1, len(PIN_TYPES), 255):
            with self.subTest(type_code=type_code), self.assertRaises(PlainEDAError) as caught:
                self.observed_connection(type_code)
            self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_UNSUPPORTED_ENUM")


if __name__ == "__main__":
    unittest.main()
