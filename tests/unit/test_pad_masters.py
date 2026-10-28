"""Named pad geometry has one owner, editable source and explicit dependencies."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, sequence, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Arc, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.footprint.contacts import NamedFigure, Padstack
from plaineda.footprint.masters import translate
from plaineda.footprint.package import read
from plaineda.native.allegro.master_compiler import plan as master_plan
from plaineda.native.allegro.source_comparator import masters
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class PadMasterTests(unittest.TestCase):
    def test_simple_master_plan_omits_private_identity_transport(self):
        with temporary_directory() as root:
            footprint = sources().write(root / "sources", root / "state")

        program = master_plan(footprint, footprint.masters[0])

        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertNotIn("axlDBCreatePropDictEntry", program)

    def test_master_entity_property_uses_semantic_owner_transport(self):
        with temporary_directory() as root:
            footprint = sources().write(root / "sources", root / "state")

        master = footprint.masters[0]
        entity = replace(
            master.artwork.entities[0], properties=table(freeze({"REVIEW": "visible"}))
        )
        keyed_master = replace(
            master, artwork=replace(master.artwork, entities=(entity,))
        )

        program = master_plan(footprint, keyed_master)

        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertNotIn("axlDBCreatePropDictEntry", program)

    def test_registration_translation_preserves_arcs_when_endpoint_crosses_old_center(self):
        original = GeometryPath((Arc(Point(D(2), D(0)), Point(D(0), D(2)), Point(D(0), D(0))),))
        moved = translate(original, Point(D(-2), D(0)))
        self.assertEqual(
            moved, GeometryPath((Arc(Point(D(0), D(0)), Point(D(-2), D(2)), Point(D(-2), D(0))),))
        )
        self.assertEqual(translate(moved, Point(D(2), D(0))), original)

    def test_portable_sources_reference_editable_geometry_without_duplicate_dimensions(self):
        with temporary_directory() as root:
            source = sources()
            package = source.write(root / "sources", root / "state")
            self.assertEqual(
                tuple(
                    artwork_io.source_data(master.artwork, preserve_id=True)
                    for master in package.masters
                ),
                tuple(
                    artwork_io.source_data(master.artwork, preserve_id=True)
                    for master in source.masters
                ),
            )
            self.assertEqual(package.artworks, ())
            recipe = Padstack.read(package.padstacks[0].document)
            self.assertEqual(recipe.document(), source.padstacks[0].document())
            for row in sequence(recipe.document().require("pads")):
                self.assertIsNotNone(table(row).get("master"))
                if table(row).require("shape") == "SHAPE":
                    self.assertIsNone(table(row).get("width"))
                    self.assertIsNone(table(row).get("height"))
                else:
                    self.assertEqual(table(row).require("width"), D(6))
                    self.assertEqual(table(row).require("height"), D(6))
            self.assertTrue(all(p.suffix in {".toml"} for p, _ in package.inputs if p.is_file()))
            self.assertEqual(package.semantic_digest, read(package.root).semantic_digest)

    def test_artwork_edits_change_the_master_and_semantic_digest(self):
        with temporary_directory() as root:
            source = sources()
            package = source.write(root / "sources", root / "state")
            old_digest = package.semantic_digest
            section = next(item for item in package.sections if item.name == "artwork")
            path = dict(section.resources)[source.masters[0].artwork.id]
            master = source.masters[0]
            outer = master.artwork.entities[0]
            edited = replace(outer, geometry=replace(outer.geometry, center=Point(D(1), D(2))))
            artwork_io.write(path, replace(master.artwork, entities=(edited,)), preserve_id=True)
            actual = read(package.root)
            self.assertNotEqual(old_digest, actual.semantic_digest)
            self.assertEqual(
                artwork_io.source_data(actual.masters[0].artwork),
                artwork_io.source_data(replace(master.artwork, entities=(edited,))),
            )
            self.assertEqual(actual.padstacks, package.padstacks)

    def test_missing_kind_mismatched_and_duplicate_masters_preserve_the_destination(self):
        with temporary_directory() as root:
            source = sources()
            package = source.write(root / "sources", root / "state")
            fingerprint = content_digest(package.root)
            recipe = source.padstacks[0]
            unknown = replace(recipe.pads[0], detail=NamedFigure(EntityId("master:missing")))
            wrong_kind = replace(recipe.pads[0], detail=NamedFigure(source.masters[1].id))
            for invalid in (
                replace(source, masters=()),
                replace(source, masters=source.masters + (source.masters[0],)),
                replace(source, padstacks=(replace(recipe, pads=(unknown,)),)),
                replace(source, padstacks=(replace(recipe, pads=(wrong_kind,)),)),
            ):
                with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                    invalid.write(package.root, root / "state", replace=True)
                self.assertEqual(content_digest(package.root), fingerprint)

    def test_independent_judge_rejects_changed_geometry_name_kind_or_membership(self):
        values = sources().masters
        self.assertEqual(masters(values, values), ())
        first = values[0]
        entity = first.artwork.entities[0]
        edited = replace(entity, geometry=replace(entity.geometry, radius=D(4)))
        for actual in (
            values[:-1],
            values[::-1],
            (replace(first, name="ANOTHER"), values[1]),
            (replace(first, kind="FLASH"), values[1]),
            (replace(first, artwork=replace(first.artwork, entities=(edited,))), values[1]),
        ):
            with self.subTest(actual=actual), self.assertRaises(PlainEDAError):
                masters(values, actual)


if __name__ == "__main__":
    unittest.main()
