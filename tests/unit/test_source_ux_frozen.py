"""Agreed native meaning stays fixed while package and source codecs evolve."""

import unittest
from dataclasses import replace
from pathlib import Path

from plaineda.core.document import Table, dumps, load, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.sources import Sources
from plaineda.native.capture.symbols import read_library, write_library
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from plaineda.symbol.model import Library, PhysicalMapping, Pin, Symbol, Unit, View
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


class FrozenSourceUXTests(unittest.TestCase):
    def test_all_parameter_families_stay_in_one_unchanged_document(self):
        golden = ROOT / "tests/fixtures/source-ux/parameters.toml"
        document = load(golden)
        settings, blocks = Settings.read(document), TextBlock.read_all(document)
        self.assertEqual(dumps(settings.document(blocks)), golden.read_text())
        value = replace(
            Sources.empty(EntityId("frozen"), "Frozen", Units("mm", 4)),
            settings=settings,
            text_blocks=blocks,
        )
        with temporary_directory() as root:
            first = value.write(root / "first", root / "state")
            second = Sources.resolved(first).write(root / "second", root / "state")
            for result in (first, second):
                owner = next(s.path for s in result.sections if s.name == "parameters")
                self.assertEqual(owner.name, "parameters.toml")
                self.assertEqual(owner.read_text(), golden.read_text())
                parameter_documents = [
                    p
                    for p in result.root.rglob("*.toml")
                    if load(p).get("schema") == "plaineda/footprint-parameters/1"
                ]
                self.assertEqual(parameter_documents, [owner])
                self.assertEqual(
                    result.section("parameters").require("text_blocks"),
                    document.require("text_blocks"),
                )
                self.assertEqual(
                    set(dict(document.entries)),
                    {
                        "schema",
                        "display",
                        "text_blocks",
                        "smoothing",
                        "shapes",
                        "fillets",
                        "grids",
                        "test_preparation",
                    },
                )

    def test_physical_mapping_keeps_its_explicit_position_number_grammar(self):
        unit = Unit(
            "33",
            (
                View(
                    "normal",
                    (
                        Pin("first", "VSS960", 0, Point(0, 0), Point(10, 0)),
                        Pin("second", "VSS960", 1, Point(0, 10), Point(10, 10)),
                    ),
                ),
            ),
        )
        symbol = Symbol(
            "package",
            "Package",
            (unit,),
            mappings=(PhysicalMapping("33", ((0, "DF24"), (1, "DF28")), "33"),),
        )
        golden = (
            '[[mappings]]\ndesignator = "33"\nunit = "33"\n\n'
            '[[mappings.numbers]]\nnumber = "DF24"\nposition = 0\n\n'
            '[[mappings.numbers]]\nnumber = "DF28"\nposition = 1\n'
        )
        with temporary_directory() as root:
            for generation in (1, 2):
                path = root / str(generation) / "symbol.toml"
                write_source(symbol, path)
                doc = load(path)
                self.assertEqual(dumps(Table((("mappings", doc.require("mappings")),))), golden)
                symbol = load_symbol(path).value
                self.assertEqual(symbol.units[0].id, "33")
                self.assertEqual(symbol.mappings[0].numbers, ((0, "DF24"), (1, "DF28")))

    def test_heterogeneous_native_numeric_sections_are_never_humanized(self):
        names = tuple(str(n) for n in range(1, 38))
        units = tuple(
            Unit(
                name,
                (View("normal", value="VALUE_" + name), View("convert", value="ALTERNATE_" + name)),
            )
            for name in names
        )
        value = Symbol(
            "package",
            "Package",
            units,
            homogeneous=False,
            numbering=0,
            mappings=tuple(PhysicalMapping(name, designator=name) for name in names),
        )
        with temporary_directory() as root:
            xml = root / "native.xml"
            write_library(Library((value,)), xml)
            native = read_library(xml).symbols[0]
            self.assertEqual(tuple(unit.id for unit in native.units), names)
            self.assertEqual(tuple(mapping.designator for mapping in native.mappings), names)
            source = root / "symbol.toml"
            write_source(native, source)
            self.assertEqual(
                tuple(table(row).require("id") for row in sequence(load(source).require("units"))),
                names,
            )
            self.assertEqual(tuple(unit.id for unit in load_symbol(source).value.units), names)
