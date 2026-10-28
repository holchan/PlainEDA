"""Native cache names cannot collapse distinct owned Symbol snapshots."""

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
from plaineda.native.capture.cache import read, source
from plaineda.native.capture.schematics import read_design, write_design
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.symbols import write_symbol
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import PhysicalMapping, Pin, Role, Symbol, Unit, View, data, from_data
from tests.support import temporary_directory


class NativeCacheTests(unittest.TestCase):
    def setUp(self):
        self.pin = Pin("p", "IN", 0, Point(D(0), D(0)), Point(D(0), D(0)))
        self.first = Symbol(
            "first",
            "SameName",
            (Unit("main", (View("normal", (self.pin,)),)),),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        other_view = replace(self.first.units[0].views[0], pins=(replace(self.pin, name="OTHER"),))
        self.second = replace(self.first, id="second", units=(Unit("main", (other_view,)),))

    def cache(self, *symbols):
        root = ET.Element("Cache")
        for symbol in symbols:
            write_symbol(root, symbol)
            root[-1].find("Defn").set("sourceLibName", source(symbol))
        return root

    def test_same_name_snapshots_retain_explicit_selection_and_complete_state(self):
        cache = read(tuple(self.cache(self.first, self.second)))
        self.assertEqual(len(cache.symbols), 2)
        first = cache.select("SameName", "normal", source(self.first).lower())
        second = cache.select("SameName", "normal", source(self.second))
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.units[0].views[0].pins[0].name, "IN")
        self.assertEqual(second.units[0].views[0].pins[0].name, "OTHER")
        with self.assertRaises(PlainEDAError):
            cache.select("SameName", "normal", "unknown.OLB")
        value = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "Page",
                    (
                        Instance("U1", "first", "main", Point(D(0), D(0))),
                        Instance("U2", "second", "main", Point(D(100), D(0))),
                    ),
                ),
            ),
            (self.first, self.second),
        )
        with temporary_directory() as directory:
            path = directory / "design.xml"
            write_design(value, path)
            observed = read_design(path)
        self.assertEqual(schematic_state(observed), schematic_state(value))
        self.assertNotEqual(
            observed.pages[0].instances[0].definition, observed.pages[0].instances[1].definition
        )

    def test_one_native_locator_cannot_select_conflicting_states(self):
        root = self.cache(self.first, self.second)
        root[1].find("Defn").set("sourceLibName", source(self.first))
        with self.assertRaises(PlainEDAError):
            read(tuple(root))

    def test_equal_snapshots_coalesce_without_canonical_vendor_locations(self):
        cache = read(tuple(self.cache(self.first, replace(self.first, id="copy"))))
        self.assertEqual(len(cache.symbols), 1)
        document = data(cache.symbols[0])
        self.assertNotIn("sourceLibName", str(document))
        self.assertEqual(from_data(document), cache.symbols[0])

    def test_bus_and_scalar_terminals_preserve_explicit_empty_package_numbers(self):
        pin = replace(self.pin, name="DATA[0:7]", bus=True)
        value = replace(
            self.first,
            units=(Unit("main", (View("normal", (pin,)),)),),
            mappings=(PhysicalMapping("main", ((0, ""),)),),
        )
        self.assertEqual(from_data(data(value)), value)
        scalar = replace(self.first, mappings=(PhysicalMapping("main", ((0, ""),)),))
        self.assertEqual(from_data(data(scalar)), scalar)
        self.assertNotEqual(data(scalar), data(replace(scalar, mappings=())))

    def test_pin_shape_dsn_cache_refuses_before_writing_or_publishing_a_plan(self):
        shape = Symbol("shape", "Shape", role=Role.PIN_SHAPE)
        value = Schematic("s", "S", (Page("p", "Page"),), (shape,))
        with temporary_directory() as directory:
            path = directory / "design.xml"
            path.write_text("previous generation")
            with self.assertRaises(PlainEDAError) as error:
                write_design(value, path)
            self.assertEqual(error.exception.diagnostic.code, "CAPTURE_PIN_SHAPE_CACHE_UNSUPPORTED")
            self.assertEqual(path.read_text(), "previous generation")


if __name__ == "__main__":
    unittest.main()
