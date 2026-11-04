"""Electrical kind remains explicit even when no net has been assigned."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from unittest.mock import Mock

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Path, Point
from plaineda.footprint.electrical import Electrical, Net
from plaineda.native.allegro import artwork_plan, artwork_reader, artwork_verifier
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class UnassignedClineTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.entity = Entity(
            EntityId("entity:unassigned"),
            Kind.CLINE,
            "ETCH/TOP",
            Path((Line(Point(D(0), D(0)), Point(D(1), D(0))),)),
            D("0.2"),
        )
        self.artwork = Artwork(self.entity.layer, self.units, (self.entity,), self.entity.layer)
        self.item = NativeObject(
            "path",
            Fields(
                tuple(
                    sorted(
                        {
                            "objType": "line",
                            "layer": "ETCH/TOP",
                            "isEtch": True,
                            "startEnd": ((D(0), D(0)), (D(1), D(0))),
                            "width": D("0.2"),
                            "net": None,
                        }.items()
                    )
                )
            ),
            None,
        )
        self.root = NativeObject("root", Fields((("objType", "design"), ("symdefs", None))), None)
        self.observed = Observation("root", ("SYMBOL", "PACKAGE"), (self.root, self.item), (), ())

    def verify(self, item, *extra):
        footprint = Mock(
            id=EntityId("footprint:unassigned"),
            units=self.units,
            artworks=((FilePath("artwork.toml"), self.artwork),),
        )
        return artwork_verifier.verify(
            footprint,
            replace(self.observed, objects=(self.root, item, *extra)),
            {self.entity.id.value: item},
        )

    def test_source_roundtrip_and_native_reader_retain_unassigned_electrical_kind(self):
        with temporary_directory() as root:
            path = root / "electrical.toml"
            artwork_io.write(path, self.artwork)
            self.assertEqual(
                artwork_io.source_data(artwork_io.read(path)),
                artwork_io.source_data(self.artwork),
            )
        source = artwork_reader.read(self.observed, self.units, EntityId("footprint:unassigned"))
        self.assertEqual(source.documents[0].entities[0].kind, Kind.CLINE)
        self.assertEqual(source.documents[0].entities[0].net, "")
        with self.assertRaises(PlainEDAError):
            replace(self.entity, layer="PACKAGE GEOMETRY/ASSEMBLY_TOP")

    def test_independent_gate_rejects_drawing_conversion_and_unrequested_net(self):
        self.assertEqual(self.verify(self.item), ())
        with self.assertRaises(PlainEDAError) as caught:
            self.verify(
                replace(
                    self.item,
                    attributes=Fields(
                        tuple(
                            sorted((dict(self.item.attributes.entries) | {"isEtch": None}).items())
                        )
                    ),
                )
            )
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_KIND_MISMATCH")
        net = NativeObject("net", Fields((("name", "UNREQUESTED"), ("objType", "net"))), None)
        connected = replace(
            self.item,
            attributes=Fields(
                tuple(
                    sorted((dict(self.item.attributes.entries) | {"net": Foreign("net")}).items())
                )
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            self.verify(connected, net)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_NET_MISMATCH")

    def test_named_net_uses_native_constructor_without_persisted_identity(self):
        program = "\n".join(
            artwork_plan.plan(((FilePath("artwork.toml"), self.artwork),), self.units)
        )
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn(
            f'(setarray pedaEntities "{artwork_handle(self.entity)}" pedaObject)', program
        )
        named = replace(self.artwork, entities=(replace(self.entity, net="GND"),))
        program = "\n".join(artwork_plan.plan(((FilePath("artwork.toml"), named),), self.units))
        self.assertIn('"ETCH/TOP" "GND" nil))', program)
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)

    def test_named_net_must_be_declared_before_package_materialization(self):
        named = replace(self.artwork, entities=(replace(self.entity, net="GND"),))
        authored = replace(sources(), masters=(), padstacks=(), artworks=(named,))
        with temporary_directory() as root:
            with self.assertRaises(PlainEDAError) as caught:
                authored.write(root / "invalid", root / "state")
            self.assertEqual(caught.exception.diagnostic.code, "NET_NOT_FOUND")
            valid = replace(authored, electrical=Electrical((Net(EntityId("net:gnd"), "GND"),)))
            valid.write(root / "valid", root / "state")
