"""Text-block boundaries follow the independently characterized native numbers."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Pin
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text
from plaineda.native.allegro.metadata import Catalog
from plaineda.native.allegro.presentation_reader import _block


class TextBlockLimitTests(unittest.TestCase):
    def test_direct_text_block_model_rejects_invalid_native_numbers_and_dimensions(self):
        block = TextBlock(EntityId("block:valid"), 0, D(1), D(2), D("0.1"), D(0), D(2))
        cases = (
            ({"index": -1}, "INVALID_TEXT_BLOCK_NUMBER"),
            ({"index": 128}, "INVALID_TEXT_BLOCK_NUMBER"),
            ({"index": True}, "INVALID_INTEGER"),
            ({"width": D(0)}, "INVALID_TEXT_BLOCK_DIMENSION"),
            ({"height": D(-1)}, "INVALID_TEXT_BLOCK_DIMENSION"),
            ({"line_width": D(-1)}, "INVALID_TEXT_BLOCK_DIMENSION"),
            ({"character_spacing": D(-1)}, "INVALID_TEXT_BLOCK_DIMENSION"),
            ({"line_spacing": D(-1)}, "INVALID_TEXT_BLOCK_DIMENSION"),
        )
        for changes, expected_code in cases:
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError) as caught:
                replace(block, **changes)
            self.assertEqual(caught.exception.diagnostic.code, expected_code)

    def test_sources_resolves_numeric_text_block_references_before_serialization(self):
        source = Sources.empty(
            EntityId("footprint:text-block-relations"), "Text block relations", Units("mm", 4)
        )
        block = TextBlock(EntityId("text-block:65"), 64, D(1), D(2), D("0.1"), D(0), D(2))
        text = Text(
            EntityId("text:block-65"),
            0,
            "REF*",
            Point(D(0), D(0)),
            D(0),
            False,
            "REF DES/ASSEMBLY_TOP",
            block.id,
            block_number=65,
        )

        with self.assertRaises(PlainEDAError) as missing:
            replace(source, texts=(text,))
        self.assertEqual(missing.exception.diagnostic.code, "TEXT_BLOCK_NOT_FOUND")

        valid = replace(source, text_blocks=(block,), texts=(text,))
        text_document = dict(valid.documents())["text"]
        (row,) = text_document.require("texts")
        self.assertEqual(table(row).get("text_block"), 65)

        with self.assertRaises(PlainEDAError) as wrong_number:
            replace(valid, texts=(replace(text, block_number=64),))
        self.assertEqual(
            wrong_number.exception.diagnostic.code,
            "TEXT_BLOCK_NUMBER_MISMATCH",
        )

        duplicate_number = replace(block, id=EntityId("text-block:other"))
        with self.assertRaises(PlainEDAError) as duplicate:
            replace(valid, text_blocks=(block, duplicate_number))
        self.assertEqual(
            duplicate.exception.diagnostic.code,
            "DUPLICATE_TEXT_BLOCK_NUMBER",
        )

    def test_source_and_reader_accept_native_128_and_reject_129(self):
        block = TextBlock(EntityId("block:last"), 127, D(1), D(2), D("0.1"), D(0), D(2))
        canonical = replace(block, id=EntityId("text-block:128"))
        self.assertEqual(TextBlock.read_all(Settings().document((block,))), (canonical,))
        self.assertEqual(block.document().get("number"), 128)
        self.assertEqual(_block("128"), 128)
        for invalid in ("0", "129", "1.0", "-1"):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                _block(invalid)
        with self.assertRaises(PlainEDAError):
            TextBlock.read_all(Settings().document((replace(block, index=128),)))

    def test_legacy_text_block_ids_and_indices_remain_readable(self):
        legacy = table(
            freeze(
                {
                    "schema": "plaineda/footprint-parameters/1",
                    "display": {},
                    "text_blocks": [
                        {
                            "id": "block:legacy",
                            "index": 63,
                            "width": D(1),
                            "height": D(2),
                            "line_width": D("0.1"),
                            "character_spacing": D(0),
                            "line_spacing": D(2),
                        }
                    ],
                }
            )
        )
        block = TextBlock.read_all(legacy)[0]
        self.assertEqual((block.id, block.index), (EntityId("block:legacy"), 63))
        self.assertEqual(block.document().get("number"), 64)

    def test_numeric_text_reference_roundtrips_without_an_entity_id(self):
        text = {
            "schema": "plaineda/footprint-text/1",
            "texts": [
                {
                    "id": "text:one",
                    "index": 0,
                    "value": "REF*",
                    "x": D(0),
                    "y": D(0),
                    "rotation": D(0),
                    "mirrored": False,
                    "layer": "REF DES/ASSEMBLY_TOP",
                    "text_block": 128,
                }
            ],
        }
        from plaineda.footprint.text import Text

        item = Text.read_all(table(freeze(text)))[0]
        self.assertEqual((item.block, item.block_number), (EntityId("text-block:128"), 128))
        self.assertEqual(item.document().get("text_block"), 128)
        authored = item.source_document()
        self.assertIsNone(authored.get("id"))
        self.assertIsNone(authored.get("index"))
        self.assertEqual(item.id, EntityId("text:one"))

    def test_canonical_text_without_identity_has_stable_internal_occurrences(self):
        row = {
            "value": "REF*",
            "x": D(0),
            "y": D(0),
            "rotation": D(0),
            "mirrored": False,
            "layer": "REF DES/ASSEMBLY_TOP",
            "text_block": 1,
        }
        from plaineda.footprint.text import Text

        document = table(
            freeze(
                {
                    "schema": "plaineda/footprint-text/1",
                    "texts": [row, row],
                }
            )
        )
        first, second = Text.read_all(document)
        self.assertNotEqual(first.id, second.id)
        self.assertEqual((first.index, second.index), (0, 1))
        self.assertEqual(first.id, Text.read_all(document)[0].id)

    def test_direct_font_source_field_is_refused_at_schema_boundary(self):
        from plaineda.footprint.text import Text

        document = table(
            freeze(
                {
                    "schema": "plaineda/footprint-text/1",
                    "texts": [
                        {
                            "value": "DIRECT_FONT",
                            "x": D(0),
                            "y": D(0),
                            "rotation": D(0),
                            "mirrored": False,
                            "layer": "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                            "font": "Arial",
                        }
                    ],
                }
            )
        )
        with self.assertRaises(PlainEDAError) as failure:
            Text.read_all(document)
        self.assertEqual(failure.exception.diagnostic.code, "SCHEMA_VIOLATION")
        self.assertEqual(failure.exception.diagnostic.location, "texts[0].font")

    def test_pin_presentation_accepts_128_and_rejects_129(self):
        row = table(
            freeze(
                {
                    "id": "pin:1",
                    "index": 0,
                    "kind": "NUMBERED",
                    "number": "1",
                    "padstack": "PAD",
                    "x": 0,
                    "y": 0,
                    "rotation": 0,
                    "mirrored": False,
                    "presentation": {"text_block": 128},
                }
            )
        )
        document = table(freeze({"schema": "plaineda/footprint-pins/1", "pins": [row]}))
        self.assertEqual(Pin.read_all(document)[0].presentation.block, 128)
        presentation = table(row.require("presentation")).with_field("text_block", 129)
        with self.assertRaises(PlainEDAError):
            Pin.read_all(
                document.with_field("pins", (row.with_field("presentation", presentation),))
            )

    def test_legacy_catalog_reads_128_and_rejects_129(self):
        catalog = Catalog(
            EntityId("footprint:example"),
            "Example",
            (),
            (),
            (),
            (),
            ((127, EntityId("block:last")),),
        )
        self.assertEqual(Catalog.read(catalog.document()), catalog)
        invalid = replace(catalog, text_blocks=((128, EntityId("block:outside")),))
        with self.assertRaises(PlainEDAError):
            Catalog.read(invalid.document())


if __name__ == "__main__":
    unittest.main()
