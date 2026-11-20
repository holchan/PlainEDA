"""Vias own placement and net assignment without acquiring logical pin semantics."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, sequence, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Point, entity_from_data
from plaineda.footprint.contacts import PadstackRef, Via
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.package import blank, read
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import vias as native_vias
from plaineda.native.allegro.vias import Decoded
from plaineda.native.max.edit_session import open_session
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class ViaSourcesTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.base = sources()
        self.via = Via(
            EntityId("via:test"),
            7,
            PadstackRef(self.base.padstacks[0].name),
            self.base.padstacks[0].pads[0].offset,
            D(23),
            "GEOMETRY",
            "SIGNAL",
        )
        self.sources = replace(
            self.base,
            vias=(self.via,),
            electrical=Electrical((Net(EntityId("net:signal"), "SIGNAL"),)),
        )

    def test_via_documents_retain_semantics_without_identity_or_index(self):
        document = blank("pins").with_field("vias", (self.via.document(),))
        decoded = Via.read_all(document)
        self.assertEqual(decoded[0].document(), self.via.document())
        self.assertIsNone(decoded[0].index)
        self.assertNotIn("id", dict(self.via.document().entries))
        self.assertNotIn("index", dict(self.via.document().entries))
        with localcontext() as context:
            context.prec = 6
            precise = replace(self.via, rotation=D("383.1234567890123456789"))
        self.assertEqual(precise.rotation, D("23.1234567890123456789"))
        minimal = replace(self.via, rotation=D(0), mirror="NONE", net="")
        self.assertNotIn("rotation", dict(minimal.document().entries))
        self.assertNotIn("mirror", dict(minimal.document().entries))
        explicit = (
            minimal.document()
            .with_field("rotation", D(360))
            .with_field("mirror", "NONE")
            .with_field("net", "")
        )
        explicit_decoded = Via.read_all(blank("pins").with_field("vias", (explicit,)))[0]
        self.assertEqual(explicit_decoded.document(), minimal.document())
        self.assertIsNone(explicit_decoded.index)
        for changes in (
            {"index": True},
            {"mirror": "XY"},
            {"net": "bad\nname"},
            {"net": "lowercase"},
            {"rotation": 0.1},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                replace(self.via, **changes)
        for changes in ({"hidden_pin_number": "1"}, {"index": False}, {"padstack": ""}):
            row = table(freeze({**dict(self.via.document().entries), **changes}))
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                Via.read_all(blank("pins").with_field("vias", (row,)))

    def test_native_via_build_uses_pose_and_recipe_without_private_identity(self):
        recipe = replace(self.base.padstacks[0], usage="THROUGH")
        program = "\n".join(native_vias.plan((self.via,), (recipe,), Units("mm", 4)))

        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn(f'(setarray pedaEntities "{self.via.id.value}" pedaObject)', program)

    def test_via_owner_matching_ignores_native_identity_and_index(self):
        recipe = self.base.padstacks[0]
        actual = replace(self.via, id=EntityId("via:native"), index=0)
        decoded = Decoded((actual,), ((actual.id, "native-via"),))

        owners = native_vias.match_owners((self.via,), decoded, (recipe,))

        self.assertEqual(owners, ((self.via.id, "native-via"),))

    def test_source_publication_and_relocation_keep_a_complete_via(self):
        package = self.sources.write(self.root / "source", self.root / "state")
        decoded = Via.read_all(package.section("pins"))
        self.assertEqual(tuple(item.document() for item in decoded), (self.via.document(),))
        row = sequence(package.section("pins").require("vias"))[0]
        self.assertNotIn("id", dict(row.entries))
        self.assertNotIn("index", dict(row.entries))
        self.assertEqual(package.section("pins").get("pins"), ())
        second = self.sources.write(self.root / "elsewhere/source", self.root / "state")
        self.assertEqual(package.semantic_state, second.semantic_state)
        self.assertTrue(all(path.is_relative_to(second.root) for path, _ in second.inputs))
        changed = replace(self.sources, vias=(replace(self.via, net=""),)).write(
            self.root / "changed", self.root / "state"
        )
        self.assertNotEqual(package.semantic_digest, changed.semantic_digest)

    def test_invalid_via_reference_and_identity_preserve_previous_sources(self):
        package = self.sources.write(self.root / "source", self.root / "state")
        before = content_digest(package.root)
        for vias in (
            (replace(self.via, padstack=EntityId("padstack:missing")),),
            (replace(self.via, net="MISSING"),),
        ):
            with self.subTest(vias=vias), self.assertRaises(PlainEDAError):
                replace(self.sources, vias=vias).write(
                    package.root, self.root / "state", replace=True
                )
            self.assertEqual(content_digest(package.root), before)
            decoded = Via.read_all(read(package.root).section("pins"))
            self.assertEqual(tuple(item.document() for item in decoded), (self.via.document(),))

    def test_legacy_via_identity_is_read_but_not_republished(self):
        package = self.sources.write(self.root / "source", self.root / "state")
        pins_section = next(section for section in package.sections if section.name == "pins")
        source_path = pins_section.path
        assert source_path is not None
        document = pins_section.document
        legacy_row = (
            self.via.document()
            .with_field("id", self.via.id.value)
            .with_field("index", self.via.index)
        )
        source_path.write_text(dumps(document.with_field("vias", (legacy_row,))), encoding="utf-8")
        legacy = read(package.root)
        via = Via.read_all(legacy.section("pins"))[0]
        self.assertEqual(via.id, self.via.id)
        self.assertEqual(via.index, self.via.index)
        migrated = Sources.resolved(legacy).write(self.root / "migrated", self.root / "state")
        migrated_row = sequence(migrated.section("pins").require("vias"))[0]
        self.assertNotIn("id", dict(migrated_row.entries))
        self.assertNotIn("index", dict(migrated_row.entries))
        self.assertEqual(Via.read_all(migrated.section("pins"))[0].document(), self.via.document())

    def test_duplicate_factual_vias_preserve_multiplicity_and_ambiguous_targets_fail(self):
        duplicates = tuple(
            replace(self.via, id=EntityId(f"via:duplicate:{ordinal}")) for ordinal in range(10)
        )
        package = replace(self.sources, vias=duplicates).write(
            self.root / "duplicates", self.root / "state"
        )
        self.assertEqual(len(sequence(package.section("pins").require("vias"))), 10)

        from plaineda.footprint.contacts import via_source_reference

        definition = Definition("OWNER_TAG", "STRING", ("vias",), False, "", None, None)
        target = via_source_reference(duplicates[0], self.base.padstacks)
        ambiguous = replace(
            self.sources,
            vias=duplicates[:2],
            definitions=(definition,),
            assignments=(Assignment(target, "OWNER_TAG", "selected"),),
        )
        with self.assertRaisesRegex(PlainEDAError, "uniquely"):
            ambiguous.write(self.root / "ambiguous", self.root / "state")

    def test_unique_legacy_owner_target_migrates_to_factual_source_reference(self):
        from plaineda.footprint.contacts import via_source_reference

        definition = Definition("OWNER_TAG", "STRING", ("vias",), False, "", None, None)
        source = replace(
            self.sources,
            definitions=(definition,),
            assignments=(Assignment(self.via.id.value, "OWNER_TAG", "selected"),),
        )
        properties = dict(source.documents())["properties"]
        assignment = table(sequence(properties.require("assignments"))[0])
        self.assertEqual(
            assignment.require("target"), via_source_reference(self.via, source.padstacks)
        )
        self.assertNotEqual(assignment.require("target"), self.via.id.value)

    def test_via_context_in_max_remains_read_only_and_separate_from_pins(self):
        empty = Artwork("artwork:free", self.sources.units, (), "PACKAGE GEOMETRY/ASSEMBLY_TOP")
        package = replace(
            self.sources, artworks=(empty,), vias=(replace(self.via, rotation=D(90)),)
        ).write(self.root / "source", self.root / "state")
        path = next(path for path, art in package.artworks if art.layer == empty.layer)
        before = content_digest(package.root)
        session = open_session(path, owner=package.root)
        helpers = {row.require("id"): row for row in session.helpers}
        via_helpers = [row for key, row in helpers.items() if key.startswith("via-via:runtime:")]
        self.assertEqual(len(via_helpers), 1)
        self.assertNotIn("pin-via:test", helpers)
        self.assertIn("Via PDM_PAD at (0.25, -0.5)", via_helpers[0].require("label"))
        self.assertTrue(all(row.get("readonly") is True for row in helpers.values()))
        self.assertTrue(
            any(
                str(row.get("label")).startswith("Via PDM_PAD at (0.25, -0.5) · TOP")
                for row in helpers.values()
            )
        )
        placed = [row for row in helpers.values() if row.get("type") == "geometry"]
        self.assertEqual(len(placed), 1)
        geometry = entity_from_data(table(placed[0].require("entity"))).geometry
        self.assertEqual(geometry, Circle(Point(D("1.5"), D("-2")), D(2)))
        self.assertEqual(content_digest(package.root), before)
        # Source ownership stays in contacts; the selected artwork is still empty.
        self.assertEqual(session.baseline.entities, ())


if __name__ == "__main__":
    unittest.main()
