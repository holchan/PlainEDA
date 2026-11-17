"""Prove source-only persistence of standalone Text owned by the DRA symbol.

Cadence persists this relation through the DRA root's ``text`` collection; the
Text object's ``parent`` field is nil. The source model represents this as the
package-level Text collection, not as an invented per-Text owner field.
"""

from __future__ import annotations

import hashlib
import json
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

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Fields, Foreign, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify as verify_sources
from plaineda.native.allegro.source_reader import read as read_native
from plaineda.native.allegro.text import verify as verify_text
from tests.fixtures.pad_masters import sources

MARKER = "TASK179_ATTACHED_TEXT_OWNER"


def _seed_sources(units: Units) -> Sources:
    base = sources(units)
    # Match the ±50 bounds used by passing native Text fixtures so the probe's
    # attachment question is not confounded by text crossing the DRA extents.
    extents = table(
        freeze({"min_x": D(-50), "min_y": D(-50), "max_x": D(50), "max_y": D(50)})
    )
    return replace(
        base,
        design=base.design.with_field("extents", extents),
        masters=(),
        padstacks=(),
        pins=(),
        vias=(),
        artworks=(),
        texts=(),
        text_blocks=(),
        font_styles=(),
        definitions=(),
        assignments=(),
    )


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeFootprintAttachedTextProbeTests(unittest.TestCase):
    def test_symbol_owned_text_survives_source_only_generation_two(self):
        evidence_base = Path(
            os.environ.get("PLAINEDA_TASK179_TEXT_EVIDENCE_ROOT", tempfile.gettempdir())
        )
        root = evidence_base / "task179-attached-text-probe" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 attached Text evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)
        units = Units("mm", 4)
        package = _seed_sources(units).write(root / "seed-source", root / "seed-state")
        seed = build(package, root / "seed.dra", root / "seed-state", runtime)
        seed_hash = hashlib.sha256(seed.output.read_bytes()).hexdigest()

        # Cadence's SKILL reference documents the optional final o_attach
        # argument and an example attaching text to a symbol definition.
        # axlDBGetDesign supplies the DRA's current symbol owner here.
        code = rf'''
(setq task179TextOwner (axlDBGetDesign))
(unless task179TextOwner (error "TASK179_TEXT_SYMBOL_OWNER_MISSING"))
(setq task179TextOrientation
 (make_axlTextOrientation ?textBlock "1" ?rotation 0.0 ?mirrored nil ?justify "left"))
(setq task179TextResult
 (axlDBCreateText "{MARKER}" (list 0 0) task179TextOrientation
  "PACKAGE GEOMETRY/SILKSCREEN_TOP" task179TextOwner))
(unless (and task179TextResult (car task179TextResult))
 (error "TASK179_ATTACHED_TEXT_CREATE_FAILED"))
(unless (axlSaveDesign ?design "attached.dra" ?noMru t ?noConfirm t)
 (error "TASK179_ATTACHED_TEXT_SAVE_FAILED"))
'''
        runtime.run(
            root / "attach-native-text",
            code,
            source=seed.output,
            required=("axlDBCreateText", "make_axlTextOrientation", "axlSaveDesign"),
        )
        attached = root / "attach-native-text" / "attached.dra"
        self.assertEqual(hashlib.sha256(seed.output.read_bytes()).hexdigest(), seed_hash)

        reopened = observe(attached, root / "independent-reopen-g1", runtime)
        native_texts = related(reopened.object(reopened.root).attributes.get("text"), reopened)
        matching = [item for item in native_texts if item.attributes.get("text") == MARKER]
        self.assertEqual(len(matching), 1)
        self.assertEqual(
            reopened.object(reopened.root).attributes.get("text"),
            (Foreign(matching[0].locator),),
        )

        extracted = read_native(reopened, package.id, package.name).sources
        self.assertEqual(len(extracted.texts), 1)
        self.assertEqual(extracted.texts[0].value, MARKER)
        self.assertEqual(extracted.assignments, ())
        canonical = extracted.write(root / "extracted-source", root / "extracted-state")
        rows = table(canonical.section("text")).require("texts")
        self.assertEqual(len(rows), 1)
        self.assertIsNone(table(rows[0]).get("id"))
        self.assertIsNone(table(rows[0]).get("index"))

        # Generation two is constructed from extracted sources only.
        second_root = root / "source-only-generation-two"
        second_root.mkdir()
        second_package = extracted.write(second_root / "source", second_root / "state")
        second = build(
            second_package,
            second_root / "generation-two.dra",
            second_root / "state",
            runtime,
        )
        second_observation = observe(second.output, second_root / "independent-reopen", runtime)
        second_native_texts = related(
            second_observation.object(second_observation.root).attributes.get("text"),
            second_observation,
        )
        second_matching = [
            item for item in second_native_texts if item.attributes.get("text") == MARKER
        ]
        self.assertEqual(len(second_matching), 1)
        self.assertEqual(
            second_observation.object(second_observation.root).attributes.get("text"),
            (Foreign(second_matching[0].locator),),
        )
        rebuilt = read_native(second_observation, extracted.id, extracted.name).sources
        verify_sources(extracted, rebuilt)
        verify_text(extracted.texts, extracted.text_blocks, units, second_observation)

        changed = (replace(extracted.texts[0], value=MARKER + "_CHANGED"),)
        with self.assertRaises(PlainEDAError):
            verify_text(changed, extracted.text_blocks, units, second_observation)
        with self.assertRaises(PlainEDAError):
            verify_text((), extracted.text_blocks, units, second_observation)

        # A same-content Text outside the root's ownership collection cannot
        # satisfy the source relationship.
        root_object = second_observation.object(second_observation.root)
        fields = dict(root_object.attributes.entries)
        fields["text"] = ()
        unlinked_root = replace(root_object, attributes=Fields(tuple(sorted(fields.items()))))
        unlinked = replace(
            second_observation,
            objects=tuple(
                unlinked_root if item.locator == second_observation.root else item
                for item in second_observation.objects
            ),
        )
        with self.assertRaises(PlainEDAError):
            verify_text(extracted.texts, extracted.text_blocks, units, unlinked)

        result = {
            "schema": "plaineda/task179-attached-text-probe/1",
            "profile": "Allegro 25.1 S010",
            "attachment_api": "axlDBCreateText optional o_attach argument",
            "owner_relation": "reopened root.text collection contains exactly one marker Text",
            "text_parent_field": matching[0].attributes.get("parent"),
            "generation_one_independent_reopen": True,
            "generation_two_source_only_rebuild": True,
            "generation_two_independent_reopen": True,
            "canonical_source_has_no_text_id_or_index": True,
            "semantic_and_owner_negatives_rejected": True,
            "native_sha256": hashlib.sha256(attached.read_bytes()).hexdigest(),
            "native_result": str(attached),
            "scope": (
                "Root-symbol-owned standalone Text only; no property-local Text ownership claim."
            ),
        }
        (root / "result.json").write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8"
        )
        print("TASK179_ATTACHED_TEXT_RESULT=" + json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    unittest.main()
