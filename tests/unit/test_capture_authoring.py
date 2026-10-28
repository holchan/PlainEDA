"""Capture creation stays minimal; templates create independent source snapshots."""

import contextlib
import io
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.core.document import dumps, freeze, load, table
from plaineda.schematic.engine import load as load_schematic
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.model import SCHEMA, UNIT_SCHEMA, Unit, View, unit_data
from tests.support import temporary_directory


class CaptureAuthoringTests(unittest.TestCase):
    def test_template_assets_are_copied_and_survive_removing_the_original_sources(self):
        from plaineda.core.geometry import Point
        from plaineda.schematic.engine import write_sources
        from plaineda.schematic.model import Page, Schematic
        from plaineda.symbol.engine import write_source
        from plaineda.symbol.images import Bitmap, Image
        from plaineda.symbol.model import Symbol
        from tests.fixtures.capture_images import bitmap

        with temporary_directory() as root:
            original = root / "original"
            original.mkdir()
            zero = Point(0, 0)
            image = Image(zero, (zero, Point(20, 20)), Bitmap.decode(bitmap()))
            symbol = Symbol("part", "Part", (Unit("A", (View("normal", images=(image,)),)),))
            template = original / "symbol.toml"
            write_source(symbol, template, original / "assets")
            schematic = write_sources(
                Schematic("design", "Design", (Page("top", "Top", images=(image,)),), (symbol,)),
                original / "schematic",
            )
            for domain, selected, loader in (
                ("symbol", template, load_symbol),
                ("schematic", schematic, load_schematic),
            ):
                output = root / (domain + ".toml")
                self.invoke(
                    [domain, "new", "Copy", "--template", str(selected), "--output", str(output)]
                )
                before = loader(output)
                original_inputs = tuple(
                    item.path
                    for item in before.snapshot.inputs
                    if item.path.is_relative_to(original)
                )
                self.assertEqual(original_inputs, ())
                copied_assets = [
                    item.path for item in before.snapshot.inputs if item.path.suffix == ".bmp"
                ]
                self.assertTrue(copied_assets)
                self.assertTrue(
                    all(path.read_bytes() == image.asset.content for path in copied_assets)
                )
                selected.write_text("unreadable original", encoding="utf-8")
                self.assertEqual(loader(output).value, before.value)

    def invoke(self, arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = main(arguments)
        self.assertEqual(status, 0, output.getvalue())

    def test_new_sources_omit_deterministic_render_and_engine_defaults(self):
        with temporary_directory() as root:
            for domain, loader in (("symbol", load_symbol), ("schematic", load_schematic)):
                path = root / (domain + ".toml")
                self.invoke(
                    [domain, "new", "My source", "--id", domain + ":custom", "--output", str(path)]
                )
                document = load(path)
                self.assertEqual(document.require("id"), domain + ":custom")
                self.assertIsNone(document.get("defaults"))
                self.assertIsNone(document.get("properties"))
                self.assertLess(len(path.read_text().splitlines()), 17)
                loader(path)

    def test_symbol_template_copies_owned_unit_files_and_ignores_future_template_changes(self):
        with temporary_directory() as root:
            folder = root / "library"
            (folder / "units").mkdir(parents=True)
            unit = Unit("A")
            child = folder / "units/A.toml"
            child.write_text(dumps(unit_data(unit)), encoding="utf-8")
            source = folder / "arbitrary-symbol-name.toml"
            source.write_text(
                dumps(
                    table(
                        freeze(
                            {
                                "schema": SCHEMA,
                                "id": "symbol:base",
                                "name": "Base",
                                "units": [{"file": "units/A.toml", "schema": UNIT_SCHEMA}],
                            }
                        )
                    )
                ),
                encoding="utf-8",
            )
            before = source.read_bytes()
            destination = root / "variants/variant.toml"
            self.invoke(
                [
                    "symbol",
                    "new",
                    "Variant",
                    "--template",
                    str(source),
                    "--output",
                    str(destination),
                    "--json",
                ]
            )
            result = load_symbol(destination)
            self.assertEqual(result.value.name, "Variant")
            self.assertEqual(result.value.units, (unit,))
            self.assertNotIn(child, {item.path for item in result.snapshot.inputs})
            self.assertEqual(source.read_bytes(), before)
            authored = destination.read_text()
            self.assertNotIn("compose", authored)
            self.assertIn("variant.sources/units/A.toml", authored)
            self.assertTrue((destination.parent / "variant.sources/units/A.toml").is_file())
            changed = replace(unit, views=(View("normal", reference="Q"),))
            child.write_text(dumps(unit_data(changed)), encoding="utf-8")
            self.assertEqual(load_symbol(destination).value.units, (unit,))

    def test_schematic_template_is_an_independent_copy_with_changed_root_identity(self):
        with temporary_directory() as root:
            source = root / "base.toml"
            self.invoke(["schematic", "new", "Base", "--output", str(source)])
            target = root / "design/variant.toml"
            self.invoke(
                [
                    "schematic",
                    "new",
                    "Variant",
                    "--id",
                    "schematic:variant",
                    "--template",
                    str(source),
                    "--output",
                    str(target),
                ]
            )
            result = load_schematic(target).value
            self.assertEqual(result.name, "Variant")
            self.assertEqual(result.id, "schematic:variant")
            self.assertEqual(result.pages, load_schematic(source).value.pages)
            self.assertIsNone(load(target).get("compose"))
            source.write_text("invalid template after copying", encoding="utf-8")
            self.assertEqual(load_schematic(target).value, result)
