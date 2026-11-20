"""Reopen and rebuild standalone and pin text at native text-block boundaries."""

import os
import sys
import unittest
from collections import Counter
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import canonical_json
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.package import read as read_package
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import angle
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read as read_native


def text_facts(values, blocks):
    """Compare text as a multiset of public facts, not transient reader IDs."""
    numbers = {block.id: block.index + 1 for block in blocks}
    facts = []
    for item in values:
        document = (
            item.document().without("id", "index").with_field("rotation", angle(item.rotation))
        )
        if item.font_style is None:
            number = item.block_number if item.block_number is not None else numbers.get(item.block)
            if number is None:
                raise AssertionError("A numeric Text Block reference was not observed.")
            document = document.with_field("text_block", number)
        facts.append(canonical_json(document))
    return Counter(facts)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeTextBlockBoundaryTests(unittest.TestCase):
    def test_blocks_1_64_65_127_128_and_pins_survive_two_generations(self):
        root = ROOT / ".plaineda/native-tests/text-block-boundaries" / str(uuid4())
        print(f"Text-block source-isolation evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)
        base = Sources.resolved(read_package(ROOT / "docs/examples/footprint/contacts-basics"))
        selected = (1, 64, 65, 127, 128)
        blocks = tuple(
            TextBlock(
                EntityId(f"block:{number}"),
                number - 1,
                D("0.5"),
                D(1),
                D("0.1"),
                D(0),
                D(1),
                f"BLOCK_{number}" if number in selected else "",
            )
            for number in range(1, 129)
        )
        texts = tuple(
            Text(
                EntityId(f"text:{number}"),
                index,
                f"B{number}",
                Point(D(-4), D(-4 + index * 2)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                blocks[number - 1].id,
            )
            for index, number in enumerate(selected)
        )
        first_pin = replace(base.pins[1], presentation=replace(base.pins[1].presentation, block=64))
        second_pin = replace(
            base.pins[2], presentation=replace(base.pins[2].presentation, block=65)
        )
        third_pin = replace(
            base.pins[1],
            id=EntityId("pin:3"),
            index=3,
            number="3",
            position=Point(D(4), D(-4)),
            presentation=replace(base.pins[1].presentation, block=128),
        )
        source = replace(
            base,
            text_blocks=blocks,
            texts=texts,
            pins=(base.pins[0], first_pin, second_pin, third_pin),
        )
        first_package = source.write(root / "source-1", root / "state-1")
        first = build(first_package, root / "first.dra", root / "state-1", runtime)
        first_observation = observe(first.output, root / "reopened-1", runtime)
        first_source = read_native(first_observation, source.id, source.name).sources
        canonical_blocks = tuple(
            replace(block, id=EntityId(f"text-block:{block.index + 1}")) for block in blocks
        )
        canonical_ids = {
            block.id: canonical.id
            for block, canonical in zip(blocks, canonical_blocks, strict=True)
        }
        canonical_texts = tuple(
            replace(
                item,
                block=canonical_ids[item.block],
                block_number=next(block.index + 1 for block in blocks if block.id == item.block),
            )
            for item in texts
        )
        self.assertEqual(first_source.text_blocks, canonical_blocks)
        self.assertEqual(
            text_facts(first_source.texts, first_source.text_blocks),
            text_facts(canonical_texts, canonical_blocks),
        )
        self.assertEqual(
            {pin.number: pin.presentation.block for pin in first_source.pins if pin.number},
            {"1": 64, "2": 65, "3": 128},
        )

        limit_probe = """
(unless (equal (axlDBGetTextBlockCount) 128) (error "BLOCK_COUNT_MISMATCH"))
(setq attempt (errset (axlDBTextBlockCreate 0 ?width 1.0 ?height 1.0
 ?lineSpace 1.0 ?charSpace 0.0 ?photoWidth 0.0) nil))
(when (and attempt (car attempt)) (error "BLOCK_129_UNEXPECTEDLY_CREATED"))
(setq orientation (make_axlTextOrientation ?textBlock "129" ?rotation 0.0
 ?mirrored nil ?justify "left"))
(setq textAttempt (errset (axlDBCreateText "B129" (list 0 0) orientation
 "PACKAGE GEOMETRY/SILKSCREEN_TOP" nil) nil))
(when (and textAttempt (car textAttempt)) (error "BLOCK_129_TEXT_UNEXPECTEDLY_CREATED"))
"""
        runtime.run(
            root / "beyond-limit",
            limit_probe,
            source=first.output,
            required=(
                "axlDBGetTextBlockCount",
                "axlDBTextBlockCreate",
                "make_axlTextOrientation",
                "axlDBCreateText",
            ),
        )

        # Preserve the first generation while removing its original paths from
        # the second build's source and runtime state.
        for name in ("source-1", "state-1", "first.dra", "reopened-1", "beyond-limit"):
            (root / name).rename(root / ("retired-" + name))
        second_root = root / "generation-2"
        second_root.mkdir()
        second_package = first_source.write(second_root / "source", second_root / "state")
        second = build(second_package, second_root / "second.dra", second_root / "state", runtime)
        second_observation = observe(second.output, second_root / "reopened", runtime)
        second_source = read_native(second_observation, first_source.id, first_source.name).sources
        self.assertEqual(verify(first_source, second_source), ())
        self.assertEqual(
            {pin.number: pin.presentation.block for pin in second_source.pins if pin.number},
            {"1": 64, "2": 65, "3": 128},
        )


if __name__ == "__main__":
    unittest.main()
