"""Editing choices follow shared source ownership and never change the sources."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.artwork_context import context as editing_context
from plaineda.footprint.artwork_context import validate_role
from plaineda.footprint.technology import DrawingLayer, Technology
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class ArtworkContextTests(unittest.TestCase):
    def test_master_choices_use_manifest_names_roles_and_shared_topology_rules(self):
        with temporary_directory() as root:
            authored = sources()
            package = authored.write(root / "sources", root / "state")
            before = content_digest(package.root)
            resources = dict(
                next(section for section in package.sections if section.name == "artwork").resources
            )
            for master in authored.masters:
                context = editing_context(
                    resources[master.artwork.id], master.artwork, owner=package.root
                )
                self.assertEqual(context.label, master.name)
                self.assertEqual(context.role, master.kind)
                self.assertEqual(context.data().get("document"), master.artwork.id)
                self.assertEqual(context.layers, ("ETCH/TOP",))
                self.assertEqual(context.nets, ())
                self.assertNotIn(Kind.LINE, context.kinds)
                validate_role(master.artwork, context.role, context.name)
                entity = master.artwork.entities[0]
                changed = replace(entity, layer="PACKAGE GEOMETRY/ASSEMBLY_TOP")
                with self.assertRaises(PlainEDAError):
                    validate_role(
                        replace(master.artwork, entities=(changed,)), context.role, context.name
                    )
            self.assertEqual(content_digest(package.root), before)

    def test_free_artwork_sees_unused_registered_layers_and_standalone_has_simple_defaults(self):
        with temporary_directory() as root:
            base = sources()
            entity = Entity(
                EntityId("entity:free"),
                Kind.CIRCLE,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                Circle(Point(D(0), D(0)), D(1)),
            )
            document = Artwork("artwork:free", base.units, (entity,))
            authored = replace(
                base,
                artworks=(document,),
                technology=Technology(
                    (DrawingLayer(EntityId("layer:private"), 0, "PACKAGE GEOMETRY/PRIVATE"),), ()
                ),
            )
            package = authored.write(root / "source", root / "state")
            path = package.artworks[0][0]
            context = editing_context(path, document, owner=package.root)
            self.assertIn("PACKAGE GEOMETRY/PRIVATE", context.layers)
            self.assertEqual(context.artifact, package.id.value)
            detached = root / "detached.toml"
            artwork_io.write(detached, document)
            standalone = editing_context(detached, document)
            self.assertEqual(standalone.artifact, "")
            self.assertEqual(standalone.role, "ARTWORK")
            self.assertEqual(standalone.label, "detached")


if __name__ == "__main__":
    unittest.main()
