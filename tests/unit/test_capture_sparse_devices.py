"""Instance transport retains selectors accepted by its own Symbol definition."""

import shutil
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture.schematics import read_instance, write_instance
from plaineda.native.capture.symbols import read_symbol, write_symbol
from plaineda.schematic import engine
from plaineda.schematic.connectivity import resolve_pins
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.support import temporary_directory


def package(numbering, *, sparse=True, homogeneous=True, count=3):
    units = tuple(
        Unit(
            f"part-{index}",
            (
                View("normal", (Pin("signal", "SIG", 0, Point(10, 0), Point(0, 0)),)),
                View(
                    "convert",
                    (Pin("alternate", "ALT", 3 + index % 2, Point(20, 0), Point(0, 0)),),
                ),
            ),
        )
        for index in range(count)
    )
    return Symbol(
        "package",
        "Package",
        units,
        mappings=tuple(
            PhysicalMapping(
                unit.id,
                ((0, f"{index}01"), (3 + index % 2, f"{index}02")),
                "" if sparse and index % 2 == 0 else f"X{index}",
            )
            for index, unit in enumerate(units)
        ),
        numbering=numbering,
        homogeneous=homogeneous,
    )


class CaptureSparseDeviceTests(unittest.TestCase):
    def assert_instance_roundtrip(self, symbol, unit, view):
        mapping = next(mapping for mapping in symbol.mappings if mapping.unit == unit.id)
        instance = Instance(
            "U1", symbol.id, unit.id, Point(0, 0), view=view.name, device=mapping.designator
        )
        page = Page("page", "Page", (instance,))
        Schematic("schematic", "Schematic", (page,), (symbol,))
        expected = resolve_pins(page, instance, symbol)
        root = ET.Element("Page")
        write_instance(root, instance, (symbol,), 1)
        actual, _ = read_instance(ET.fromstring(ET.tostring(root[0])), (symbol,))
        self.assertEqual(
            (actual.unit, actual.view, actual.device), (unit.id, view.name, mapping.designator)
        )
        self.assertEqual(resolve_pins(page, actual, symbol), expected)
        Schematic("schematic", "Schematic", (replace(page, instances=(actual,)),), (symbol,))
        rewritten = ET.Element("Page")
        write_instance(rewritten, actual, (symbol,), 1)
        self.assertEqual(ET.tostring(root), ET.tostring(rewritten))
        return root

    def test_sparse_and_explicit_selectors_work_with_authored_and_exported_caches(self):
        for numbering, sparse in ((0, True), (1, True), (0, False), (1, False), (2, False)):
            for homogeneous in (False, True):
                authored = package(numbering, sparse=sparse, homogeneous=homogeneous)
                root = ET.Element("Library")
                write_symbol(root, authored)
                exported = read_symbol(ET.fromstring(ET.tostring(root[0])))
                for symbol in (authored, exported):
                    for unit in symbol.units:
                        for view in unit.views:
                            with self.subTest(
                                numbering=numbering,
                                sparse=sparse,
                                homogeneous=homogeneous,
                                unit=unit.id,
                                view=view.name,
                                cache=symbol is exported,
                            ):
                                self.assert_instance_roundtrip(symbol, unit, view)

    def test_37_units_keep_numeric_and_alphabetic_default_slots(self):
        for numbering in (0, 1):
            symbol = package(numbering, count=37)
            for unit in symbol.units:
                with self.subTest(numbering=numbering, unit=unit.id):
                    self.assert_instance_roundtrip(symbol, unit, unit.views[0])

    def test_unknown_device_still_refuses_against_sparse_cache(self):
        for numbering in (0, 1):
            symbol = package(numbering)
            root = self.assert_instance_roundtrip(symbol, symbol.units[0], symbol.units[0].views[0])
            for selector in ("missing", "-99"):
                with self.subTest(numbering=numbering, selector=selector):
                    root[0].find("Defn").set("deviceDesignator", selector)
                    with self.assertRaises(PlainEDAError) as error:
                        read_instance(root[0], (symbol,))
                    self.assertEqual(error.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")

    def test_single_unit_without_mapping_retains_its_unbound_device(self):
        symbol = package(1, count=1)
        symbol = replace(symbol, mappings=())
        instance = Instance("U1", symbol.id, symbol.units[0].id, Point(0, 0), device="native")
        root = ET.Element("Page")
        write_instance(root, instance, (symbol,), 1)
        actual, _ = read_instance(root[0], (symbol,))
        self.assertEqual(actual.device, "native")

    def test_source_only_relocation_keeps_sparse_selectors_and_instance_fixed_point(self):
        for numbering in (0, 1):
            symbol = package(numbering)
            instance = Instance("U1", symbol.id, symbol.units[0].id, Point(0, 0), view="convert")
            value = Schematic(
                "schematic", "Schematic", (Page("page", "Page", (instance,)),), (symbol,)
            )
            with temporary_directory() as root:
                manifest = engine.write_source(value, root / "authored/schematic.toml")
                shutil.move(manifest.parent, root / "relocated")
                restored = engine.load(root / "relocated/schematic.toml").value
                self.assertEqual(restored, value)
                self.assert_instance_roundtrip(
                    restored.symbols[0],
                    restored.symbols[0].units[0],
                    restored.symbols[0].units[0].views[1],
                )
                second = engine.write_source(restored, root / "second/schematic.toml")
                self.assertEqual(
                    {
                        p.relative_to(root / "relocated"): p.read_bytes()
                        for p in (root / "relocated").rglob("*.toml")
                    },
                    {
                        p.relative_to(second.parent): p.read_bytes()
                        for p in second.parent.rglob("*.toml")
                    },
                )
