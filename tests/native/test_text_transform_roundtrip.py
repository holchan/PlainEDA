"""Verify authored standalone text transforms through native reopen and source-only G2."""

from __future__ import annotations

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read as read_sources
from plaineda.native.allegro.text import verify as verify_text
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeTextTransformRoundTripTests(unittest.TestCase):
    def test_position_rotation_and_mirror_survive_reopen_and_source_only_generation_two(self):
        configured_root = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        root_base = Path(configured_root) if configured_root else ROOT / ".plaineda/native-tests"
        root = root_base / "domain-profile" / str(uuid4())
        root.mkdir(parents=True)
        print(f"domain-profile text transform evidence: {root}", flush=True)

        runtime = Runtime.discover(timeout=180)
        units = Units("mm", 4)
        block = TextBlock(EntityId("block:domain-profile"), 0, D("0.5"), D(1), D("0.1"), D(0), D(1))
        authored_text = Text(
            EntityId("text:domain-profile"),
            0,
            "TX1_010_TRANSFORM",
            Point(D("12.3456"), D("-6.7890")),
            D("37.25"),
            True,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
        )
        base = sources(units)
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
        authored = replace(
            base,
            design=design,
            masters=(),
            padstacks=(),
            texts=(authored_text,),
            text_blocks=(block,),
        )

        first_package = authored.write(root / "authored-source", root / "authored-state")
        text_rows = first_package.section("text").require("texts")
        self.assertEqual(len(text_rows), 1)
        self.assertTrue(
            all(row.get("id") is None and row.get("index") is None for row in text_rows)
        )

        first = build(first_package, root / "generation-one.dra", root / "authored-state", runtime)
        first_observation = observe(first.output, root / "independent-reopen-one", runtime)
        extracted = read_sources(first_observation, authored.id, authored.name).sources
        self.assertEqual(len(extracted.texts), 1)
        first_text = extracted.texts[0]
        self.assertEqual(first_text.position, authored_text.position)
        self.assertEqual(first_text.rotation, authored_text.rotation)
        self.assertIs(first_text.mirrored, True)
        verify_text(authored.texts, authored.text_blocks, units, first_observation)

        # Rebuild exclusively from the source extracted from G1; no original TOML
        # package or native file is passed to the second generation.
        second_root = root / "source-only-generation-two"
        second_package = extracted.write(second_root / "source", second_root / "state")
        second_rows = second_package.section("text").require("texts")
        self.assertTrue(
            all(row.get("id") is None and row.get("index") is None for row in second_rows)
        )
        second = build(
            second_package, second_root / "generation-two.dra", second_root / "state", runtime
        )
        second_observation = observe(second.output, second_root / "independent-reopen", runtime)
        rebuilt = read_sources(second_observation, extracted.id, extracted.name).sources
        self.assertEqual(len(rebuilt.texts), 1)
        rebuilt_text = rebuilt.texts[0]
        self.assertEqual(rebuilt_text.position, authored_text.position)
        self.assertEqual(rebuilt_text.rotation, authored_text.rotation)
        self.assertIs(rebuilt_text.mirrored, True)
        verify_text(extracted.texts, extracted.text_blocks, units, second_observation)

        changed = (replace(rebuilt.texts[0], rotation=D("47.25")),)
        with self.assertRaises(PlainEDAError):
            verify_text(changed, rebuilt.text_blocks, units, second_observation)


if __name__ == "__main__":
    unittest.main()
