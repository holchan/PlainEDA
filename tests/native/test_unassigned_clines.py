"""Unassigned electrical paths retain identity, strokes and kind through two native builds."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from uuid import uuid4

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Arc, Artwork, Entity, Kind, Line, Path, Point
from plaineda.footprint.contacts import Drill, Pad, Padstack
from plaineda.footprint.technology import PhysicalLayer, Technology
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import artwork as verify_artwork
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeUnassignedClineTests(unittest.TestCase):
    def test_unassigned_paths_and_inner_pad_span_in_four_units_and_two_generations(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Unassigned CLINE evidence: {root}", flush=True)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]

                def point(x, y, scale=factor):
                    return Point(D(x) * scale, D(y) * scale)

                first = Entity(
                    EntityId("entity:unassigned"),
                    Kind.CLINE,
                    "ETCH/TOP",
                    Path((Line(point(0, 0), point(2, 0)), Line(point(2, 0), point(2, 2)))),
                    factor / 10,
                    segment_widths=(factor / 10, D(0)),
                )
                separate = Entity(
                    EntityId("entity:separate"),
                    Kind.CLINE,
                    "ETCH/TOP",
                    Path((Line(point(3, 2), point(4, 2)),)),
                    factor / 10,
                )
                arc = Entity(
                    EntityId("entity:arc"),
                    Kind.CLINE,
                    "ETCH/TOP",
                    Path((Arc(point(-3, 0), point(-2, 1), point(-3, 1), False),)),
                    factor / 10,
                )
                drawing = replace(
                    separate,
                    id=EntityId("entity:drawing"),
                    kind=Kind.LINE,
                    geometry=Path((Line(point(0, -2), point(2, -2)),)),
                )
                units = Units(unit, accuracy)
                layers = [
                    PhysicalLayer(EntityId("layer:surface-top"), 0, "SURFACE", "", "AIR", D(0))
                ]
                for index, name in enumerate(("TOP", "L2_SIG", "L3_SIG", "BOTTOM")):
                    if index:
                        layers.append(
                            PhysicalLayer(
                                EntityId(f"layer:d-{index}"),
                                len(layers),
                                "DIELECTRIC",
                                "",
                                "FR-4",
                                factor / 5,
                            )
                        )
                    layers.append(
                        PhysicalLayer(
                            EntityId(f"layer:c-{index}"),
                            len(layers),
                            "CONDUCTOR",
                            name,
                            "COPPER",
                            factor / 20,
                        )
                    )
                layers.append(
                    PhysicalLayer(
                        EntityId("layer:surface-bottom"), len(layers), "SURFACE", "", "AIR", D(0)
                    )
                )
                recipe = Padstack(
                    EntityId("padstack:inner"),
                    "INNER_PIN",
                    "THROUGH_PIN",
                    Drill("CIRCLE_DRILL", factor / 2, factor / 2, "PLATED", point(0, 0)),
                    tuple(
                        Pad(name, "REGULAR", "CIRCLE", factor, factor, point(0, 0))
                        for name in ("L2_SIG", "L3_SIG")
                    ),
                )
                expected = replace(
                    sources(units),
                    masters=(),
                    padstacks=(recipe,),
                    technology=Technology(layers=(), stackup=tuple(layers)),
                    artworks=(
                        Artwork("artwork:electrical", units, (first, separate, arc, drawing)),
                    ),
                )
                package = expected.write(root / "source", root / "state")
                first_build = build(package, root / "first.dra", root / "state", runtime)
                actual = read(
                    observe(first_build.output, root / "independent", runtime),
                    expected.id,
                    expected.name,
                ).sources
                expected_artworks = artwork_io.by_layer(expected.artworks)
                actual_artworks = artwork_io.by_layer(actual.artworks)
                self.assertEqual(len(expected_artworks), len(actual_artworks))
                for source_artwork, observed_artwork in zip(
                    expected_artworks, actual_artworks, strict=True
                ):
                    self.assertEqual(verify_artwork(source_artwork, observed_artwork), ())
                relocated = actual.write(root / "relocated/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                result = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, result), ())

    def test_native_merging_refuses_publication_and_preserves_existing_destination(self):
        runtime = Runtime.discover(timeout=120)
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"CLINE refusal evidence: {root}", flush=True)
        geometry = Path((Line(Point(D(0), D(0)), Point(D(2), D(0))),))
        first = Entity(EntityId("entity:first"), Kind.CLINE, "ETCH/TOP", geometry, D("0.1"))
        second = replace(
            first,
            id=EntityId("entity:second"),
            geometry=Path((Line(Point(D(2), D(0)), Point(D(4), D(0))),)),
        )
        source = replace(
            sources(),
            masters=(),
            padstacks=(),
            artworks=(Artwork("artwork:touching", Units("mm", 4), (first, second)),),
        )
        package = source.write(root / "source", root / "state")
        destination = root / "existing.dra"
        destination.write_bytes(b"unextracted author edits")
        with self.assertRaises(PlainEDAError) as caught:
            build(package, destination, root / "state", runtime, replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_ENTITY_SET_MISMATCH")
        self.assertEqual(destination.read_bytes(), b"unextracted author edits")
