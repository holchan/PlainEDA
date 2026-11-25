"""Semantic renames preserve optional Footprint text presentation selectors."""

import unittest
from dataclasses import replace
from decimal import Decimal

from plaineda.commands.refactor import prepare
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId, Units
from plaineda.footprint.package import read
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import DrawingLayer, Technology
from plaineda.footprint.text import FontStyle, Text
from tests.support import temporary_directory


class FootprintRefactorTests(unittest.TestCase):
    def test_rename_with_text_without_a_numeric_block_selector(self):
        for styled in (False, True):
            with self.subTest(styled=styled), temporary_directory() as root:
                value = Sources.empty(EntityId("package"), "Package", Units("mm", 4))
                style = FontStyle("LABEL", "Arial", Decimal(1), Decimal(2), 100)
                text = Text(
                    EntityId("label"),
                    0,
                    "package",
                    Point(0, 0),
                    Decimal(0),
                    False,
                    "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                    None,
                    font_style=style.name if styled else None,
                )
                package = replace(
                    value, texts=(text,), font_styles=(style,) if styled else ()
                ).write(root / "package", root / "state")
                source = package.root / "footprint.toml"
                before = package.section("text")
                self.assertIsNone(before.require("texts")[0].get("text_block"))

                plan, validate = prepare(source, "footprint", "package", "renamed", EMPTY_RESOLVER)
                plan.apply(root / "state", validate)

                changed = read(source)
                self.assertEqual(changed.id.value, "renamed")
                self.assertEqual(changed.section("text"), before)

    def test_layer_rename_updates_mixed_text_selectors_without_changing_presentation(self):
        with temporary_directory() as root:
            old = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
            new = "PACKAGE GEOMETRY/OUTLINE_TOP"
            value = Sources.empty(EntityId("package"), "Package", Units("mm", 4))
            block = TextBlock(EntityId("block"), 0, *(Decimal(1),) * 5, "block")
            style = FontStyle("LABEL", "Arial", Decimal(1), Decimal(2), 100)
            text = Text(EntityId("plain"), 0, old, Point(0, 0), Decimal(0), False, old, None)
            package = replace(
                value,
                technology=Technology((DrawingLayer(EntityId("layer"), 0, old),), ()),
                text_blocks=(block,),
                font_styles=(style,),
                texts=(
                    text,
                    replace(text, id=EntityId("styled"), index=1, font_style=style.name),
                    replace(text, id=EntityId("blocked"), index=2, block=block.id),
                ),
            ).write(root / "package", root / "state")
            before = package.section("text")
            source = package.root / "footprint.toml"

            plan, validate = prepare(source, "layer", old, new, EMPTY_RESOLVER)
            plan.apply(root / "state", validate)

            after = read(source).section("text")
            expected = tuple(row.with_field("layer", new) for row in before.require("texts"))
            self.assertEqual(after, before.with_field("texts", expected))


if __name__ == "__main__":
    unittest.main()
