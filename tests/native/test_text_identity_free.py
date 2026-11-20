"""Verify duplicate standalone text after an independent Allegro reopen."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.native.allegro.identities import entity_identity

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.metadata import read as read_metadata
from plaineda.native.allegro.observation import Fields, Foreign, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read as read_sources
from plaineda.native.allegro.text import verify
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeTextIdentityFreeTests(unittest.TestCase):
    def test_duplicate_text_survives_reopen_without_matching_native_ids(self):
        configured_root = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        root_base = Path(configured_root) if configured_root else ROOT / ".plaineda/native-tests"
        root = root_base / "text-identity-free" / str(uuid4())
        print(f"Text identity-free evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        units = Units("mm", 4)
        block = TextBlock(EntityId("block:notes"), 0, D("0.5"), D(1), D("0.1"), D(0), D(1))
        for count in (2, 3):
            with self.subTest(count=count):
                texts = tuple(
                    Text(
                        EntityId(f"text:source-{index}"),
                        index,
                        "DUP",
                        Point(D(0), D(0)),
                        D(0),
                        False,
                        "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                        block.id,
                    )
                    for index in range(count)
                )
                source = replace(
                    sources(units),
                    masters=(),
                    padstacks=(),
                    texts=texts,
                    text_blocks=(block,),
                )
                state = root / f"state-{count}"
                package = source.write(root / f"source-{count}", state)
                source_rows = package.section("text").require("texts")
                self.assertTrue(
                    all(row.get("id") is None and row.get("index") is None for row in source_rows)
                )
                result = build(package, root / f"case-{count}.dra", state, runtime)
                observed = observe(result.output, root / f"reopened-{count}", runtime)
                native_root = observed.object(observed.root)
                native_texts = related(native_root.attributes.get("text"), observed)
                self.assertEqual(len(native_texts), count)
                self.assertEqual(len({item.locator for item in native_texts}), count)
                self.assertTrue(all(not entity_identity(item) for item in native_texts))
                # Allegro 25.1 does not expose a Text owner in the property
                # dictionary API; the supported native profile has no local
                # user property attached to standalone Text objects.
                self.assertTrue(all(item.properties is None for item in native_texts))
                # Standalone text needs no private metadata frame when it has no relations.
                frame = read_metadata(observed)
                self.assertIsNone(frame)

                # Simulate another process's handles and omit private properties;
                # the presentation comparator receives only native text facts.
                witnesses = tuple(
                    replace(item, locator=f"witness:text-{index}", properties=None)
                    for index, item in enumerate(reversed(native_texts))
                )
                fields = dict(native_root.attributes.entries)
                fields["text"] = tuple(Foreign(item.locator) for item in witnesses)
                root_copy = replace(native_root, attributes=Fields(tuple(sorted(fields.items()))))
                unkeyed = replace(observed, objects=(root_copy, *witnesses))
                verify(texts, (block,), units, unkeyed)
                with self.assertRaises(PlainEDAError):
                    verify(texts[:-1], (block,), units, unkeyed)

                # The extracted source package alone must reconstruct the duplicate set.
                extracted = read_sources(observed, package.id, package.name).sources
                self.assertEqual(len(extracted.texts), count)
                self.assertEqual(extracted.assignments, ())
                source_only = extracted.write(root / f"source-only-{count}", state)
                rows = source_only.section("text").require("texts")
                self.assertTrue(
                    all(row.get("id") is None and row.get("index") is None for row in rows)
                )
                second = build(source_only, root / f"source-only-{count}.dra", state, runtime)
                second_observed = observe(
                    second.output, root / f"source-only-reopened-{count}", runtime
                )
                second_root = second_observed.object(second_observed.root)
                second_texts = related(second_root.attributes.get("text"), second_observed)
                self.assertEqual(len(second_texts), count)
                self.assertTrue(all(not entity_identity(item) for item in second_texts))
                self.assertTrue(all(item.properties is None for item in second_texts))
                second_frame = read_metadata(second_observed)
                self.assertIsNone(second_frame)
                verify(extracted.texts, extracted.text_blocks, units, second_observed)
                changed = (replace(extracted.texts[0], value="CHANGED"), *extracted.texts[1:])
                with self.assertRaises(PlainEDAError):
                    verify(changed, extracted.text_blocks, units, second_observed)
                with self.assertRaises(PlainEDAError):
                    verify(extracted.texts[:-1], extracted.text_blocks, units, second_observed)


if __name__ == "__main__":
    unittest.main()
