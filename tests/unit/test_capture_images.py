"""External image payloads are declared, validated and included in source snapshots."""

import struct
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.geometry import Point
from plaineda.core.source_graph import SourceGraph
from plaineda.native.capture.semantics import symbol_state
from plaineda.symbol.engine import load, write_source
from plaineda.symbol.images import Bitmap, Image, provider
from plaineda.symbol.images import data as image_data
from plaineda.symbol.images import from_data as image_from_data
from plaineda.symbol.model import Symbol, Unit, View
from tests.fixtures.capture_images import bitmap, native_bitmap
from tests.support import temporary_directory


class ImageAssetTests(unittest.TestCase):
    def test_page_image_anchor_is_not_silently_moved_to_its_bounds(self):
        from plaineda.native.capture.materialize import _bitmaps

        image = Image(Point(0, 0), (Point(1, 2), Point(10, 20)), Bitmap.decode(native_bitmap()))
        with temporary_directory() as directory, self.assertRaises(PlainEDAError) as refused:
            _bitmaps((image,), directory, page=True)
        self.assertEqual(refused.exception.diagnostic.code, "CAPTURE_IMAGE_PLACEMENT_UNSUPPORTED")

    def test_unstable_single_pixel_page_bitmap_refuses_before_native_construction(self):
        from plaineda.native.capture.materialize import _bitmaps

        image = Image(Point(0, 0), (Point(0, 0), Point(10, 10)), Bitmap.decode(bitmap()))
        with temporary_directory() as directory, self.assertRaises(PlainEDAError) as refused:
            _bitmaps((image,), directory, page=True)
        self.assertEqual(refused.exception.diagnostic.code, "CAPTURE_IMAGE_DIMENSIONS_UNSUPPORTED")

    def test_native_bitmap_aliases_are_short_exact_and_distinct_across_views(self):
        from plaineda.native.capture.materialize import _artwork

        zero = Point(D(0), D(0))
        first = Image(zero, (zero, Point(D(1), D(1))), Bitmap.decode(bitmap()))
        changed = bitmap()[:-4] + b"\xff\x00\x00\x00"
        second = Image(zero, first.bounds, Bitmap.decode(changed))
        with temporary_directory() as directory:
            first_script = _artwork(View("normal", images=(first,)), directory)
            second_script = _artwork(View("normal", images=(second, first)), directory)
            self.assertEqual((directory / "bitmap0.bmp").read_bytes(), first.asset.content)
            self.assertEqual((directory / "bitmap1.bmp").read_bytes(), second.asset.content)
            self.assertEqual(len(tuple(directory.glob("*.bmp"))), 2)
            self.assertIn("bitmap0.bmp", "\n".join(first_script))
            self.assertIn("bitmap1.bmp", "\n".join(second_script))
            self.assertNotIn(first.asset.digest, "\n".join(first_script))

    def test_composed_asset_ref_uses_its_field_owner(self):
        asset = Bitmap.decode(bitmap(), "old.bmp")
        image = Image(Point(D(0), D(0)), (Point(D(0), D(0)), Point(D(10), D(10))), asset)
        with temporary_directory() as directory:
            base = directory / "base"
            variant = directory / "variant"
            base.mkdir()
            variant.mkdir()
            (base / "old.bmp").write_bytes(bitmap())
            # A wrong owner selects this corrupt decoy even though the retained
            # digest and media type legitimately originated in the base source.
            (base / "new.bmp").write_bytes(b"wrong owner")
            (variant / "new.bmp").write_bytes(bitmap())
            (base / "source.toml").write_text(
                dumps(Table((("image", image_data(image)),))), encoding="utf-8"
            )
            selected = variant / "source.toml"
            selected.write_text(
                dumps(
                    table(
                        freeze(
                            {
                                "compose": [
                                    {"source": "../base/source.toml"},
                                    {"set": {"image.asset.ref": "new.bmp"}},
                                ]
                            }
                        )
                    )
                ),
                encoding="utf-8",
            )
            graph = SourceGraph()
            document = graph.resolve_table(selected)
            actual = image_from_data(table(document.require("image")), provider(graph, selected))
            self.assertEqual(actual.asset.digest, asset.digest)
            paths = {item.path for item in graph.snapshot().inputs}
            self.assertIn((variant / "new.bmp").resolve(), paths)
            self.assertNotIn((base / "new.bmp").resolve(), paths)

    def test_bmp_payload_and_source_roundtrip(self):
        asset = Bitmap.decode(bitmap())
        self.assertEqual((asset.width, asset.height), (1, 1))
        image = Image(Point(D(0), D(0)), (Point(D(0), D(0)), Point(D(10), D(10))), asset)
        symbol = Symbol("image", "Image", (Unit("main", (View("normal", images=(image,)),)),))
        with temporary_directory() as directory:
            source = directory / "custom-name.toml"
            write_source(symbol, source, directory / "payload")
            resolved = load(source)
            self.assertEqual(symbol_state(symbol), symbol_state(resolved.value))
            self.assertEqual(len(resolved.snapshot.inputs), 2)
            payload = next((directory / "payload").glob("*.bmp"))
            payload.write_bytes(bitmap()[:-1])
            with self.assertRaises(PlainEDAError):
                resolved.snapshot.verify()
            with self.assertRaises(PlainEDAError):
                load(source)

    def test_malformed_and_truncated_bmp_fail(self):
        for content in (
            b"xml backup",
            bitmap()[:-1],
            bitmap()[:18] + struct.pack("<i", -1) + bitmap()[22:],
        ):
            with self.assertRaises(PlainEDAError):
                Bitmap.decode(content)


if __name__ == "__main__":
    unittest.main()
