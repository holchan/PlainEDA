"""Prove named Font Style ownership and source-only reconstruction in Allegro."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, sequence, table
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.package import read as read_package
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import FontStyle, Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify as verify_sources
from plaineda.native.allegro.source_reader import read as read_native


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeFontStyleTests(unittest.TestCase):
    def test_both_source_selectors_prefer_style_through_source_only_g2(self):
        configured_root = os.environ.get("PLAINEDA_TASK179_TX1_003_EVIDENCE_ROOT")
        root = (
            Path(configured_root)
            if configured_root
            else (
                Path(tempfile.gettempdir())
                / "domain-profile-font-style-precedence"
                / str(uuid4())
            )
        )
        root.mkdir(parents=True, exist_ok=False)
        print(f"domain-profile Font Style precedence evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)

        base = Sources.resolved(read_package(ROOT / "docs/examples/footprint/contacts-basics"))
        design = base.design.with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": D(-50),
                        "min_y": D(-50),
                        "max_x": D(50),
                        "max_y": D(50),
                    }
                )
            ),
        )
        block = TextBlock(
            EntityId("text-block:1"), 0, D("0.6"), D("1"), D("0.15"), D(0), D("1.2")
        )
        style = FontStyle(
            "PLAINEDA_TASK179_TX1_003_STYLE",
            "Arial",
            D("1.25"),
            D("1.75"),
            83,
            bold=True,
        )
        both_selectors = Text(
            EntityId("text:domain-profile-precedence"),
            0,
            "TX1_003_PRECEDENCE",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
            block_number=1,
            font_style=style.name,
        )
        authored = replace(
            base,
            design=design,
            pins=(),
            padstacks=(),
            masters=(),
            text_blocks=(block,),
            texts=(both_selectors,),
            font_styles=(style,),
        )
        self.assertEqual(authored.texts[0].block_number, 1)
        self.assertEqual(authored.texts[0].font_style, style.name)

        authored_root = root / "authored-source"
        first_package = authored.write(authored_root, root / "authored-state")
        first = build(
            first_package,
            root / "generation-one.dra",
            root / "authored-state",
            runtime,
        )
        first_observation = observe(
            first.output, root / "independent-reopen-generation-one", runtime
        )
        extracted = read_native(first_observation, authored.id, authored.name).sources
        self.assertEqual(len(extracted.texts), 1)
        first_text = extracted.texts[0]
        self.assertEqual(first_text.value, "TX1_003_PRECEDENCE")
        self.assertEqual(first_text.font_style, style.name)
        self.assertIsNone(first_text.block)
        self.assertIsNone(first_text.block_number)
        observed_block = next(
            (item for item in extracted.text_blocks if item.index == block.index), None
        )
        self.assertEqual(observed_block, block)

        extracted_root = root / "generation-one-extracted-source"
        extracted.write(extracted_root, root / "generation-one-extracted-state")
        source_only_package = read_package(extracted_root)
        source_only = Sources.resolved(source_only_package)
        (text_row,) = tuple(
            table(item)
            for item in sequence(source_only_package.section("text").require("texts"))
        )
        self.assertEqual(text_row.get("font_style"), style.name)
        self.assertIsNone(text_row.get("text_block"))
        self.assertEqual(
            next(
                (item for item in source_only.text_blocks if item.index == block.index), None
            ),
            block,
        )
        parameter_blocks = tuple(
            table(item)
            for item in sequence(source_only_package.section("parameters").require("text_blocks"))
        )
        self.assertEqual(len(parameter_blocks), len(source_only.text_blocks))
        authored_block_row = next(
            (item for item in parameter_blocks if item.get("number") == block.index + 1), None
        )
        self.assertIsNotNone(authored_block_row)
        self.assertEqual(authored_block_row.get("height"), block.height)

        # Generation two uses only the canonical extracted TOML package and a
        # new state directory. The original authored and native inputs are retired.
        for name in (
            "authored-source",
            "authored-state",
            "generation-one.dra",
            "independent-reopen-generation-one",
            "generation-one-extracted-state",
        ):
            (root / name).rename(root / f"retired-{name}")
        second_root = root / "generation-two"
        second_root.mkdir()
        second = build(
            source_only_package,
            second_root / "generation-two.dra",
            second_root / "fresh-state",
            runtime,
        )
        second_observation = observe(
            second.output, second_root / "independent-reopen", runtime
        )
        rebuilt = read_native(second_observation, authored.id, authored.name).sources
        verify_sources(source_only, rebuilt)
        self.assertEqual(len(rebuilt.texts), 1)
        second_text = rebuilt.texts[0]
        self.assertEqual(second_text.value, "TX1_003_PRECEDENCE")
        self.assertEqual(second_text.font_style, style.name)
        self.assertIsNone(second_text.block)
        self.assertIsNone(second_text.block_number)
        self.assertEqual(rebuilt.text_blocks, source_only.text_blocks)

    def test_named_styles_reopen_extract_and_rebuild_with_effective_precedence(self):
        configured_root = os.environ.get("PLAINEDA_TASK132_EVIDENCE_ROOT")
        root = Path(configured_root) if configured_root else Path(tempfile.gettempdir())
        root = root / "font-styles" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Font Style evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)

        base = Sources.resolved(read_package(ROOT / "docs/examples/footprint/contacts-basics"))
        design = base.design.with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": D(-50),
                        "min_y": D(-50),
                        "max_x": D(50),
                        "max_y": D(50),
                    }
                )
            ),
        )
        block = TextBlock(
            EntityId("text-block:1"), 0, D("0.6"), D("1"), D("0.15"), D(0), D("1.2")
        )
        styles = (
            FontStyle(
                "PLAINEDA_TASK132_BOLD_UNDERLINE",
                "Arial",
                D("1.25"),
                D("1.75"),
                83,
                bold=True,
                underline=True,
            ),
            FontStyle(
                "PLAINEDA_TASK132_ITALIC",
                "Arial",
                D("2.25"),
                D("2.75"),
                67,
                italic=True,
            ),
        )
        block_text = Text(
            EntityId("text:block-only"),
            0,
            "BLOCK_ONLY",
            Point(D(0), D(-4)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
            block_number=1,
        )
        bold_text = Text(
            EntityId("text:bold-style"),
            1,
            "BOLD_UNDERLINE",
            Point(D(0), D(-2)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            None,
            font_style=styles[0].name,
        )
        italic_text = Text(
            EntityId("text:italic-style"),
            2,
            "ITALIC",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            None,
            font_style=styles[1].name,
        )
        authored = replace(
            base,
            design=design,
            pins=(),
            padstacks=(),
            masters=(),
            text_blocks=(block,),
            texts=(block_text, bold_text, italic_text),
            font_styles=styles,
        )
        first_package = authored.write(root / "authored", root / "state-authored")
        first = build(first_package, root / "first.dra", root / "state-authored", runtime)
        first_hash = hashlib.sha256(first.output.read_bytes()).hexdigest()

        # The product observer opens the saved DRA in a new Allegro process.
        first_observation = observe(first.output, root / "independent-reopen-first", runtime)
        extracted = read_native(first_observation, authored.id, authored.name).sources
        observed_styles = {item.name: item for item in extracted.font_styles}
        self.assertEqual(observed_styles[styles[0].name], styles[0])
        self.assertEqual(observed_styles[styles[1].name], styles[1])
        observed_texts = {item.value: item for item in extracted.texts}
        self.assertEqual(observed_texts["BOLD_UNDERLINE"].font_style, styles[0].name)
        self.assertEqual(observed_texts["ITALIC"].font_style, styles[1].name)
        self.assertEqual(observed_texts["BLOCK_ONLY"].block_number, 1)

        duplicate_name = r'''
(setq duplicateAttempt
 (errset
  (axlDBCreateTextStyle "PLAINEDA_TASK132_BOLD_UNDERLINE" "Arial"
   1.25 1.75 83 '(bold underline))
  nil))
(when (and duplicateAttempt (car duplicateAttempt)) (error "DUPLICATE_STYLE_NAME_ACCEPTED"))
'''
        runtime.run(
            root / "duplicate-name-refusal",
            duplicate_name,
            source=first.output,
            required=("axlDBCreateTextStyle",),
        )
        self.assertEqual(hashlib.sha256(first.output.read_bytes()).hexdigest(), first_hash)

        # This isolated API call is the causal both-selectors case. The output
        # is saved separately, so the product-built generation stays intact.
        both_refs = r'''
(setq orientation (make_axlTextOrientation ?textBlock "1"
 ?textStyle "PLAINEDA_TASK132_BOLD_UNDERLINE" ?rotation 0.0 ?mirrored nil ?justify "left"))
(setq result (axlDBCreateText "BOTH_STYLE_AND_BLOCK" (list 1 2) orientation
 "PACKAGE GEOMETRY/SILKSCREEN_TOP" nil))
(unless (and result (car result)) (error "BOTH_REFERENCE_TEXT_CREATION_FAILED"))
(unless (axlSaveDesign ?design "both_refs.dra" ?noMru t ?noConfirm t)
 (error "BOTH_REFERENCE_SAVE_FAILED"))
'''
        runtime.run(
            root / "both-reference-mutation",
            both_refs,
            source=first.output,
            required=("make_axlTextOrientation", "axlDBCreateText", "axlSaveDesign"),
        )
        self.assertEqual(hashlib.sha256(first.output.read_bytes()).hexdigest(), first_hash)
        paired_dra = root / "both-reference-mutation" / "both_refs.dra"
        paired_observation = observe(paired_dra, root / "independent-reopen-both", runtime)
        paired_sources = read_native(paired_observation, authored.id, authored.name).sources
        paired_text = next(
            item for item in paired_sources.texts if item.value == "BOTH_STYLE_AND_BLOCK"
        )
        self.assertEqual(paired_text.font_style, styles[0].name)
        self.assertIsNone(paired_text.block)
        self.assertEqual(paired_text.document().get("text_block"), None)

        # Remove the authored inputs and the first native generations from
        # their original paths before rebuilding from the extracted TOMLs.
        (root / "authored").rename(root / "retired-authored")
        (root / "state-authored").rename(root / "retired-state-authored")
        (root / "first.dra").rename(root / "retired-first.dra")
        (root / "both-reference-mutation").rename(root / "retired-both-reference-mutation")
        second_root = root / "generation-two"
        second_root.mkdir()
        second_package = paired_sources.write(second_root / "source", second_root / "state")
        second = build(second_package, second_root / "second.dra", second_root / "state", runtime)
        second_observation = observe(second.output, second_root / "independent-reopen", runtime)
        rebuilt = read_native(second_observation, paired_sources.id, paired_sources.name).sources
        verify_sources(paired_sources, rebuilt)
        rebuilt_texts = {item.value: item for item in rebuilt.texts}
        self.assertEqual(rebuilt_texts["BOTH_STYLE_AND_BLOCK"].font_style, styles[0].name)
        self.assertIsNone(rebuilt_texts["BOTH_STYLE_AND_BLOCK"].block)
        self.assertEqual(rebuilt_texts["BLOCK_ONLY"].block_number, 1)


if __name__ == "__main__":
    unittest.main()
