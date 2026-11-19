"""Native proof for names, structural stackup order and derived companion layers."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.contacts import Padstack, Pin
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import Technology
from plaineda.native.allegro import technology as native_technology
from plaineda.native.allegro.build import build
from plaineda.native.allegro.identities import entity_identity
from plaineda.native.allegro.observation import Fields, read
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read as read_sources
from tests.native.test_allegro_build import ROOT


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Requires Allegro.")
class TechnologySourceUXTests(unittest.TestCase):
    def test_native_xsection_layer_id_survives_reopen_and_source_only_rebuild(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"XSection CDS layer ID evidence: {root}", flush=True)
        physical = [
            {"kind": "SURFACE", "material": "AIR", "thickness": 0},
            {
                "kind": "CONDUCTOR",
                "name": "TOP",
                "material": "COPPER",
                "thickness": D("0.035"),
                "label": "T1",
                "typical_width": D("0.127"),
            },
            {"kind": "DIELECTRIC", "material": "FR-4", "thickness": D("0.2")},
            {
                "kind": "CONDUCTOR",
                "name": "BOTTOM",
                "material": "COPPER",
                "thickness": D("0.035"),
                "label": "B1",
                "typical_width": D("0.127"),
            },
            {"kind": "SURFACE", "material": "AIR", "thickness": 0},
        ]
        technology = Technology.read(
            table(
                freeze(
                    {
                        "schema": "plaineda/footprint-technology/1",
                        "layers": [],
                        "stackup": physical,
                    }
                )
            )
        )
        value = replace(
            Sources.empty(
                EntityId("xsection-cds-layer-id"),
                "XSection CDS layer ID",
                Units("mm", 4),
            ),
            technology=technology,
        )
        runtime = Runtime.discover(timeout=90)
        for generation in (1, 2):
            package = value.write(root / f"sources-{generation}", root / "state")
            result = build(package, root / f"result-{generation}.dra", root / "state", runtime)
            observed = read(result.diagnostics / "reopen/observation.sexp")
            xsections = dict(observed.inventory)["xsection_objects"]
            native_layers = tuple(observed.object(item.representation) for item in xsections)
            self.assertTrue(all(not entity_identity(item) for item in native_layers))
            expected = {layer.name: layer.label for layer in technology.stackup if layer.label}
            actual = {
                item.attributes.get("name"): item.attributes.get("layerId")
                for item in native_layers
                if item.attributes.get("name") in expected
            }
            self.assertEqual(actual, expected)
            if generation == 1:
                target = next(
                    item for item in native_layers if item.attributes.get("name") == "TOP"
                )
                changed_fields = dict(target.attributes.entries)
                changed_fields["layerId"] = "X1"
                changed_target = replace(
                    target, attributes=Fields(tuple(sorted(changed_fields.items())))
                )
                adversarial = replace(
                    observed,
                    objects=tuple(
                        changed_target if item.locator == target.locator else item
                        for item in observed.objects
                    ),
                )
                with self.assertRaises(PlainEDAError):
                    native_technology.verify(technology, value.units, adversarial)
            value = read_sources(observed, package.id, package.name).sources
            self.assertEqual(value.technology.document(), technology.document())

    def test_named_custom_layers_pad_mask_and_eleven_companions_survive_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Technology source UX evidence: {root}", flush=True)
        physical = [{"kind": "SURFACE", "material": "AIR", "thickness": 0}]
        for index, name in enumerate(("TOP", "INTERNAL_TEST", "BOTTOM")):
            if index:
                physical.append({"kind": "DIELECTRIC", "material": "FR-4", "thickness": D(".2")})
            physical.append(
                {
                    "kind": "CONDUCTOR",
                    "name": name,
                    "material": "COPPER",
                    "thickness": D(".035"),
                    "label": f"L{index + 1}",
                    "typical_width": D(".127"),
                }
            )
        physical.append({"kind": "SURFACE", "material": "AIR", "thickness": 0})
        technology = Technology.read(
            table(
                freeze(
                    {
                        "schema": "plaineda/footprint-technology/1",
                        "layers": [
                            {"name": "BOARD GEOMETRY/UX_NOTES", "kind": "NON_CONDUCTOR"},
                            {"name": "PIN/UX_MASK", "kind": "PAD_MASK"},
                        ],
                        "stackup": physical,
                    }
                )
            )
        )
        value = Sources.empty(
            EntityId("technology-source-ux"), "Technology source UX", Units("mm", 4)
        )
        recipe = Padstack.read(
            table(
                freeze(
                    {
                        "schema": "plaineda/footprint-padstack/1",
                        "id": "test-pad",
                        "name": "UX_TEST_PAD",
                        "usage": "SMD",
                        "drill": {"kind": "NONE"},
                        "pads": [
                            {
                                "selector": "TOP",
                                "category": "REGULAR",
                                "shape": "CIRCLE",
                                "diameter": 1,
                                "offset_x": 0,
                                "offset_y": 0,
                            },
                            {
                                "selector": "UX_MASK",
                                "category": "MASK",
                                "shape": "CIRCLE",
                                "diameter": D("1.2"),
                                "offset_x": 0,
                                "offset_y": 0,
                            },
                        ],
                    }
                )
            )
        )
        pins = Pin.read_all(
            table(
                freeze(
                    {
                        "schema": "plaineda/footprint-pins/1",
                        "pins": [
                            {
                                "id": "mechanical-pin",
                                "index": 0,
                                "kind": "MECHANICAL",
                                "padstack": "test-pad",
                                "x": 0,
                                "y": 0,
                                "rotation": 0,
                                "mirrored": False,
                            },
                        ],
                    }
                )
            )
        )
        value = replace(
            value,
            technology=technology,
            artworks=(
                Artwork(
                    "art",
                    value.units,
                    (
                        Entity(
                            EntityId("body"),
                            Kind.CIRCLE,
                            "BOARD GEOMETRY/UX_NOTES",
                            Circle(Point(D(0), D(0)), D(1)),
                            D(".1"),
                        ),
                    ),
                ),
            ),
            padstacks=(recipe,),
            pins=pins,
        )
        runtime = Runtime.discover(timeout=90)
        for generation in (1, 2):
            package = value.write(root / f"sources-{generation}", root / "state")
            result = build(package, root / f"result-{generation}.dra", root / "state", runtime)
            observed = read(result.diagnostics / "reopen/observation.sexp")
            xsections = dict(observed.inventory)["xsection_objects"]
            self.assertTrue(
                all(
                    not entity_identity(observed.object(item.representation))
                    for item in xsections
                )
            )
            decoded = read_sources(observed, package.id, package.name).sources
            self.assertEqual(decoded.technology.document(), technology.document())
            inventory = dict(observed.inventory)
            layers = {row[0]: row[1] for row in inventory["layers"]}
            for name in (
                "ETCH",
                "PIN",
                "VIA CLASS",
                "DRC ERROR CLASS",
                "ROUTE KEEPOUT",
                "VIA KEEPOUT",
                "ANTI ETCH",
                "BOUNDARY",
                "CONSTRAINT REGION",
                "PLAN",
                "CAVITY",
            ):
                with self.subTest(generation=generation, native_class=name):
                    self.assertIn("INTERNAL_TEST", layers[name])
            self.assertEqual(
                {layer.name for layer in decoded.technology.layers},
                {"BOARD GEOMETRY/UX_NOTES", "PIN/UX_MASK"},
            )
            value = decoded
