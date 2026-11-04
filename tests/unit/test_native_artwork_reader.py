"""Read actual artwork, preserve multiplicity without occurrence IDs, and refuse unmodeled state."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from types import SimpleNamespace

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Path, Point
from plaineda.native.allegro import (
    artwork_reader,
    artwork_verifier,
    metadata,
    source_comparator,
)
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.fixtures.native_legacy_state import encode_legacy_state, legacy_curve_carrier


def fields(**values):
    return Fields(tuple(sorted(values.items())))


class NativeArtworkReaderTests(unittest.TestCase):
    def setUp(self):
        self.artifact = EntityId("footprint:test")
        self.units = Units("mm", 4)
        self.root = NativeObject("root", fields(objType="design", symdefs=None), None)

    def line(
        self,
        locator="line",
        end=1,
        identity="",
        layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
        properties=None,
    ):
        return NativeObject(
            locator,
            fields(
                objType="line",
                layer=layer,
                startEnd=((D(0), D(0)), (D(end), D(0))),
                width=D("0.1"),
                net=None,
            ),
            properties if properties is not None else (
                (("PLAINEDA_ENTITY_ID", identity),) if identity else None
            ),
        )

    def observation(self, *objects, frame=None, inventory=()):
        owned_inventory = ("plaineda_state", encode_legacy_state(frame)) if frame else None
        return Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (self.root, *objects),
            (),
            (),
            (*((owned_inventory,) if owned_inventory else ()), *inventory),
        )

    def test_property_values_are_typed_before_identity_free_owner_matching(self):
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        definition = ("name", "OWNER_REAL", "dataType", "REAL", "units", "ratio")
        first = self.line("first", properties=(("OWNER_REAL", "1.25 ratio"),))
        second = self.line("second", properties=(("OWNER_REAL", "2.5 ratio"),))
        observed = self.observation(
            second,
            first,
            inventory=(("property_definitions", (definition,)),),
        )
        snapshot = artwork_reader.read(observed, self.units, self.artifact)
        source_entities = (
            Entity(
                EntityId("entity:owner-one"),
                Kind.LINE,
                layer,
                Path((Line(Point(D(0), D(0)), Point(D(1), D(0))),)),
                D("0.1"),
                properties=Table((("OWNER_REAL", D("1.25")),)),
            ),
            Entity(
                EntityId("entity:owner-two"),
                Kind.LINE,
                layer,
                Path((Line(Point(D(0), D(0)), Point(D(1), D(0))),)),
                D("0.1"),
                properties=Table((("OWNER_REAL", D("2.5")),)),
            ),
        )
        source = Artwork(layer, self.units, source_entities, layer)

        self.assertEqual(
            {entity.properties for entity in snapshot.documents[0].entities},
            {entity.properties for entity in source_entities},
        )
        self.assertEqual(source_comparator.artwork(source, snapshot.documents[0]), ())

    def test_geometry_grid_reporting_noise_does_not_hide_a_real_subgrid_edit(self):
        for end in (D("1.0000000000000002"), D("1.0000000000000000")):
            decoded = artwork_reader.read(
                self.observation(self.line(end=end)), self.units, self.artifact
            )
            self.assertEqual(decoded.documents[0].entities[0].geometry.segments[0].end.x, D(1))
        for end in (D("1.00001"), D("1.000049"), D("1.000051")):
            with self.subTest(end=end), self.assertRaises(PlainEDAError) as caught:
                artwork_reader.read(self.observation(self.line(end=end)), self.units, self.artifact)
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_VALUE_OFF_GRID")

    def test_native_observations_have_no_occurrence_ids_and_keep_multiplicity(self):
        a, b = self.line("A"), self.line("B", end=2)
        first = artwork_reader.read(
            self.observation(a, b, self.line("C")), self.units, self.artifact
        )
        second = artwork_reader.read(
            self.observation(replace(b, locator="X"), replace(a, locator="Y"), self.line("Z")),
            self.units,
            self.artifact,
        )
        self.assertEqual(
            artwork_io.source_data(first.documents[0]),
            artwork_io.source_data(second.documents[0]),
        )
        self.assertEqual(source_comparator.artwork(first.documents[0], second.documents[0]), ())
        self.assertEqual(len(first.documents[0].entities), 3)
        self.assertTrue(all(entity.id is None for entity in first.documents[0].entities))
        self.assertEqual(first.members, frozenset(("A", "B", "C")))

    def test_native_readback_matches_without_private_ids_and_keeps_duplicates(self):
        source_entities = tuple(
            Entity(
                EntityId(f"entity:source-{index}"),
                Kind.LINE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                Path((Line(Point(D(0), D(0)), Point(D(1), D(0))),)),
                D("0.1"),
            )
            for index in range(2)
        )
        source = Artwork(
            "artwork:3069cedc169457350709ae47",
            self.units,
            source_entities,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
        )
        first = artwork_reader.read(
            self.observation(self.line("DBID-1"), self.line("DBID-2")),
            self.units,
            self.artifact,
        )
        reopened = artwork_reader.read(
            self.observation(self.line("DBID-22"), self.line("DBID-21")),
            self.units,
            self.artifact,
        )
        footprint = SimpleNamespace(
            units=self.units,
            artworks=((FilePath("source.toml"), source),),
            id=self.artifact,
        )

        self.assertTrue(all(item.properties is None for item in self.observation(
            self.line("DBID-1"), self.line("DBID-2")
        ).objects[1:]))
        self.assertEqual(source_comparator.artwork(source, first.documents[0]), ())
        self.assertEqual(source_comparator.artwork(source, reopened.documents[0]), ())
        self.assertEqual(
            artwork_verifier.verify(
                footprint,
                self.observation(self.line("DBID-1"), self.line("DBID-2")),
                {},
                snapshot=first,
            ),
            (),
        )
        legacy_document = replace(
            first.documents[0],
            id="artwork:3069cedc169457350709ae47",
            layer="",
        )
        self.assertEqual(
            artwork_verifier.verify(
                footprint,
                self.observation(self.line("DBID-1"), self.line("DBID-2")),
                {},
                snapshot=replace(first, documents=(legacy_document,)),
            ),
            (),
        )
        one_missing = artwork_reader.read(
            self.observation(self.line("DBID-23")), self.units, self.artifact
        )
        with self.assertRaises(PlainEDAError):
            source_comparator.artwork(source, one_missing.documents[0])
        with self.assertRaises(PlainEDAError):
            artwork_verifier.verify(
                footprint,
                self.observation(self.line("DBID-23")),
                {},
                snapshot=one_missing,
            )

    def test_unscoped_extraction_uses_observed_layers_as_document_keys(self):
        decoded = artwork_reader.read(
            self.observation(
                self.line("ASSEMBLY", layer="PACKAGE GEOMETRY/ASSEMBLY_TOP"),
                self.line("SILK", layer="PACKAGE GEOMETRY/SILKSCREEN_TOP"),
            ),
            self.units,
            self.artifact,
        )

        self.assertEqual(
            tuple(document.id for document in decoded.documents),
            ("PACKAGE GEOMETRY/ASSEMBLY_TOP", "PACKAGE GEOMETRY/SILKSCREEN_TOP"),
        )
        self.assertTrue(all(document.layer == document.id for document in decoded.documents))

    def test_native_path_with_one_arc_keeps_arc_semantics(self):
        segment = NativeObject(
            "arc",
            fields(
                objType="arc",
                layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
                startEnd=((D(1), D(0)), (D(0), D(1))),
                xy=(D(0), D(0)),
                width=D("0.1"),
                isClockwise=False,
                isCircle=False,
            ),
            None,
        )
        parent = NativeObject(
            "path",
            fields(
                objType="path",
                layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
                segments=(Foreign("arc"),),
            ),
            None,
        )
        snapshot = artwork_reader.read(self.observation(parent, segment), self.units, self.artifact)
        self.assertEqual(snapshot.documents[0].entities[0].kind, Kind.ARC)

    def test_live_edit_keeps_identity_and_empty_document_membership_without_cached_geometry(self):
        frame = metadata.Frame(
            metadata.Catalog(
                self.artifact,
                "Test",
                (
                    metadata.ArtworkIdentity(EntityId("artwork:empty"), ()),
                    metadata.ArtworkIdentity(
                        EntityId("artwork:edited"),
                        (metadata.ArtworkMember(EntityId("entity:line"), Kind.LINE),),
                    ),
                ),
                (),
                (),
                (),
                (),
            ),
            legacy_curve_carrier((), self.units),
        )
        source = self.observation(self.line(identity="entity:line"), frame=frame)
        first = artwork_reader.read(source, self.units, self.artifact)
        edited = artwork_reader.read(
            self.observation(self.line(end=3, identity="entity:line"), frame=frame),
            self.units,
            self.artifact,
        )
        self.assertEqual(len(edited.documents[0].entities), 0)
        self.assertEqual(first.documents[1].entities[0].id, edited.documents[1].entities[0].id)
        self.assertNotEqual(
            first.documents[1].entities[0].geometry, edited.documents[1].entities[0].geometry
        )
        deleted = artwork_reader.read(self.observation(frame=frame), self.units, self.artifact)
        self.assertTrue(all(not document.entities for document in deleted.documents))
        with self.assertRaises(PlainEDAError):
            artwork_reader.read(source, self.units, EntityId("footprint:other"))

    def test_variable_path_widths_survive_while_duplicate_ids_and_boundary_properties_fail(self):
        a = self.line("A", identity="entity:one")
        with self.assertRaises(PlainEDAError):
            artwork_reader.read(
                self.observation(a, replace(a, locator="B")), self.units, self.artifact
            )
        a = self.line("A")
        b = replace(
            self.line("B"),
            attributes=fields(
                **dict(self.line("B").attributes.entries)
                | {"startEnd": ((D(1), D(0)), (D(2), D(0))), "width": D("0.2")}
            ),
        )
        path = NativeObject(
            "path",
            fields(
                objType="path",
                layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
                segments=(Foreign("A"), Foreign("B")),
                net=None,
            ),
            None,
        )
        decoded = artwork_reader.read(self.observation(path, a, b), self.units, self.artifact)
        entity = decoded.documents[0].entities[0]
        self.assertEqual(entity.segment_widths, (D("0.1"), D("0.2")))
        self.assertEqual(entity.width, D("0.1"))
        b = replace(
            b,
            attributes=fields(**dict(b.attributes.entries) | {"width": D("0.1")}),
            properties=(("AUTHOR", "text"),),
        )
        with self.assertRaises(PlainEDAError):
            artwork_reader.read(self.observation(path, a, b), self.units, self.artifact)


if __name__ == "__main__":
    unittest.main()
