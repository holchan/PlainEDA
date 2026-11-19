"""Standalone Text properties use native ownership and semantic source selectors."""

from __future__ import annotations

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
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text, TextReference
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify as verify_sources
from plaineda.native.allegro.source_reader import read as read_native


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeTextPropertyOwnershipTests(unittest.TestCase):
    def test_text_property_survives_reopen_extraction_and_source_only_generation_two(self):
        evidence_base = Path(
            os.environ.get("PLAINEDA_TASK179_TEXT_EVIDENCE_ROOT", tempfile.gettempdir())
        )
        root = evidence_base / "task179-text-property-ownership" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 Text property evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)

        base = Sources.resolved(read_package(ROOT / "docs/examples/footprint/contacts-basics"))
        design = base.design.with_field(
            "extents",
            table(freeze({"min_x": D(-50), "min_y": D(-50), "max_x": D(50), "max_y": D(50)})),
        )
        block = TextBlock(
            EntityId("text-block:1"), 0, D("0.6"), D("1"), D("0.15"), D(0), D("1.2")
        )
        authored_text = Text(
            EntityId("text:task179-property-note"),
            0,
            "TASK179_TEXT_PROPERTY_OWNER",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
            block_number=1,
        )
        definition = Definition("TASK179_TEXT_TAG", "STRING", ("texts",), False, "", None, None)
        authored = replace(
            base,
            design=design,
            pins=(),
            padstacks=(),
            masters=(),
            texts=(authored_text,),
            text_blocks=(block,),
            definitions=(*base.definitions, definition),
            assignments=(Assignment(authored_text.id.value, definition.name, "kept"),),
        )
        source_g1 = root / "source-g1"
        package = authored.write(source_g1, root / "state-g1")
        source_assignment = table(sequence(package.section("properties").require("assignments"))[0])
        self.assertEqual(
            TextReference.from_document(source_assignment.require("target")).facts,
            TextReference.for_text(authored_text, {block.id: 1}).facts,
        )

        first = build(package, root / "first.dra", root / "state-g1", runtime)
        reopened = observe(first.output, root / "independent-reopen-g1", runtime)
        native_texts = related(reopened.object(reopened.root).attributes.get("text"), reopened)
        matching = [
            item for item in native_texts if item.attributes.get("text") == authored_text.value
        ]
        self.assertEqual(len(matching), 1)
        native_owner = reopened.object(matching[0].locator)
        self.assertIsInstance(native_owner.properties, tuple)
        assert isinstance(native_owner.properties, tuple)
        self.assertIn((definition.name, "kept"), native_owner.properties)
        owner_properties = {
            item[0]: item[1]
            for item in native_owner.properties
            if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str)
        }
        self.assertNotIn("PLAINEDA_ENTITY_ID", owner_properties)
        extracted = read_native(reopened, authored.id, authored.name).sources
        extracted_assignment = next(
            item for item in extracted.assignments if item.property == definition.name
        )
        self.assertTrue(extracted_assignment.target.startswith("text-selector:"))
        self.assertEqual(extracted_assignment.value, "kept")
        self.assertEqual(
            tuple(item.value for item in extracted.texts), (authored_text.value,)
        )
        self.assertEqual(
            tuple(item.id.value for item in extracted.texts), ("text:runtime:0",)
        )

        extracted_package_root = root / "extracted-source"
        extracted_package = extracted.write(extracted_package_root, root / "extracted-state")
        extracted_text_row = table(sequence(extracted_package.section("text").require("texts"))[0])
        self.assertIsNone(extracted_text_row.get("id"))
        self.assertIsNone(extracted_text_row.get("index"))

        retired = root / "retired-generation-one"
        retired.mkdir()
        for path in (source_g1, root / "state-g1", first.output):
            path.rename(retired / path.name)

        second_root = root / "generation-two"
        second_root.mkdir()
        second_package = extracted.write(second_root / "source", second_root / "state")
        second = build(second_package, second_root / "second.dra", second_root / "state", runtime)
        reopened_two = observe(second.output, second_root / "independent-reopen", runtime)
        rebuilt = read_native(reopened_two, extracted.id, extracted.name).sources
        verify_sources(extracted, rebuilt)
        second_assignment = next(
            item for item in rebuilt.assignments if item.property == definition.name
        )
        self.assertEqual(second_assignment.value, "kept")
        self.assertTrue(second_assignment.target.startswith("text-selector:"))


if __name__ == "__main__":
    unittest.main()
