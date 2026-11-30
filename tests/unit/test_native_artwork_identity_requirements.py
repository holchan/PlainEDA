"""Keep semantic owner aliases separate from exact-curve native witnesses."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Arc, Artwork, Circle, Cubic, Entity, Kind, Path, Point
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.properties import Assignment
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.artwork_plan import plan
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.identity_requirements import artwork_ids, curve_witness_ids
from tests.support import temporary_directory


class NativeArtworkIdentityRequirementsTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.circle = Entity(
            EntityId("entity:circle"),
            Kind.CIRCLE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Circle(Point(D(1), D(2)), D("0.5")),
        )
        self.source = Sources.empty(EntityId("footprint:identity"), "Identity", self.units)

    def footprint(self, artworks):
        with temporary_directory() as root:
            authored = replace(self.source, artworks=tuple(artworks))
            return authored.write(root / "source", root / "state")

    def test_unowned_circle_needs_no_identity_in_plan(self):
        artwork = Artwork(self.circle.layer, self.units, (self.circle,), self.circle.layer)
        footprint = self.footprint((artwork,))

        self.assertEqual(artwork_ids(footprint, (), ()), frozenset())
        "\n".join(plan(((FilePath("artwork.toml"), artwork),), self.units))

    def test_legacy_document_key_does_not_require_occurrence_identity(self):
        legacy = Artwork("artwork:3069cedc169457350709ae47", self.units, (self.circle,))
        footprint = self.footprint((legacy,))

        self.assertEqual(artwork_ids(footprint, (), ()), frozenset())
        "\n".join(plan(((FilePath("legacy.toml"), legacy),), self.units))

    def test_property_and_constraint_targets_use_ephemeral_owner_handles(self):
        artwork = Artwork(self.circle.layer, self.units, (self.circle,), self.circle.layer)
        footprint = self.footprint((artwork,))
        entity = footprint.artworks[0][1].entities[0]
        self.assertIsNone(entity.id)
        entity_id = artwork_handle(entity)
        prop = Assignment(entity_id, "REVIEW", "visible")
        constraint = ConstraintAssignment(entity_id, EntityId("constraint:owner"))

        self.assertEqual(artwork_ids(footprint, (prop,), ()), frozenset({entity_id}))
        self.assertEqual(artwork_ids(footprint, (), (constraint,)), frozenset({entity_id}))
        self.assertEqual(curve_witness_ids((self.circle,), self.units), frozenset())
        "\n".join(
            plan(
                ((FilePath("artwork.toml"), artwork),),
                self.units,
            )
        )

    def test_named_net_membership_needs_no_occurrence_identity(self):
        entity = replace(
            self.circle,
            id=EntityId("entity:gnd-shape"),
            kind=Kind.SHAPE,
            layer="ETCH/TOP",
            filled=True,
            net="GND",
        )
        artwork = Artwork("ETCH/TOP", self.units, (entity,), "ETCH/TOP")
        authored = replace(
            self.source,
            artworks=(artwork,),
            electrical=Electrical((Net(EntityId("net:gnd"), "GND"),)),
        )
        with temporary_directory() as root:
            footprint = authored.write(root / "source", root / "state")

        self.assertIsNone(footprint.artworks[0][1].entities[0].id)
        self.assertEqual(footprint.artworks[0][1].entities[0].net, "GND")
        self.assertEqual(artwork_ids(footprint, (), ()), frozenset())
        self.assertEqual(curve_witness_ids((entity,), self.units), frozenset())
        "\n".join(
            plan(
                ((FilePath("artwork.toml"), artwork),),
                self.units,
            )
        )

    def test_unowned_shape_void_pair_uses_native_containment_without_ids(self):
        owner = Entity(
            EntityId("entity:plain-owner"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
        )
        hole = Entity(
            EntityId("entity:plain-void"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D("0.5")),
            parent=owner.id.value,
        )
        artwork = Artwork("ETCH/TOP", self.units, (owner, hole), "ETCH/TOP")
        footprint = self.footprint((artwork,))

        self.assertEqual(artwork_ids(footprint, (), ()), frozenset())
        program = "\n".join(plan(((FilePath("artwork.toml"), artwork),), self.units))
        self.assertIn("pedaShape->voids", program)

    def test_void_and_property_owners_need_no_persisted_identity(self):
        owner = Entity(
            EntityId("entity:owner"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
            properties=Table((("REVIEW", "visible"),)),
        )
        hole = Entity(
            EntityId("entity:void"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D("0.5")),
            parent=owner.id.value,
        )
        artwork = Artwork("ETCH/TOP", self.units, (owner, hole), "ETCH/TOP")
        footprint = self.footprint((artwork,))
        self.assertTrue(all(entity.id is None for entity in footprint.artworks[0][1].entities))

        self.assertEqual(artwork_ids(footprint, (), ()), frozenset())
        self.assertEqual(curve_witness_ids((owner, hole), self.units), frozenset())
        "\n".join(
            plan(
                ((FilePath("artwork.toml"), artwork),),
                self.units,
            )
        )

    def test_single_quarter_arc_plans_as_arc_but_refuses_line_semantics(self):
        geometry = Path((Arc(Point(D(1), D(0)), Point(D(0), D(1)), Point(D(0), D(0))),))
        arc = replace(self.circle, kind=Kind.ARC, geometry=geometry, width=D("0.1"))
        artwork = Artwork(arc.layer, self.units, (arc,), arc.layer)
        program = "\n".join(plan(((FilePath("arc.toml"), artwork),), self.units))
        self.assertIn("axlPathArcCenter", program)
        with self.assertRaises(PlainEDAError) as caught:
            plan(
                (
                    (
                        FilePath("line.toml"),
                        replace(artwork, entities=(replace(arc, kind=Kind.LINE),)),
                    ),
                ),
                self.units,
            )
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        self.assertEqual(caught.exception.diagnostic.location, f"LINE on {arc.layer}")

    def test_exact_curve_aliases_are_not_persisted_as_native_properties(self):
        arc_line = Entity(
            EntityId("entity:arc-line"),
            Kind.LINE,
            self.circle.layer,
            Path((Arc(Point(D(1), D(0)), Point(D(0), D(1)), Point(D(0), D(0))),)),
        )
        cubic_line = Entity(
            EntityId("entity:cubic-line"),
            Kind.LINE,
            self.circle.layer,
            Path(
                (
                    Cubic(
                        Point(D(0), D(0)),
                        Point(D(1), D(2)),
                        Point(D(2), D(2)),
                        Point(D(3), D(0)),
                    ),
                )
            ),
        )
        canonical = Artwork(
            self.circle.layer, self.units, (arc_line, cubic_line), self.circle.layer
        )
        footprint = self.footprint((canonical,))
        actual_entities = footprint.artworks[0][1].entities
        self.assertTrue(all(entity.id is None for entity in actual_entities))
        self.assertEqual(
            artwork_ids(footprint, (), ()),
            frozenset(),
        )
        self.assertEqual(
            curve_witness_ids(actual_entities, self.units),
            frozenset(),
        )
        self.assertEqual(
            artwork_ids(footprint, (), ()),
            frozenset(),
        )
        cubic_artwork = Artwork(self.circle.layer, self.units, (cubic_line,), self.circle.layer)
        program = "\n".join(
            plan(((FilePath("artwork.toml"), cubic_artwork),), self.units, D("0.001"))
        )
        self.assertIn("axlPathLine", program)
        self.assertEqual(curve_witness_ids((cubic_line,), self.units), frozenset())
        with self.assertRaises(PlainEDAError):
            plan(
                (
                    (
                        FilePath("artwork.toml"),
                        Artwork(self.circle.layer, self.units, (arc_line,), self.circle.layer),
                    ),
                ),
                self.units,
            )

        canonical_actual = footprint.artworks[0][1]
        legacy = replace(canonical_actual, id="artwork:legacy-document", layer="")
        legacy_footprint = replace(footprint, artworks=((FilePath("legacy.toml"), legacy),))
        self.assertEqual(
            artwork_ids(legacy_footprint, (), ()),
            frozenset(),
        )


if __name__ == "__main__":
    unittest.main()
