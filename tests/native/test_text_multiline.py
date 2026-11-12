"""Characterize extraction of native multiline text as independent occurrences."""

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
sys.path.insert(0, str(ROOT / 'src'))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId
from plaineda.footprint.package import read as read_package
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.identities import entity_identity
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import byte_string
from plaineda.native.allegro.source_comparator import verify as verify_sources
from plaineda.native.allegro.source_reader import read as read_native


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeTextMultilineTests(unittest.TestCase):
    def test_multiline_dbids_extract_as_independent_source_only_texts(self):
        evidence_base = Path(
            os.environ.get("PLAINEDA_TASK179_TEXT_EVIDENCE_ROOT", tempfile.gettempdir())
        )
        root = evidence_base / "task179-text-multiline" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 multiline evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)

        base = Sources.resolved(read_package(ROOT / "docs/examples/footprint/contacts-basics"))
        design = base.design.with_field(
            "extents",
            table(
                freeze(
                    {"min_x": D(-50), "min_y": D(-50), "max_x": D(50), "max_y": D(50)}
                )
            ),
        )
        block = TextBlock(
            EntityId("text-block:1"), 0, D("0.6"), D("1"), D("0.15"), D(0), D("1.2")
        )
        authored = replace(
            base,
            design=design,
            pins=(),
            padstacks=(),
            masters=(),
            text_blocks=(block,),
            texts=(),
            font_styles=(),
        )
        authored_package = authored.write(root / "authored-source", root / "authored-state")
        seed = build(authored_package, root / "seed.dra", root / "authored-state", runtime)
        seed_hash = hashlib.sha256(seed.output.read_bytes()).hexdigest()

        create_multiline = f"""
(setq pedaTextOrientation
 (make_axlTextOrientation ?textBlock "1" ?rotation 0.0 ?mirrored nil ?justify "left"))
(setq pedaMultilineResult
 (axlDBCreateText {byte_string(b"TASK179_LINE_A\nTASK179_LINE_B")}
  (list 0 0) pedaTextOrientation "PACKAGE GEOMETRY/SILKSCREEN_TOP" nil))
(unless (and pedaMultilineResult
             (equal (length (car pedaMultilineResult)) 2))
 (error "MULTILINE_DID_NOT_CREATE_TWO_TEXT_OBJECTS"))
(unless (axlSaveDesign ?design "multiline.dra" ?noMru t ?noConfirm t)
 (error "MULTILINE_SAVE_FAILED"))
"""
        runtime.run(
            root / "native-multiline-create",
            create_multiline,
            source=seed.output,
            required=("make_axlTextOrientation", "axlDBCreateText", "axlSaveDesign"),
        )
        self.assertEqual(
            hashlib.sha256(seed.output.read_bytes()).hexdigest(), seed_hash
        )

        multiline_dra = root / "native-multiline-create" / "multiline.dra"
        reopened = observe(multiline_dra, root / "independent-reopen-g1", runtime)
        native_texts = related(reopened.object(reopened.root).attributes.get("text"), reopened)
        self.assertEqual(len(native_texts), 2)
        self.assertEqual(len({item.locator for item in native_texts}), 2)
        self.assertTrue(all(not entity_identity(item) for item in native_texts))
        self.assertTrue(all(item.properties is None for item in native_texts))

        extracted = read_native(reopened, authored.id, authored.name).sources
        self.assertEqual(
            {item.value for item in extracted.texts},
            {"TASK179_LINE_A", "TASK179_LINE_B"},
        )
        self.assertEqual(len(extracted.texts), 2)
        self.assertEqual(len({item.position for item in extracted.texts}), 2)

        canonical = extracted.write(root / "extracted-source", root / "extracted-state")
        text_rows = table(canonical.section("text")).require("texts")
        self.assertEqual(len(text_rows), 2)
        self.assertTrue(all(table(row).get("id") is None for row in text_rows))
        self.assertTrue(all(table(row).get("index") is None for row in text_rows))

        # Retire the original authoring package and native inputs before G2.
        retired = root / "retired-generation-one-inputs"
        retired.mkdir()
        for path in (
            root / "authored-source",
            root / "authored-state",
            seed.output,
            multiline_dra,
        ):
            path.rename(retired / path.name)

        generation_two_root = root / "generation-two"
        generation_two_root.mkdir()
        second_state = generation_two_root / "state"
        second_package = extracted.write(generation_two_root / "source", second_state)
        second = build(
            second_package,
            generation_two_root / "second.dra",
            second_state,
            runtime,
        )
        reopened_two = observe(
            second.output, generation_two_root / "independent-reopen", runtime
        )
        rebuilt = read_native(reopened_two, extracted.id, extracted.name).sources
        verify_sources(extracted, rebuilt)
        second_texts = related(
            reopened_two.object(reopened_two.root).attributes.get("text"), reopened_two
        )
        self.assertEqual(len(second_texts), 2)
        self.assertTrue(all(not entity_identity(item) for item in second_texts))
        self.assertTrue(all(item.properties is None for item in second_texts))

        changed = replace(
            extracted,
            texts=(replace(extracted.texts[0], value="TASK179_CHANGED"), *extracted.texts[1:]),
        )
        with self.assertRaises(PlainEDAError):
            verify_sources(changed, rebuilt)


if __name__ == "__main__":
    unittest.main()



