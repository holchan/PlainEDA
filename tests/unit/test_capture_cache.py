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

    def test_cache_respects_explicit_library_and_role_qualified_names(self):
        slash = replace(self.first, id="s1", name="port/foo", role=Role.NORMAL)
        port_sym = Symbol("s2", "foo", (Unit("u1"),), role=Role.PORT)
        root = self.cache(slash, port_sym)
        cache = read(tuple(root))
        self.assertEqual(len(cache.symbols), 2)
        with self.assertRaises(PlainEDAError) as caught:
            cache.select("port/foo", "normal", "MISSING.OLB")
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")

    def test_collection_roundtrip_and_bmp_bitfields_validation(self):
        import struct

        from plaineda.symbol.engine import load_collection, write_collection
        from plaineda.symbol.images import Bitmap
        from plaineda.symbol.model import Library

        norm = Symbol("same", "Norm", (Unit("u1"),), role=Role.NORMAL)
        port_sym = Symbol("same", "Port", (Unit("u1"),), role=Role.PORT)
        with temporary_directory() as root:
            path = write_collection(Library((norm, port_sym)), root / "col.toml")
            reloaded = load_collection(path).value
            self.assertEqual(len(reloaded.symbols), 2)
        dup_a = Symbol("a", "Dup", (Unit("u1"),), role=Role.NORMAL)
        dup_b = Symbol("b", "Dup", (Unit("u1"),), role=Role.NORMAL)
        with temporary_directory() as root, self.assertRaises(PlainEDAError) as caught:
            write_collection(Library((dup_a, dup_b)), root / "bad.toml")
        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_SYMBOL")

        header = (
            b"BM"
            + struct.pack("<I4xII", 58, 54, 40)
            + struct.pack("<iiHHIIIIII", 1, 1, 1, 32, 3, 4, 0, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        with self.assertRaises(PlainEDAError) as caught:
            Bitmap.decode(header)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_IMAGE_ASSET")


if __name__ == "__main__":
    unittest.main()
