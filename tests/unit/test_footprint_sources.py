"""Shared source sets retain identities and have one validated publication boundary."""

import hashlib
import shutil
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.commands.recover import pending
from plaineda.commands.recover import review as review_recovery
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.recovery import Journal
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.contacts import Padstack, Pin
from plaineda.footprint.package import Asset, read
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.step import Model, Step
from plaineda.footprint.technology import Technology
from plaineda.footprint.text import Text
from plaineda.native.allegro import inspection
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.source_comparator import verify as verify_sources
from tests.support import temporary_directory


class SourceSetTests(unittest.TestCase):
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
        self.assertTrue(all(path.is_relative_to(output.root) for path, _ in output.inputs))
        self.assertEqual({path.suffix for path, _ in output.inputs if path.is_file()}, {".toml"})
        # Repeated serialization is semantically stable, including document IDs.
        second = self.sources.write(self.root / "second", self.root / "state")
        self.assertEqual(output.semantic_state, second.semantic_state)
        self.assertEqual(
            tuple(art.id for _, art in output.artworks), tuple(art.id for _, art in second.artworks)
        )

    def test_extracted_source_history_is_independent_from_transaction_artifact_retention(self):
        for keep in (False, True):
            with self.subTest(keep=keep):
                destination = self.root / f"extracted-{keep}"
                state = self.root / f"state-{keep}"
                original = self.sources.write_extracted(destination, state)
                original_digest = content_digest(destination)
                updated_sources = replace(self.sources, name=self.sources.name + " revised")
                updated = updated_sources.write_extracted(
                    destination, state, keep_previous=keep
                )
                self.assertEqual(updated.name, self.sources.name + " revised")
                self.assertNotEqual(content_digest(destination), original_digest)
                journals = [
                    Journal.load(state, path.name)
                    for path in (state / "transactions").iterdir()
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

    def test_text_identity_is_omitted_unless_a_relationship_selects_it(self):
        block = TextBlock(
            EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(1)
        )
        item = Text(
            EntityId("text:reference"), 0, "REF*", Point(D(0), D(0)), D(0), False,
            "REF DES/ASSEMBLY_TOP", block.id, block_number=1,
        )
        synthetic = replace(
            item, id=EntityId("text:550e8400-e29b-41d4-a716-446655440000")
        )
        value = replace(self.sources, texts=(synthetic,), text_blocks=(block,))
        unreferenced = value.write(self.root / "without-text-key", self.root / "state")
        row = unreferenced.section("text").require("texts")[0]
        self.assertIsNone(row.get("id"))
        self.assertIsNone(row.get("index"))
        self.assertEqual(unreferenced.semantic_state, read(unreferenced.root).semantic_state)

        selected = replace(
            value,
            texts=(item,),
            assignments=(Assignment(item.id.value, "LABEL", "REF*"),),
        )
        referenced = selected.write(self.root / "with-text-key", self.root / "state")
        row = referenced.section("text").require("texts")[0]
        self.assertEqual(row.get("id"), item.id.value)
        self.assertIsNone(row.get("index"))
        self.assertEqual(
            Assignment.read_all(referenced.section("properties"))[0].target, item.id.value
        )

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


if __name__ == "__main__":
    unittest.main()
