"""Schematic source publication owns Page-private Symbol bitmap dependencies."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Point
from plaineda.schematic.engine import load, write_source
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.images import Bitmap, Image
from plaineda.symbol.model import PhysicalMapping, Symbol, Unit, View
from tests.fixtures.capture_images import bitmap
from tests.support import temporary_directory


class SchematicAssetTests(unittest.TestCase):
    def test_private_symbol_bitmap_is_published_in_inline_page(self):
        self.check_private_symbol_assets(split=False)

    def test_private_symbol_bitmaps_survive_split_package_relocation(self):
        self.check_private_symbol_assets(split=True)

    def check_private_symbol_assets(self, *, split: bool):
        zero = Point(0, 0)
        image = Image(zero, (zero, Point(10, 10)), Bitmap.decode(bitmap(), "missing.bmp"))
        other_image = Image(
            Point(1, 2),
            (Point(1, 2), Point(3, 4)),
            Bitmap.decode(bitmap(red=0, blue=255), "missing.bmp"),
        )
        unit = Unit("main", (View("normal", images=(image,)),))
        if split:
            unit = Unit("main", (View("normal", images=(image,)), View("convert", images=(image,))))
        private = Symbol(
            "private",
            "Private",
            (unit, Unit("other", (View("normal", images=(other_image,)),))),
            mappings=(
                PhysicalMapping("main", designator="A"),
                PhysicalMapping("other", designator="B"),
            ),
        )
        page = Page(
            "owner",
            "Owner",
            (Instance("U1", "private", "main", zero, device="A"),),
            symbols=(private,),
        )
        pages = (page, Page("other", "Other")) if split else (page,)
        original = Schematic("design", "Design", pages)
        with temporary_directory() as root:
            published = root / "published"
            source = write_source(original, published / "schematic.toml")
            restored = load(source).value
            self.assertEqual(restored.symbols, ())
            self.assertEqual(len(tuple(published.rglob("*.bmp"))), 2)
            relocated = root / "relocated"
            published.rename(relocated)
            rebuilt = load(relocated / source.name).value
            actual = rebuilt.pages[0].symbols[0]
            self.assertEqual(actual.id, private.id)
            self.assertEqual(len(actual.units), 2)
            for view in actual.units[0].views:
                self.assertEqual(view.images[0].asset.content, image.asset.content)
                self.assertEqual(view.images[0].bounds, image.bounds)
            other = actual.units[1].views[0].images[0]
            self.assertEqual(other.asset.content, other_image.asset.content)
            self.assertEqual(other.at, other_image.at)
            self.assertEqual(other.bounds, other_image.bounds)
            if split:
                self.assertEqual(rebuilt.pages[1].symbols, ())
        self.assertEqual(original.pages[0].symbols[0], private)


if __name__ == "__main__":
    unittest.main()
