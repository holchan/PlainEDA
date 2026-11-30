"""Shared source sets retain identities and have one validated publication boundary."""

import hashlib
import shutil
import sys
import unittest
from copy import deepcopy
from dataclasses import fields, is_dataclass, replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.commands.recover import pending
from plaineda.commands.recover import review as review_recovery
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.recovery import Journal
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints as FootprintConstraints
from plaineda.footprint.constraints import Definition as ConstraintDefinition
from plaineda.footprint.constraints import Value as ConstraintValue
from plaineda.footprint.contacts import Padstack, PadstackRef, Pin, Via, pin_source_reference
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.package import Asset, read
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.step import Model, Step
from plaineda.footprint.technology import PhysicalLayer, Technology
from plaineda.footprint.text import Text, TextReference
from plaineda.native.allegro import inspection
from plaineda.native.allegro.build import plan as native_build_plan
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.source_comparator import artwork as compare_artwork
from plaineda.native.allegro.source_comparator import verify as verify_sources
from plaineda.native.allegro.source_reader import _reject_unmodeled_text_constraints
from tests.support import temporary_directory


class SourceSetTests(unittest.TestCase):
    def test_required_profile_survives_source_writes_and_relocation(self):
        with temporary_directory() as root:
            authored = root / "authored"
            shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", authored)
            manifest = authored / "footprint.toml"
            document = load(manifest)
            manifest.write_text(
                dumps(
                    document.with_field(
                        "requires",
                        table(document.require("requires")).with_field(
                            "allegro_profile", "25.1-2025-s011"
                        ),
                    )
                ),
                encoding="utf-8",
            )
            original = read(authored)
            resolved = Sources.resolved(original)
            self.assertEqual(resolved.allegro_profile, "25.1-2025-s011")
            self.assertNotEqual(
                resolved,
                Sources.resolved(read(ROOT / "docs/examples/footprint/contacts-basics")),
            )
            resolved.write(root / "published", root / "state")
            shutil.move(root / "published", root / "relocated")
            shutil.rmtree(authored)
            relocated = read(root / "relocated")
            rewritten = Sources.resolved(relocated).write(root / "rewritten", root / "state")
            for footprint in (original, relocated, rewritten):
                self.assertEqual(
                    table(footprint.manifest.require("requires")).require("allegro_profile"),
                    "25.1-2025-s011",
                )
                with self.assertRaises(PlainEDAError) as caught:
                    native_build_plan(footprint)
                self.assertEqual(caught.exception.diagnostic.code, "PROFILE_NOT_FOUND")
                self.assertEqual(caught.exception.diagnostic.location, "25.1-2025-s011")

    def test_new_and_supported_sources_keep_current_profile(self):
        with temporary_directory() as root:
            empty = Sources.empty(EntityId("new"), "New", Units("mm", 4))
            control = Sources.resolved(read(ROOT / "docs/examples/footprint/contacts-basics"))
            for name, sources in (("empty", empty), ("control", control)):
                output = sources.write(root / name, root / "state")
                self.assertEqual(
                    table(output.manifest.require("requires")).require("allegro_profile"),
                    "25.1-2025-s010",
                )
                if name == "control":
                    self.assertTrue(native_build_plan(output))

    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.footprint = read(ROOT / "docs/examples/footprint/contacts-basics")
        artwork = Artwork(
            "artwork:authored",
            self.footprint.units,
            (
                Entity(
                    EntityId("art:authored"),
                    Kind.LINE,
                    "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                    Curve((Line(Point(D(0), D(0)), Point(D(1), D(1))),)),
                ),
            ),
        )
        self.footprint = replace(self.footprint, artworks=((self.root / "artwork.toml", artwork),))
        item = self.footprint
        self.sources = Sources(
            item.id,
            item.name,
            item.section("design"),
            Technology.read(item.section("technology")),
            tuple(Padstack.read(section.document) for section in item.padstacks),
            Pin.read_all(item.section("pins")),
            Text.read_all(item.section("text")),
            tuple(art for _, art in item.artworks),
            Settings.read(item.section("parameters")),
            TextBlock.read_all(item.section("parameters")),
            Definition.read_all(item.section("properties")),
            Assignment.read_all(item.section("properties")),
        )

    def test_readable_sources_preserve_identity_semantics_and_have_no_native_input(self):
        output = self.sources.write(self.root / "sources", self.root / "state")
        self.assertEqual(output.id, self.footprint.id)
        self.assertEqual(output.name, self.footprint.name)
        self.assertEqual(output.semantic_state, self.footprint.semantic_state)
        contact_rows = sequence(output.section("pins").require("pins"))
        self.assertTrue(contact_rows)
        self.assertTrue(
            all(not {"id", "index"}.intersection(dict(table(row).entries)) for row in contact_rows)
        )
        for row in sequence(output.section("pins").get("vias", ())):
            self.assertFalse({"id", "index"}.intersection(dict(table(row).entries)))
        self.assertTrue(all(path.is_relative_to(output.root) for path, _ in output.inputs))
        self.assertEqual({path.suffix for path, _ in output.inputs if path.is_file()}, {".toml"})
        # Repeated serialization is semantically stable, including document IDs.
        second = self.sources.write(self.root / "second", self.root / "state")
        self.assertEqual(output.semantic_state, second.semantic_state)
        self.assertEqual(
            tuple(art.id for _, art in output.artworks), tuple(art.id for _, art in second.artworks)
        )

    def test_selector_free_text_survives_canonical_source_validation(self):
        no_style = Text(
            EntityId("text:no-style"),
            0,
            "Default",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            None,
        )
        authored = replace(self.sources, texts=(no_style,), font_styles=())

        output = authored.write(self.root / "no-style-source", self.root / "no-style-state")
        text_document = output.section("text")
        row = table(sequence(text_document.require("texts"))[0])

        self.assertIsNone(row.get("text_block"))
        self.assertIsNone(row.get("font_style"))
        self.assertIsNone(row.get("id"))
        self.assertIsNone(row.get("index"))
        self.assertEqual(
            (Text.read_all(text_document)[0].block, Text.read_all(text_document)[0].font_style),
            (None, None),
        )

    def test_multiline_native_occurrences_remain_separate_source_lines(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(1))
        lines = tuple(
            Text(
                EntityId(f"legacy-text:{index}"),
                index,
                value,
                Point(D(0), D(index)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                block.id,
                block_number=1,
            )
            for index, value in enumerate(("LINE_A", "LINE_B"))
        )
        authored = replace(
            self.sources,
            texts=lines,
            text_blocks=(block,),
            font_styles=(),
        )

        generation_one = authored.write(
            self.root / "multiline-generation-one", self.root / "multiline-state-one"
        )
        rows = tuple(
            table(row) for row in sequence(generation_one.section("text").require("texts"))
        )
        self.assertCountEqual([row.require("value") for row in rows], ["LINE_A", "LINE_B"])
        self.assertTrue(all("\n" not in row.require("value") for row in rows))
        self.assertTrue(all(row.get("id") is None and row.get("index") is None for row in rows))

        generation_two = Sources.resolved(read(generation_one.root)).write(
            self.root / "multiline-generation-two", self.root / "multiline-state-two"
        )
        self.assertEqual(generation_one.semantic_state, generation_two.semantic_state)

    def test_duplicate_mechanical_pins_remain_a_multiset_without_occurrence_ids(self):
        mechanical = next(pin for pin in self.sources.pins if pin.kind == "MECHANICAL")
        duplicate = replace(mechanical, id=EntityId("pin:legacy-duplicate"), index=99)
        source = replace(self.sources, pins=(*self.sources.pins, duplicate))
        output = source.write(self.root / "duplicates", self.root / "state")
        rows = tuple(table(row) for row in sequence(output.section("pins").require("pins")))
        matching = tuple(row for row in rows if row.get("kind") == "MECHANICAL")
        self.assertEqual(len(matching), 2)
        self.assertTrue(
            all(not {"id", "index"}.intersection(dict(row.entries)) for row in matching)
        )
        self.assertEqual(len(output.semantic_state.require("pins").require("pins")), len(rows))

    def test_identical_mechanical_pin_owner_reference_is_refused(self):
        mechanical = next(pin for pin in self.sources.pins if pin.kind == "MECHANICAL")
        duplicate = replace(mechanical, id=EntityId("pin:duplicate"))
        definition = Definition("MECHANICAL_TAG", "STRING", ("pins",), False, "", None, None)
        ambiguous = replace(
            self.sources,
            pins=(*self.sources.pins, duplicate),
            definitions=(definition,),
            assignments=(Assignment(mechanical.id.value, "MECHANICAL_TAG", "selected"),),
        )
        self.assertIn("pin:facts:", pin_source_reference(mechanical))
        with self.assertRaisesRegex(PlainEDAError, "uniquely"):
            ambiguous.documents()

    def test_extracted_source_history_is_independent_from_transaction_artifact_retention(self):
        for keep in (False, True):
            with self.subTest(keep=keep):
                destination = self.root / f"extracted-{keep}"
                state = self.root / f"state-{keep}"
                original = self.sources.write_extracted(destination, state)
                original_digest = content_digest(destination)
                updated_sources = replace(self.sources, name=self.sources.name + " revised")
                updated = updated_sources.write_extracted(destination, state, keep_previous=keep)
                self.assertEqual(updated.name, self.sources.name + " revised")
                self.assertNotEqual(content_digest(destination), original_digest)
                journals = [
                    Journal.load(state, path.name) for path in (state / "transactions").iterdir()
                ]
                replacement = next(
                    journal
                    for journal in journals
                    if journal.destination == destination.absolute()
                    and journal.initial == original_digest
                )
                self.assertIn(replacement.identity, pending(state, all_history=True))
                recovery = review_recovery(state, replacement.identity, False)
                member = table(sequence(recovery.require("members"))[0])
                self.assertEqual(member.require("previous"), str(replacement.previous))
                if keep:
                    self.assertEqual(content_digest(replacement.previous), original_digest)
                    self.assertEqual(
                        read(replacement.previous).semantic_state, original.semantic_state
                    )
                else:
                    self.assertEqual(content_digest(replacement.previous), "absent")

    def test_text_identity_is_omitted_and_relationship_uses_complete_native_facts(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(1))
        item = Text(
            EntityId("text:reference"),
            0,
            "REF*",
            Point(D(0), D(0)),
            D(0),
            False,
            "REF DES/ASSEMBLY_TOP",
            block.id,
            block_number=1,
        )
        synthetic = replace(item, id=EntityId("text:550e8400-e29b-41d4-a716-446655440000"))
        value = replace(self.sources, texts=(synthetic,), text_blocks=(block,))
        unreferenced = value.write(self.root / "without-text-key", self.root / "state")
        row = unreferenced.section("text").require("texts")[0]
        self.assertIsNone(row.get("id"))
        self.assertIsNone(row.get("index"))
        self.assertEqual(unreferenced.semantic_state, read(unreferenced.root).semantic_state)

        native_text = replace(item, id=EntityId("text:runtime:0"))
        selected = replace(
            value,
            texts=(native_text,),
            assignments=(Assignment(native_text.id.value, "LABEL", "REF*"),),
        )
        referenced = selected.write(self.root / "with-text-key", self.root / "state")
        row = referenced.section("text").require("texts")[0]
        self.assertIsNone(row.get("id"))
        self.assertIsNone(row.get("index"))
        target = table(
            sequence(referenced.section("properties").require("assignments"))[0]
        ).require("target")
        self.assertEqual(
            TextReference.from_document(target).facts,
            TextReference.for_text(native_text, {block.id: 1}).facts,
        )
        assignment = Assignment.read_all(referenced.section("properties"))[0]
        self.assertTrue(assignment.target.startswith("text-selector:"))
        legacy_sections = tuple(
            replace(
                section,
                document=(
                    section.document.with_field("texts", (native_text.document(),))
                    if section.name == "text"
                    else section.document.with_field(
                        "assignments",
                        (Assignment(native_text.id.value, "LABEL", "REF*").document(),),
                    )
                    if section.name == "properties"
                    else section.document
                ),
            )
            for section in referenced.sections
        )
        legacy = replace(referenced, sections=legacy_sections)
        self.assertEqual(legacy.semantic_state, referenced.semantic_state)

    def test_identical_text_occurrences_share_a_relation_without_persistent_ids(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(1))
        texts = tuple(
            Text(
                EntityId(f"legacy-text-{index}"),
                index,
                "SAME",
                Point(D(0), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                block.id,
                block_number=1,
            )
            for index in range(2)
        )
        source = replace(
            self.sources,
            texts=texts,
            text_blocks=(block,),
            assignments=tuple(Assignment(item.id.value, "LABEL", "SAME") for item in texts),
        )
        result = source.write(self.root / "duplicate-text-relations", self.root / "state")
        self.assertEqual(len(result.section("text").require("texts")), 2)
        self.assertTrue(
            all(
                row.get("id") is None and row.get("index") is None
                for row in result.section("text").require("texts")
            )
        )
        self.assertEqual(len(result.section("properties").require("assignments")), 1)
        selected = Assignment.read_all(result.section("properties"))[0]
        self.assertEqual(
            len(TextReference.from_key(selected.target).facts.entries),
            8,
        )

    def test_indistinguishable_texts_with_different_relations_fail_closed(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(1))
        texts = tuple(
            Text(
                EntityId(f"legacy-text-{index}"),
                index,
                "SAME",
                Point(D(0), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                block.id,
                block_number=1,
            )
            for index in range(2)
        )
        source = replace(
            self.sources,
            texts=texts,
            text_blocks=(block,),
            assignments=(Assignment(texts[0].id.value, "LABEL", "SAME"),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            source.documents()
        self.assertEqual(caught.exception.diagnostic.code, "AMBIGUOUS_TEXT_OWNER_REFERENCE")

    def test_native_build_writes_text_property_by_transient_owner_handle(self):
        block = TextBlock(EntityId("block:local-property"), 0, D("0.5"), D(1), D("0.1"), D(0), D(1))
        text_owner = Text(
            EntityId("text:local-property"),
            0,
            "LABEL",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
        )
        authored = replace(
            self.sources,
            masters=(),
            padstacks=(),
            pins=(),
            vias=(),
            texts=(text_owner,),
            text_blocks=(block,),
            definitions=(
                Definition("TEXT_LOCAL_TAG", "STRING", ("texts",), False, "", None, None),
            ),
            assignments=(Assignment(text_owner.id.value, "TEXT_LOCAL_TAG", "kept"),),
        )
        package = authored.write(self.root / "text-property", self.root / "state")
        program = native_build_plan(package)
        create_text = program.index("axlDBCreateText")
        assign_property = program.index("axlDBAddProp", create_text)
        self.assertLess(create_text, assign_property)
        self.assertIn('(arrayref pedaEntities "text:runtime:0")', program[assign_property:])
        self.assertIn('(list (list "TEXT_LOCAL_TAG" "kept"))', program[assign_property:])

    def test_native_extraction_keeps_text_constraint_ownership_fail_closed(self):
        # The available native observations are per-domain; a full read() fixture would have to
        # mock the complete cross-domain reader pipeline. Exercise its narrow guard directly.
        text_ids = frozenset({"text:runtime:0", "text:runtime:1"})
        with self.assertRaises(PlainEDAError) as failure:
            _reject_unmodeled_text_constraints(
                text_ids,
                (ConstraintAssignment("text:runtime:1", EntityId("constraint:local")),),
            )
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_TEXT_RELATION_UNAVAILABLE")

        # Other owners remain unaffected by the unsupported Text CSet route.
        _reject_unmodeled_text_constraints(
            text_ids, (ConstraintAssignment("design", EntityId("constraint:local")),)
        )

    def test_same_text_content_with_different_presentation_has_distinct_targets(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(1))
        texts = (
            Text(
                EntityId("text-a"),
                0,
                "SAME",
                Point(D(0), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                block.id,
                block_number=1,
            ),
            Text(
                EntityId("text-b"),
                1,
                "SAME",
                Point(D(1), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                block.id,
                block_number=1,
            ),
        )
        source = replace(
            self.sources,
            texts=texts,
            text_blocks=(block,),
            assignments=(
                Assignment(texts[0].id.value, "LABEL", "A"),
                Assignment(texts[1].id.value, "LABEL", "B"),
            ),
        )
        result = source.write(self.root / "different-text-facts", self.root / "state")
        assignments = Assignment.read_all(result.section("properties"))
        self.assertEqual(len(assignments), 2)
        self.assertNotEqual(assignments[0].target, assignments[1].target)

    def test_dangling_text_selector_is_rejected(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(1))
        text = Text(
            EntityId("text-one"),
            0,
            "ONE",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
            block_number=1,
        )
        selector = TextReference.for_text(text, {block.id: 1}).key
        source = replace(
            self.sources,
            texts=(text,),
            text_blocks=(block,),
            assignments=(Assignment(selector + "-missing", "LABEL", "ONE"),),
        )
        with self.assertRaises(PlainEDAError):
            source.documents()

    def test_dangling_runtime_text_owner_is_rejected_instead_of_serialized(self):
        block = TextBlock(
            EntityId("text-block:dangling-runtime"), 0, D(1), D(1), D("0.1"), D(0), D(1)
        )
        source = replace(
            self.sources,
            texts=(
                Text(
                    EntityId("text:runtime:0"),
                    0,
                    "KNOWN",
                    Point(D(0), D(0)),
                    D(0),
                    False,
                    "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                    block.id,
                    block_number=1,
                ),
            ),
            text_blocks=(block,),
            assignments=(Assignment("text:runtime:9", "LABEL", "orphan"),),
        )
        with self.assertRaises(PlainEDAError) as failure:
            source.documents()
        self.assertEqual(failure.exception.diagnostic.code, "TEXT_REFERENCE_NOT_FOUND")

    def test_artwork_properties_obey_their_declared_type_and_range(self):
        artwork = self.sources.artworks[0]
        entity = artwork.entities[0]
        definition = Definition("TRACE_COUNT", "INTEGER", ("lines",), False, "", D(0), D(5))
        valid_entity = replace(
            entity,
            properties=entity.properties.with_field("TRACE_COUNT", 4),
        )
        valid = replace(
            self.sources,
            artworks=(artwork.with_entities((valid_entity,)),),
            definitions=(definition,),
        )
        persisted = valid.write(self.root / "artwork-property-valid", self.root / "state")
        self.assertEqual(persisted.artworks[0][1].entities[0].properties.get("TRACE_COUNT"), 4)

        for value, expected in (("4", "PROPERTY_TYPE_MISMATCH"), (6, "PROPERTY_RANGE_MISMATCH")):
            with self.subTest(value=value):
                invalid_entity = replace(
                    entity,
                    properties=entity.properties.with_field("TRACE_COUNT", value),
                )
                invalid = replace(
                    self.sources,
                    artworks=(artwork.with_entities((invalid_entity,)),),
                    definitions=(definition,),
                )
                destination = self.root / f"artwork-property-invalid-{value}"
                with self.assertRaises(PlainEDAError) as failure:
                    invalid.write(
                        destination,
                        self.root / f"state-invalid-{value}",
                    )
                self.assertEqual(failure.exception.diagnostic.code, expected)
                self.assertFalse(destination.exists())

    def test_artwork_property_definition_classes_match_observed_line_and_shape_owners(self):
        units = self.sources.units
        shape = Entity(
            EntityId("art:shape-owner"),
            Kind.SHAPE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Circle(Point(D(0), D(0)), D(1)),
            filled=True,
        )
        rectangle = Entity(
            EntityId("art:rectangle-owner"),
            Kind.RECTANGLE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Curve(
                (
                    Line(Point(D(0), D(0)), Point(D(1), D(0))),
                    Line(Point(D(1), D(0)), Point(D(1), D(1))),
                    Line(Point(D(1), D(1)), Point(D(0), D(1))),
                    Line(Point(D(0), D(1)), Point(D(0), D(0))),
                ),
                closed=True,
            ),
        )
        cases = (
            (
                self.sources.artworks[0],
                self.sources.artworks[0].entities[0],
                "lines",
                "shapes",
            ),
            (Artwork("artwork:shape-owner", units, (shape,)), shape, "shapes", "lines"),
            (
                Artwork("artwork:rectangle-owner", units, (rectangle,)),
                rectangle,
                "shapes",
                "lines",
            ),
        )
        for index, (artwork, entity, owner_class, wrong_class) in enumerate(cases):
            with self.subTest(kind=entity.kind):
                authored_entity = replace(
                    entity,
                    properties=entity.properties.with_field("OWNER_TAG", "kept"),
                )
                owned_artwork = artwork.with_entities((authored_entity,))
                definition = Definition(
                    "OWNER_TAG", "STRING", (owner_class,), False, "", None, None
                )
                valid = replace(
                    self.sources,
                    artworks=(owned_artwork,),
                    definitions=(definition,),
                )
                persisted = valid.write(
                    self.root / f"owner-class-valid-{index}", self.root / "owner-class-state"
                )
                self.assertEqual(
                    persisted.artworks[0][1].entities[0].properties.get("OWNER_TAG"),
                    "kept",
                )

                broad_definition = Definition(
                    "OWNER_TAG", "STRING", ("figures",), False, "", None, None
                )
                broad_source = replace(valid, definitions=(broad_definition,))
                broad_persisted = broad_source.write(
                    self.root / f"owner-class-figures-valid-{index}",
                    self.root / "owner-class-figures-state",
                )
                self.assertEqual(
                    broad_persisted.artworks[0][1].entities[0].properties.get("OWNER_TAG"),
                    "kept",
                )

                invalid = replace(
                    valid,
                    definitions=(
                        Definition("OWNER_TAG", "STRING", (wrong_class,), False, "", None, None),
                    ),
                )
                destination = self.root / f"owner-class-invalid-{index}"
                with self.assertRaises(PlainEDAError) as failure:
                    invalid.write(destination, self.root / f"owner-class-invalid-state-{index}")
                self.assertEqual(
                    failure.exception.diagnostic.code, "PROPERTY_TARGET_CLASS_MISMATCH"
                )
                self.assertFalse(destination.exists())

    def test_invalid_package_and_changed_input_preserve_the_destination(self):
        output = self.sources.write(self.root / "sources", self.root / "state")
        digest = content_digest(output.root)
        for invalid in (
            replace(self.sources, padstacks=()),
            replace(
                self.sources,
                artworks=tuple(replace(art, units=Units("in", 4)) for art in self.sources.artworks),
            ),
            replace(self.sources, artworks=self.sources.artworks * 2),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                invalid.write(output.root, self.root / "state", replace=True)
            self.assertEqual(content_digest(output.root), digest)
        authored = self.root / "authored.txt"
        authored.write_text("changed", encoding="utf-8")
        with self.assertRaises(PlainEDAError) as caught:
            self.sources.write(
                output.root, self.root / "state", replace=True, inputs=((authored, "wrong"),)
            )
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertEqual(content_digest(output.root), digest)

    def test_package_height_property_requires_a_package_keepout_or_place_bound_owner(self):
        authored = Sources.resolved(read(ROOT / "docs/examples/footprint/artwork-basics"))
        artwork = next(
            item for item in authored.artworks if item.layer == "PACKAGE GEOMETRY/PLACE_BOUND_TOP"
        )
        rectangle = artwork.entities[0]
        legal_layers = (
            "PACKAGE KEEPOUT/ANY",
            "PACKAGE KEEPOUT/ALL",
            "PACKAGE KEEPOUT/TOP",
            "PACKAGE KEEPOUT/BOTTOM",
            "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
            "PACKAGE GEOMETRY/PLACE_BOUND_BOTTOM",
        )
        with_height = replace(
            rectangle,
            properties=rectangle.properties.with_field("PACKAGE_HEIGHT_MAX", D("1.2")),
        )
        for index, layer in enumerate(legal_layers):
            with self.subTest(layer=layer):
                owner = replace(with_height, layer=layer)
                valid = replace(
                    authored,
                    artworks=(
                        replace(
                            artwork,
                            id=f"height-owner-{index}",
                            layer=layer,
                            entities=(owner,),
                        ),
                    ),
                )
                valid.write(
                    self.root / f"height-valid-{index}",
                    self.root / f"height-valid-state-{index}",
                )

        for property_name in ("PACKAGE_HEIGHT_MIN", "PACKAGE_HEIGHT_MAX"):
            with self.subTest(property_name=property_name):
                height_value = replace(
                    rectangle,
                    properties=rectangle.properties.with_field(property_name, D("1.2")),
                )
                assembly_outline = replace(height_value, layer="PACKAGE GEOMETRY/ASSEMBLY_TOP")
                invalid_layer = replace(
                    authored,
                    artworks=(
                        replace(
                            artwork,
                            id="assembly-artwork",
                            layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
                            entities=(assembly_outline,),
                        ),
                    ),
                )
                with self.assertRaises(PlainEDAError) as wrong_layer:
                    invalid_layer.write(
                        self.root / f"height-assembly-{property_name.lower()}",
                        self.root / f"height-assembly-state-{property_name.lower()}",
                    )
                self.assertEqual(
                    wrong_layer.exception.diagnostic.code, "PROPERTY_TARGET_CLASS_MISMATCH"
                )

        line = Entity(
            EntityId("art:height-line"),
            Kind.LINE,
            "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
            Curve((Line(Point(D(0), D(0)), Point(D(1), D(1))),)),
            properties=with_height.properties,
        )
        invalid_kind = replace(
            authored,
            artworks=(replace(artwork, entities=(line,)),),
        )
        with self.assertRaises(PlainEDAError) as wrong_kind:
            invalid_kind.write(self.root / "height-line", self.root / "height-line-state")
        self.assertEqual(wrong_kind.exception.diagnostic.code, "PROPERTY_TARGET_CLASS_MISMATCH")

        unrelated = replace(
            with_height,
            properties=with_height.properties.without("PACKAGE_HEIGHT_MAX").with_field(
                "ASSEMBLY_NOTE", "outline label"
            ),
            layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
        )
        unrelated_source = replace(
            authored,
            artworks=(
                replace(
                    artwork,
                    id="assembly-artwork",
                    layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
                    entities=(unrelated,),
                ),
            ),
        )
        unrelated_source.write(self.root / "unrelated-assembly", self.root / "unrelated-state")

    def test_step_assets_are_self_contained_and_survive_source_removal_and_relocation(self):
        asset = self.root / "original.STEP"
        payload = b"ISO-10303-21;\nHEADER;ENDSEC;\nDATA;ENDSEC;\nEND-ISO-10303-21;\x00"
        asset.write_bytes(payload)
        model = Model(EntityId("model:body"), "unresolved/body.step", "primary")
        sources = replace(
            self.sources,
            step=Step((model,)),
            assets=(Asset(model.id.value, asset, hashlib.sha256(payload).hexdigest()),),
        )
        output = sources.write(self.root / "with-step", self.root / "state")
        asset.unlink()
        moved = self.root / "relocated"
        shutil.move(output.root, moved)
        relocated = read(moved, portable=True)
        self.assertEqual(relocated.semantic_state, output.semantic_state)
        self.assertEqual(relocated.assets[0].path.read_bytes(), payload)
        self.assertTrue(all(path.is_relative_to(moved) for path, _ in relocated.inputs))

    def test_step_asset_uses_its_declaring_toml_and_copies_external_bytes(self):
        footprint_root = self.root / "external-step-source"
        shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", footprint_root)
        external = self.root / "shared" / "body.step"
        external.parent.mkdir()
        payload = b"external STEP bytes owned by the declared source graph"
        external.write_bytes(payload)

        manifest_path = footprint_root / "footprint.toml"
        manifest = load(manifest_path)
        domains = table(manifest.require("domains")).with_field(
            "step", "footprint.sources/step.toml"
        )
        manifest_path.write_text(
            dumps(manifest.with_field("domains", domains)), encoding="utf-8", newline="\n"
        )
        step_source = Step(
            (Model(EntityId("model:external"), "../../shared/body.step", "primary"),)
        )
        step_path = footprint_root / "footprint.sources" / "step.toml"
        step_path.write_text(dumps(step_source.document()), encoding="utf-8", newline="\n")

        resolved = read(footprint_root)
        self.assertEqual(resolved.assets[0].path, external.resolve())
        self.assertIn(external.resolve(), {path for path, _ in resolved.inputs})
        self.assertEqual(resolved.assets[0].sha256, hashlib.sha256(payload).hexdigest())

        copied = Sources.resolved(resolved).write(
            self.root / "canonical-step-copy", self.root / "canonical-step-state"
        )
        self.assertEqual(external.read_bytes(), payload)
        self.assertEqual(copied.assets[0].path.read_bytes(), payload)
        self.assertTrue(copied.assets[0].path.is_relative_to(copied.root))

        external.unlink()
        relocated = read(copied.root, portable=True)
        self.assertEqual(relocated.assets[0].path.read_bytes(), payload)
        with self.assertRaises(PlainEDAError) as missing:
            read(footprint_root)
        self.assertEqual(missing.exception.diagnostic.code, "STEP_NOT_FOUND")

        step_path.write_text(
            dumps(
                Step(
                    (
                        Model(
                            EntityId("model:absolute"),
                            str(external.resolve()),
                            "primary",
                        ),
                    )
                ).document()
            ),
            encoding="utf-8",
            newline="\n",
        )
        with self.assertRaises(PlainEDAError) as absolute:
            read(footprint_root)
        self.assertEqual(absolute.exception.diagnostic.code, "INVALID_OWNED_FILE")

    def test_missing_stale_and_undeclared_assets_preserve_the_destination(self):
        output = self.sources.write(self.root / "sources", self.root / "state")
        before = content_digest(output.root)
        path = self.root / "body.step"
        path.write_bytes(b"original")
        model = Model(EntityId("model:body"), "body.step", "primary")
        asset = Asset(model.id.value, path, hashlib.sha256(b"original").hexdigest())
        invalid = (
            replace(self.sources, step=Step((model,))),
            replace(self.sources, assets=(asset,)),
            replace(self.sources, step=Step((model,)), assets=(asset, asset)),
            replace(self.sources, step=Step((model,)), assets=(replace(asset, sha256="0" * 64),)),
            replace(
                self.sources,
                step=Step((model,)),
                assets=(replace(asset, path=self.root / "absent.step"),),
            ),
        )
        for source in invalid:
            with self.subTest(source=source), self.assertRaises(PlainEDAError):
                source.write(output.root, self.root / "state", replace=True)
            self.assertEqual(content_digest(output.root), before)

    def test_inspection_build_scope_follows_the_actual_profile(self):
        observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), (), ())
        report = inspection.report(observed, self.root / "source.dra", self.root)
        build = dict(report.require("native_build").entries)
        self.assertIn("primitive-padstacks", build["domains"])
        self.assertIn("VOID", build["artwork_kinds"])
        self.assertEqual(build["implementation"], "partial")
        self.assertFalse(report.require("canonical_extraction"))
        catalog = load(ROOT / "tools/catalog/implementation.toml")
        execution = table(table(catalog.require("execution")).require("allegro"))
        self.assertEqual(build["limitations"], execution.require("limitations"))
        self.assertEqual(build["domains"], execution.require("build_domains"))
        self.assertEqual(build["artwork_kinds"], execution.require("build_artwork_kinds"))
        (support,) = (
            table(row)
            for row in sequence(catalog.require("support"))
            if table(row).require("operation") == "footprint-dra-build"
        )
        self.assertEqual(support.require("execution"), "allegro")
        self.assertEqual(build["profile"], "25.1-2025 S010")
        self.assertEqual(support.require("profile"), "Allegro " + build["profile"])
        self.assertIn(
            "plaineda/constraints/1 supports bounded Physical, Spacing and SameNet CSet "
            "definitions and persistent locks; Electrical CSet locks and nonempty Electrical "
            "definitions are refused before native execution; Net assignments belong to Board",
            build["limitations"],
        )
        self.assertIn(
            "PACKAGE vias require THROUGH, THROUGH_VIA or THROUGH_PIN recipes",
            build["limitations"],
        )
        self.assertIn(
            "Allegro rejects layer-only mirrors in library drawings", build["limitations"]
        )
        manual = (ROOT / "docs/modules/ROOT/pages/developer/implementation-status.adoc").read_text(
            encoding="utf-8"
        )
        entry = (
            f"|[[{support.require('operation')}]]`{support.require('operation')}`\n"
            f"|{support.require('scope')}\n"
            f"|{support.require('profile')}\n"
            f"|{'; '.join(build['limitations'])}\n"
        )
        self.assertIn(entry, manual)

    def test_native_source_comparison_checks_all_other_state_and_membership(self):
        self.assertEqual(verify_sources(self.sources, self.sources), ())
        art = self.sources.artworks[0]
        self.assertEqual(
            verify_sources(
                self.sources, replace(self.sources, artworks=(replace(art, id="artwork:other"),))
            ),
            (),
        )
        for actual in (
            replace(self.sources, name="Changed"),
            replace(self.sources, pins=()),
            replace(self.sources, design=self.sources.design.with_field("accuracy", 3)),
            replace(self.sources, artworks=()),
            replace(self.sources, artworks=(replace(art, entities=()),)),
            replace(
                self.sources,
                artworks=(replace(art, entities=(replace(art.entities[0], width=D("0.1")),)),),
            ),
        ):
            with self.subTest(actual=actual), self.assertRaises(PlainEDAError):
                verify_sources(self.sources, actual)

    def test_native_source_comparison_accepts_only_material_case_canonicalization(self):
        expected_stackup = (
            PhysicalLayer(EntityId("surface:top"), 0, "SURFACE", "", "Air", D(0)),
            PhysicalLayer(EntityId("layer:top"), 1, "CONDUCTOR", "TOP", "Copper", D(".001")),
            PhysicalLayer(
                EntityId("layer:dielectric"), 2, "DIELECTRIC", "", "G-10 Epoxy", D(".01")
            ),
            PhysicalLayer(EntityId("layer:bottom"), 3, "CONDUCTOR", "BOTTOM", "Copper", D(".001")),
            PhysicalLayer(EntityId("surface:bottom"), 4, "SURFACE", "", "Air", D(0)),
        )
        expected_technology = Technology((), expected_stackup)
        expected = replace(self.sources, technology=expected_technology)
        reopened_stackup = tuple(
            replace(layer, material=layer.material.upper()) for layer in expected_stackup
        )
        reopened = replace(
            expected, technology=replace(expected_technology, stackup=reopened_stackup)
        )
        self.assertEqual(verify_sources(expected, reopened), ())
        changed = tuple(
            replace(layer, material="DIFFERENT MATERIAL") if layer.name == "TOP" else layer
            for layer in expected_stackup
        )
        with self.assertRaises(PlainEDAError):
            changed_technology = replace(expected_technology, stackup=changed)
            verify_sources(expected, replace(expected, technology=changed_technology))

    def test_native_source_comparison_treats_empty_design_source_as_absent(self):
        without_source = self.sources.design.without("source")
        with_empty_source = without_source.with_field("source", "")
        expected = replace(self.sources, design=with_empty_source)
        observed = replace(self.sources, design=without_source)

        # The package writer removes this empty no-reference sentinel. Native
        # observations also omit it, while non-empty source relationships are
        # meaningful and must still participate in comparison.
        self.assertEqual(verify_sources(expected, observed), ())

        linked = replace(
            self.sources,
            design=without_source.with_field("source", "shared/design.toml"),
        )
        with self.assertRaises(PlainEDAError) as failure:
            verify_sources(observed, linked)
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

    def test_text_comparison_ignores_ephemeral_handles_and_order_but_keeps_multiplicity(self):
        block = TextBlock(EntityId("text-block:1"), 0, D("0.6"), D(1), D("0.15"), D(0), D("1.2"))
        first = Text(
            EntityId("text:first"),
            0,
            "DUP",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
            block_number=1,
        )
        second = replace(first, id=EntityId("text:second"), index=1)
        expected = replace(
            self.sources,
            texts=(first, second),
            text_blocks=(block,),
            definitions=(),
            assignments=(),
        )
        observed = replace(
            expected,
            texts=(
                replace(second, id=EntityId("text:runtime:91"), index=4),
                replace(first, id=EntityId("text:runtime:12"), index=3),
            ),
        )

        self.assertEqual(verify_sources(expected, observed), ())
        with self.assertRaises(PlainEDAError) as failure:
            verify_sources(expected, replace(observed, texts=observed.texts[:1]))
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

    def test_via_comparison_uses_facts_not_runtime_dbids_and_preserves_multiplicity(self):
        recipe = self.sources.padstacks[0]
        first = Via(
            EntityId("via:runtime:dbid:source-a"),
            None,
            recipe.id,
            Point(D(1), D(2)),
        )
        second = Via(
            EntityId("via:runtime:dbid:source-b"),
            None,
            recipe.id,
            Point(D(3), D(4)),
        )
        expected = replace(self.sources, vias=(first, second))
        reopened = replace(
            expected,
            vias=(
                replace(second, id=EntityId("via:runtime:dbid:g1-b"), index=9),
                replace(first, id=EntityId("via:runtime:dbid:g1-a"), index=4),
            ),
        )

        self.assertEqual(verify_sources(expected, reopened), ())
        with self.assertRaises(PlainEDAError) as missing:
            verify_sources(expected, replace(reopened, vias=reopened.vias[:1]))
        self.assertEqual(missing.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")
        changed = replace(reopened.vias[0], position=Point(D(3), D(5)))
        with self.assertRaises(PlainEDAError) as altered:
            verify_sources(expected, replace(reopened, vias=(changed, reopened.vias[1])))
        self.assertEqual(altered.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

    def test_pin_comparison_ignores_runtime_ids_and_preserves_mechanical_multiplicity(self):
        expected = self.sources
        reopened = replace(
            expected,
            pins=tuple(
                replace(
                    pin,
                    id=(
                        EntityId("pin:runtime:dbid:reopened-mechanical")
                        if pin.kind == "MECHANICAL"
                        else pin.id
                    ),
                    index=18 if pin.kind == "MECHANICAL" else pin.index,
                )
                for pin in expected.pins
            ),
        )

        self.assertEqual(verify_sources(expected, reopened), ())

        mechanical = next(pin for pin in reopened.pins if pin.kind == "MECHANICAL")
        duplicate = replace(mechanical, id=EntityId("pin:runtime:dbid:duplicate"))
        with self.assertRaises(PlainEDAError) as missing:
            verify_sources(
                expected,
                replace(
                    reopened,
                    pins=tuple(pin for pin in reopened.pins if pin.kind != "MECHANICAL"),
                ),
            )
        self.assertEqual(missing.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")
        with self.assertRaises(PlainEDAError) as extra:
            verify_sources(expected, replace(reopened, pins=(*reopened.pins, duplicate)))
        self.assertEqual(extra.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

        changed = replace(mechanical, position=Point(D(8), D(8)))
        changed_pins = tuple(changed if pin.id == mechanical.id else pin for pin in reopened.pins)
        with self.assertRaises(PlainEDAError) as altered:
            verify_sources(expected, replace(reopened, pins=changed_pins))
        self.assertEqual(altered.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

    def test_via_assignment_uses_factual_owner_and_rejects_ambiguous_duplicates(self):
        from plaineda.footprint.properties import Assignment as PropertyAssignment

        recipe = self.sources.padstacks[0]
        via = Via(EntityId("via:runtime:dbid:source"), None, recipe.id, Point(D(1), D(2)))
        definition = Definition("ASSEMBLY_NOTE", "STRING", ("via",), False, "", None, None)
        authored = replace(
            self.sources,
            vias=(via,),
            definitions=(definition,),
            assignments=(PropertyAssignment(via.id.value, "ASSEMBLY_NOTE", "keep"),),
        )
        reopened_via = replace(via, id=EntityId("via:runtime:dbid:reopened"))
        reopened = replace(
            authored,
            vias=(reopened_via,),
            assignments=(PropertyAssignment(reopened_via.id.value, "ASSEMBLY_NOTE", "keep"),),
        )
        self.assertEqual(verify_sources(authored, reopened), ())

        duplicate = replace(reopened_via, id=EntityId("via:runtime:dbid:duplicate"))
        ambiguous = replace(reopened, vias=(reopened_via, duplicate))
        with self.assertRaises(PlainEDAError) as failure:
            verify_sources(authored, ambiguous)
        self.assertEqual(failure.exception.diagnostic.code, "AMBIGUOUS_CONTACT_OWNER_REFERENCE")

    def test_text_presentation_with_mismatched_block_number_is_rejected_early(self):
        block = TextBlock(EntityId("text-block:1"), 0, D("0.6"), D(1), D("0.15"), D(0), D("1.2"))
        item = Text(
            EntityId("text:source"),
            0,
            "LABEL",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            block.id,
            block_number=1,
        )
        expected = replace(
            self.sources,
            texts=(item,),
            text_blocks=(block,),
            definitions=(),
            assignments=(),
        )
        with self.assertRaises(PlainEDAError) as failure:
            replace(expected, texts=(replace(item, block_number=2),))
        self.assertEqual(
            failure.exception.diagnostic.code,
            "TEXT_BLOCK_NUMBER_MISMATCH",
        )

    @staticmethod
    def _snapshot(value):
        """Include dataclass fields excluded from generated equality methods."""
        if is_dataclass(value) and not isinstance(value, type):
            return (
                type(value),
                tuple(
                    (field.name, SourceSetTests._snapshot(getattr(value, field.name)))
                    for field in fields(value)
                ),
            )
        if isinstance(value, dict):
            return tuple(
                sorted(
                    (SourceSetTests._snapshot(key), SourceSetTests._snapshot(item))
                    for key, item in value.items()
                )
            )
        if isinstance(value, (tuple, list)):
            return tuple(SourceSetTests._snapshot(item) for item in value)
        if isinstance(value, (set, frozenset)):
            return frozenset(SourceSetTests._snapshot(item) for item in value)
        return deepcopy(value)

    @staticmethod
    def _diagnostic(error):
        detail = error.diagnostic
        return (
            detail.code,
            detail.message,
            detail.location,
            detail.remedy,
            detail.report_path,
        )

    def _assert_repeatable_rejection(self, expected, observed):
        before = self._snapshot(observed)
        diagnostics = []
        for _ in range(2):
            with self.assertRaises(PlainEDAError) as caught:
                verify_sources(expected, observed)
            diagnostics.append(self._diagnostic(caught.exception))
            self.assertEqual(self._snapshot(observed), before)
        self.assertEqual(diagnostics[0], diagnostics[1])

    def _owned_artwork(self, *, reader_ids=False, swap_void_owners=False):
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"

        def outline(left):
            bottom_left = Point(D(left), D(0))
            bottom_right = Point(D(left + 4), D(0))
            top_right = Point(D(left + 4), D(4))
            top_left = Point(D(left), D(4))
            return Curve(
                (
                    Line(bottom_left, bottom_right),
                    Line(bottom_right, top_right),
                    Line(top_right, top_left),
                    Line(top_left, bottom_left),
                ),
                closed=True,
            )

        owner_a = "entity:owner-a"
        owner_b = "entity:owner-b"
        if reader_ids:
            mapped_a, mapped_b = "entity:reader-a", "entity:reader-b"
            void_a, void_b = "entity:reader-void-a", "entity:reader-void-b"
        else:
            mapped_a, mapped_b = owner_a, owner_b
            void_a, void_b = "entity:void-a", "entity:void-b"
        parent_a, parent_b = (mapped_b, mapped_a) if swap_void_owners else (mapped_a, mapped_b)
        return Artwork(
            layer,
            self.sources.units,
            (
                Entity(EntityId(mapped_a), Kind.SHAPE, layer, outline(0), filled=True),
                Entity(EntityId(mapped_b), Kind.SHAPE, layer, outline(10), filled=True),
                Entity(
                    EntityId(void_a),
                    Kind.VOID,
                    layer,
                    Circle(Point(D(1), D(1)), D("0.5")),
                    parent=parent_a,
                ),
                Entity(
                    EntityId(void_b),
                    Kind.VOID,
                    layer,
                    Circle(Point(D(11), D(1)), D("0.5")),
                    parent=parent_b,
                ),
            ),
            layer,
        )

    def test_source_comparison_is_repeatable_and_preserves_every_reader_field(self):
        altered_ids = tuple(
            replace(item, id=EntityId(f"padstack:reader-{index}"))
            for index, item in enumerate(self.sources.padstacks)
        )
        observed = replace(self.sources, padstacks=altered_ids)
        before = self._snapshot(observed)

        first = verify_sources(self.sources, observed)
        second = verify_sources(self.sources, observed)

        self.assertEqual(first, second)
        self.assertEqual(self._snapshot(observed), before)

    def test_reopened_owner_graph_uses_relationships_not_reader_identifiers(self):
        expected = replace(self.sources, artworks=(self._owned_artwork(),))
        observed = replace(self.sources, artworks=(self._owned_artwork(reader_ids=True),))
        before = self._snapshot(observed)

        first = verify_sources(expected, observed)
        second = verify_sources(expected, observed)

        self.assertEqual(first, second)
        self.assertEqual(self._snapshot(observed), before)

    def test_source_comparison_rejections_preserve_reader_fields_and_diagnostics(self):
        artwork = self.sources.artworks[0]
        entity = artwork.entities[0]
        changed_geometry = replace(
            artwork,
            entities=(
                replace(
                    entity,
                    geometry=Curve((Line(Point(D(0), D(0)), Point(D(2), D(1))),)),
                ),
            ),
        )
        missing_reference = replace(self.sources.pins[0], padstack=PadstackRef("NOT_DECLARED"))
        other_padstack = next(
            item.name
            for item in self.sources.padstacks
            if item.name != self.sources.pins[0].padstack.value
        )
        valid_but_wrong_reference = replace(
            self.sources.pins[0], padstack=PadstackRef(other_padstack)
        )
        constraint = ConstraintDefinition(
            EntityId("constraint:observed"),
            "PHYSICAL",
            "READER_ONLY",
            (ConstraintValue("gap", D("0.2")),),
        )
        changed_constraints = FootprintConstraints(
            (constraint,), (ConstraintAssignment("pin:1", constraint.id),)
        )
        owned_expected = replace(self.sources, artworks=(self._owned_artwork(),))
        owned_swapped = replace(
            self.sources,
            artworks=(self._owned_artwork(reader_ids=True, swap_void_owners=True),),
        )
        duplicate_reduced = replace(
            owned_expected,
            artworks=(
                replace(
                    owned_expected.artworks[0],
                    entities=owned_expected.artworks[0].entities[:2],
                ),
            ),
        )
        cases = (
            ("missing-pin-membership", self.sources, replace(self.sources, pins=())),
            ("missing-artwork", self.sources, replace(self.sources, artworks=())),
            ("geometry", self.sources, replace(self.sources, artworks=(changed_geometry,))),
            (
                "dangling-reference",
                self.sources,
                replace(self.sources, pins=(missing_reference, *self.sources.pins[1:])),
            ),
            (
                "wrong-live-reference",
                self.sources,
                replace(
                    self.sources,
                    pins=(valid_but_wrong_reference, *self.sources.pins[1:]),
                ),
            ),
            (
                "constraint-state",
                self.sources,
                replace(self.sources, constraints=changed_constraints),
            ),
            (
                "owner-parent-relation",
                owned_expected,
                owned_swapped,
            ),
            ("repeated-object-cardinality", owned_expected, duplicate_reduced),
            (
                "unexpected-observed-field",
                self.sources,
                replace(
                    self.sources,
                    design=self.sources.design.with_field("reader_only", "observed"),
                ),
            ),
        )
        for name, expected, observed in cases:
            with self.subTest(case=name):
                self._assert_repeatable_rejection(expected, observed)

    def test_missing_artwork_master_and_step_observations_are_not_filled_from_expected(self):
        expected_artwork = self.sources
        missing_artwork = replace(expected_artwork, artworks=())
        self._assert_repeatable_rejection(expected_artwork, missing_artwork)

        layer = "ETCH/TOP"
        outline = Curve(
            (
                Line(Point(D(0), D(0)), Point(D(2), D(0))),
                Line(Point(D(2), D(0)), Point(D(2), D(2))),
                Line(Point(D(2), D(2)), Point(D(0), D(2))),
                Line(Point(D(0), D(2)), Point(D(0), D(0))),
            ),
            closed=True,
        )
        master_artwork = Artwork(
            "artwork:master-test",
            self.sources.units,
            (Entity(EntityId("entity:master-test"), Kind.SHAPE, layer, outline, filled=True),),
        )
        expected_master = replace(
            self.sources, masters=(PadMaster("MasterTest", "SHAPE", master_artwork),)
        )
        missing_master = replace(expected_master, masters=())
        self._assert_repeatable_rejection(expected_master, missing_master)

        expected_step = replace(
            self.sources,
            step=Step((Model(EntityId("model:primary"), "model.step", "primary"),)),
        )
        missing_step = replace(expected_step, step=Step())
        self._assert_repeatable_rejection(expected_step, missing_step)

    def test_owner_mapping_output_does_not_mutate_reader_artwork(self):
        source = self.sources.artworks[0]
        observed = replace(
            source,
            entities=tuple(
                replace(item, id=EntityId(f"entity:reader-{index}"))
                for index, item in enumerate(source.entities)
            ),
        )
        before = self._snapshot(observed)
        first_mapping = []
        second_mapping = []

        self.assertEqual(compare_artwork(source, observed, matched_owners=first_mapping), ())
        self.assertEqual(compare_artwork(source, observed, matched_owners=second_mapping), ())

        self.assertEqual(self._snapshot(observed), before)
        self.assertEqual(first_mapping, second_mapping)
        self.assertEqual(len(first_mapping), len(source.entities))
        self.assertTrue(all(expected is not actual for expected, actual in first_mapping))


if __name__ == "__main__":
    unittest.main()
