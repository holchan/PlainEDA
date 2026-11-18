"""Typed named Font Style source, reference and dimension conversion checks."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.package import blank
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import (
    FontStyle,
    Text,
    convert_font_style_units,
    validate_font_style_references,
)
from plaineda.footprint.unit_conversion import convert_sources_units
from plaineda.native.allegro.fontstyles import read as read_native_styles
from plaineda.native.allegro.observation import Fields, NativeObject, Observation
from plaineda.native.allegro.text import plan as text_plan


def style_document(*, name: str = "LABEL", **changes: object) -> Table:
    value: dict[str, object] = {
        "name": name,
        "font": "Arial",
        "height": D("1.25"),
        "line_spacing": D("1.75"),
        "width_scale_percent": 83,
        "bold": True,
        "italic": False,
        "underline": True,
    }
    value.update(changes)
    return table(freeze(value))


def text_document(*rows: dict[str, object]) -> Table:
    return blank("text").with_field("texts", tuple(table(freeze(row)) for row in rows))


def text_row(**changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "value": "LABEL",
        "x": D(0),
        "y": D(0),
        "rotation": D(0),
        "mirrored": False,
        "layer": "PACKAGE GEOMETRY/SILKSCREEN_TOP",
        "font_style": "LABEL",
    }
    value.update(changes)
    return value


class FontStyleSourceTests(unittest.TestCase):
    def test_native_empty_style_inventory_is_distinct_from_missing_inventory(self):
        root = NativeObject("root", Fields(()), None)
        empty = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root,),
            (),
            (),
            (("text_styles", None), ("text_style_owners", None)),
        )
        self.assertEqual(read_native_styles(empty, Units("mm", 4)), ())

        missing = replace(empty, inventory=(("text_styles", None),))
        with self.assertRaisesRegex(PlainEDAError, "ownership was not observed"):
            read_native_styles(missing, Units("mm", 4))

        inconsistent = replace(
            empty, inventory=(("text_styles", ("LABEL",)), ("text_style_owners", None))
        )
        with self.assertRaisesRegex(PlainEDAError, "ownership was not observed"):
            read_native_styles(inconsistent, Units("mm", 4))

    def test_named_style_roundtrips_natural_name_and_characteristics(self):
        document = blank("text").with_field("font_styles", (style_document(),))

        (style,) = FontStyle.read_all(document)

        self.assertEqual(
            style,
            FontStyle("LABEL", "Arial", D("1.25"), D("1.75"), 83, True, False, True),
        )
        self.assertEqual(style.document().require("name"), "LABEL")

    def test_direct_font_style_construction_enforces_typed_source_invariants(self):
        cases = (
            ({"name": " "}, "INVALID_FONT_STYLE_NAME"),
            ({"font": ""}, "INVALID_FONT_STYLE_FONT"),
            ({"height": D(0)}, "INVALID_FONT_STYLE_DIMENSION"),
            ({"line_spacing": D(-1)}, "INVALID_FONT_STYLE_DIMENSION"),
            ({"width_scale_percent": 0}, "INVALID_FONT_STYLE_WIDTH_SCALE"),
            ({"bold": "true"}, "INVALID_FONT_STYLE_ATTRIBUTE"),
        )
        for changes, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                values = {
                    "name": "LABEL",
                    "font": "Arial",
                    "height": D("1.25"),
                    "line_spacing": D("1.75"),
                    "width_scale_percent": 83,
                }
                values.update(changes)
                with self.assertRaises(PlainEDAError) as caught:
                    FontStyle(**values)
                self.assertEqual(caught.exception.diagnostic.code, expected_code)

        normalized = FontStyle("LABEL", "Arial", "1.25", 2, D(83))
        self.assertEqual(normalized.height, D("1.25"))
        self.assertEqual(normalized.line_spacing, D(2))
        self.assertEqual(normalized.width_scale_percent, 83)

    def test_sources_validates_font_style_references_and_definition_uniqueness(self):
        empty = Sources.empty(EntityId("footprint:text-style-source"), "Text style", Units("mm", 4))
        text = Text(
            EntityId("text:label"),
            0,
            "LABEL",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            None,
            font_style="LABEL",
        )
        style = FontStyle("LABEL", "Arial", D("1.25"), D("1.75"), 83)

        with self.assertRaises(PlainEDAError) as missing:
            replace(empty, texts=(text,))
        self.assertEqual(missing.exception.diagnostic.code, "FONT_STYLE_NOT_FOUND")

        resolved = replace(empty, texts=(text,), font_styles=(style,))
        self.assertEqual(resolved.font_styles, (style,))
        with self.assertRaises(PlainEDAError) as duplicate:
            replace(resolved, font_styles=(style, style))
        self.assertEqual(duplicate.exception.diagnostic.code, "DUPLICATE_FONT_STYLE_NAME")

    def test_duplicate_natural_names_are_rejected(self):
        document = blank("text").with_field(
            "font_styles", (style_document(), style_document())
        )

        with self.assertRaises(PlainEDAError) as caught:
            FontStyle.read_all(document)

        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_FONT_STYLE_NAME")

    def test_invalid_style_dimensions_width_and_boolean_are_rejected(self):
        cases = (
            (style_document(height=D(0)), "SCHEMA_VIOLATION"),
            (style_document(line_spacing=D(-1)), "SCHEMA_VIOLATION"),
            (style_document(width_scale_percent=0), "SCHEMA_VIOLATION"),
            (style_document(bold="true"), "SCHEMA_VIOLATION"),
        )
        for row, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                document = blank("text").with_field("font_styles", (row,))
                with self.assertRaises(PlainEDAError) as caught:
                    FontStyle.read_all(document)
                self.assertEqual(caught.exception.diagnostic.code, diagnostic)

    def test_text_prefers_named_style_when_style_and_block_are_both_supplied(self):
        (styled,) = Text.read_all(text_document(text_row()))
        blocked_row = text_row()
        blocked_row.pop("font_style")
        blocked_row["text_block"] = 1
        (blocked,) = Text.read_all(text_document(blocked_row))
        no_style_row = text_row()
        no_style_row.pop("font_style")
        (unselected,) = Text.read_all(text_document(no_style_row))

        self.assertEqual(styled.font_style, "LABEL")
        self.assertIsNone(styled.block)
        self.assertEqual(blocked.block_number, 1)
        self.assertIsNone(blocked.font_style)
        self.assertIsNone(unselected.block)
        self.assertIsNone(unselected.font_style)
        self.assertIsNone(styled.source_document().get("text_block"))
        self.assertIsNone(unselected.source_document().get("text_block"))
        self.assertIsNone(unselected.source_document().get("font_style"))

        combined_row = text_row(text_block=1)
        (combined,) = Text.read_all(text_document(combined_row))
        self.assertEqual(combined.font_style, "LABEL")
        self.assertEqual(combined.block, EntityId("text-block:1"))
        self.assertEqual(combined.block_number, 1)
        self.assertEqual(combined.source_document().get("font_style"), "LABEL")
        self.assertIsNone(combined.source_document().get("text_block"))
        constructed_combined = replace(combined)
        self.assertEqual(constructed_combined.font_style, "LABEL")
        self.assertEqual(constructed_combined.block, EntityId("text-block:1"))
        self.assertEqual(constructed_combined.block_number, 1)

        style = FontStyle("LABEL", "Arial", D("1.25"), D("1.75"), 83)
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(0))
        empty = Sources.empty(
            EntityId("footprint:text-selector-precedence"), "Text", Units("mm", 4)
        )
        resolved = replace(
            empty,
            texts=(combined,),
            text_blocks=(block,),
            font_styles=(style,),
        )
        text_source = dict(resolved.documents())["text"]
        (canonical_row,) = sequence(text_source.require("texts"))
        canonical_text = table(canonical_row)
        self.assertEqual(canonical_text.require("font_style"), "LABEL")
        self.assertIsNone(canonical_text.get("text_block"))
        self.assertEqual(resolved.text_blocks, (block,))
        validate_font_style_references(resolved.texts, resolved.font_styles)
        program = "\n".join(
            text_plan((combined,), (block,), Units("mm", 4), styles=(style,))
        )
        self.assertIn('?textStyle "LABEL"', program)
        self.assertNotIn("?textBlock", program)

        with self.assertRaises(PlainEDAError):
            replace(unselected, block_number=1)

    def test_style_precedence_does_not_fall_back_or_hide_invalid_block_data(self):
        (combined,) = Text.read_all(text_document(text_row(text_block=1, font_style="MISSING")))
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(0))
        empty = Sources.empty(
            EntityId("footprint:text-selector-missing-style"), "Text", Units("mm", 4)
        )
        with self.assertRaises(PlainEDAError) as missing:
            replace(empty, texts=(combined,), text_blocks=(block,))
        self.assertEqual(missing.exception.diagnostic.code, "FONT_STYLE_NOT_FOUND")

        with self.assertRaises(PlainEDAError) as invalid_block:
            Text.read_all(text_document(text_row(text_block=129)))
        self.assertEqual(invalid_block.exception.diagnostic.code, "SCHEMA_VIOLATION")

        (styled_with_dangling_block,) = Text.read_all(
            text_document(text_row(text_block="text-block:missing", font_style="LABEL"))
        )
        style = FontStyle("LABEL", "Arial", D("1.25"), D("1.75"), 83)
        empty = Sources.empty(
            EntityId("footprint:text-selector-dangling-block"), "Text", Units("mm", 4)
        )
        with self.assertRaises(PlainEDAError) as dangling:
            replace(empty, texts=(styled_with_dangling_block,), font_styles=(style,))
        self.assertEqual(dangling.exception.diagnostic.code, "TEXT_BLOCK_NOT_FOUND")

    def test_dangling_natural_name_reference_is_rejected(self):
        (styled,) = Text.read_all(text_document(text_row()))

        with self.assertRaises(PlainEDAError) as caught:
            validate_font_style_references((styled,), ())

        self.assertEqual(caught.exception.diagnostic.code, "FONT_STYLE_NOT_FOUND")

    def test_text_block_numeric_route_remains_a_block_reference(self):
        block_row = text_row()
        block_row.pop("font_style")
        block_row["text_block"] = 65
        (blocked,) = Text.read_all(text_document(block_row))

        self.assertEqual(blocked.document().require("text_block"), 65)
        self.assertIsNone(blocked.document().get("font_style"))

    def test_font_style_dimensions_convert_with_owner_scoped_reports(self):
        (source_style,) = FontStyle.read_all(
            blank("text").with_field(
                "font_styles", (style_document(height=D("25.4"), line_spacing=D("50.8")),)
            )
        )

        converted, reports = convert_font_style_units(
            (source_style,), Units("mm", 4), Units("mil", 3)
        )

        self.assertEqual(converted[0].height, D("1000"))
        self.assertEqual(converted[0].line_spacing, D("2000"))
        self.assertEqual(tuple(item.owner for item in reports), ("font_style[name=LABEL]",) * 2)
        self.assertEqual(tuple(item.field for item in reports), ("height", "line_spacing"))
        self.assertEqual(tuple(item.difference_mm for item in reports), (D(0), D(0)))

    def test_footprint_conversion_keeps_named_style_dimensions_and_reports(self):
        style = FontStyle("LABEL", "Arial", D("25.4"), D("50.8"), 83)
        empty = Sources.empty(EntityId("footprint:empty"), "Empty", Units("mm", 4))
        design = empty.design.with_field(
            "extents",
            table(
                freeze(
                    {"min_x": D(0), "min_y": D(0), "max_x": D("25.4"), "max_y": D("25.4")}
                )
            ),
        )
        sources = replace(
            empty,
            design=design,
            font_styles=(style,),
        )

        converted = convert_sources_units(sources, Units("mil", 3))

        self.assertEqual(converted.sources.font_styles[0].height, D("1000"))
        self.assertEqual(converted.sources.font_styles[0].line_spacing, D("2000"))
        style_report = tuple(
            (item.owner, item.field)
            for item in converted.report
            if item.owner.startswith("font_style")
        )
        self.assertEqual(
            style_report,
            (("font_style[name=LABEL]", "height"), ("font_style[name=LABEL]", "line_spacing")),
        )


if __name__ == "__main__":
    unittest.main()
