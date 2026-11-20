"""Large-coordinate arc centres remain bit-exact through source-only generations."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, table
from plaineda.core.geometry import area_geometry_data, geometry_data
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Arc, Artwork, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeArcConstructionTests(unittest.TestCase):
    def test_large_single_and_compound_arc_centres_are_exact_through_two_generations(self):
        def p(x, y):
            return Point(D(x), D(y))

        units = Units("mil", 2)
        simple = GeometryPath(
            (
                Arc(
                    p("17204.72", "19881.89"),
                    p("17086.61", "20000"),
                    p("17086.61139996129", "19881.891399961285"),
                ),
            )
        )
        compound = GeometryPath(
            (
                Arc(
                    p("7824.57", "9911.54"),
                    p("7913.57", "10000.56"),
                    p("7913.569036073708", "9911.560961463041"),
                ),
                Arc(
                    p("7913.57", "10000.56"),
                    p("7824.57", "9911.58"),
                    p("7913.569544363845", "9911.560453490873"),
                ),
                Line(p("7824.57", "9911.58"), p("7858.57", "9911.58")),
                Arc(
                    p("7858.57", "9911.58"),
                    p("7913.57", "9856.56"),
                    p("7913.571047614995", "9911.561050869226"),
                    True,
                ),
                Arc(
                    p("7913.57", "9856.56"),
                    p("7858.57", "9911.54"),
                    p("7913.5715209180335", "9911.561525108982"),
                    True,
                ),
                Line(p("7858.57", "9911.54"), p("7824.57", "9911.54")),
            ),
            True,
        )
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        independent_axes = GeometryPath(
            (
                Arc(
                    p("4108.32", "16576.66"),
                    p("4032.32", "16631.76"),
                    p("4108.339414136878", "16656.65057122328"),
                    True,
                ),
                Line(p("4032.32", "16631.76"), p("4008.42", "16607.86")),
                Line(p("4008.42", "16607.86"), p("3993.22", "16622.86")),
                Arc(
                    p("3993.22", "16622.86"),
                    p("4108.42", "16536.76"),
                    p("4108.414766534788", "16656.870593551772"),
                ),
                Arc(
                    p("4108.42", "16536.76"),
                    p("4228.12", "16656.56"),
                    p("4108.318562698852", "16656.56139436517"),
                ),
                Line(p("4228.12", "16656.56"), p("4248.02", "16656.56")),
                Line(p("4248.02", "16656.56"), p("4208.12", "16696.56")),
                Line(p("4208.12", "16696.56"), p("4168.12", "16656.56")),
                Line(p("4168.12", "16656.56"), p("4188.12", "16656.56")),
                Arc(
                    p("4188.12", "16656.56"),
                    p("4108.32", "16576.66"),
                    p("4108.219582233814", "16656.5603546651"),
                    True,
                ),
            ),
            True,
        )
        entities = (
            Entity(EntityId("entity:single"), Kind.ARC, layer, simple),
            Entity(EntityId("entity:compound"), Kind.SHAPE, layer, compound, filled=True),
            Entity(EntityId("entity:axes"), Kind.SHAPE, layer, independent_axes, filled=True),
        )
        later_center = GeometryPath(
            (
                Arc(p("244.22", "18751"), p("362.22", "18751"), p("303.22", "18751"), True),
                Line(p("362.22", "18751"), p("362.22", "18692.97")),
                Arc(
                    p("362.22", "18692.97"),
                    p("374.86", "18623.54"),
                    p("559.2423730933534", "18692.973104506695"),
                ),
                Line(p("374.86", "18623.54"), p("415.12", "18516.62")),
                Arc(
                    p("415.12", "18516.62"),
                    p("193.17", "18514.19"),
                    p("304.58735370877787", "18475.001540879322"),
                    True,
                ),
                Line(p("193.17", "18514.19"), p("233.06", "18627.6")),
                Arc(
                    p("233.06", "18627.6"),
                    p("244.22", "18692.97"),
                    p("47.22558836546363", "18692.96336674073"),
                ),
                Line(p("244.22", "18692.97"), p("244.22", "18751")),
            ),
            True,
        )
        entities += (
            Entity(EntityId("entity:later-center"), Kind.SHAPE, layer, later_center, filled=True),
            Entity(
                EntityId("entity:near-semicircle"),
                Kind.ARC,
                layer,
                GeometryPath(
                    (
                        Arc(
                            p("5089.2", "-229.53"),
                            p("5130.93", "-229.53"),
                            p("5110.065", "-229.5266750529482"),
                        ),
                    )
                ),
            ),
            Entity(
                EntityId("entity:small-arc"),
                Kind.ARC,
                layer,
                GeometryPath(
                    (
                        Arc(
                            p("9476.03", "2007.79"),
                            p("9472.87", "2006.25"),
                            p("9475.594372824353", "2004.6718064123643"),
                        ),
                    )
                ),
            ),
        )
        base = sources(units)
        conditioned = GeometryPath(
            (
                Arc(
                    p("2649.57", "10036.54"),
                    p("2738.57", "10125.56"),
                    p("2738.569036073708", "10036.560961463041"),
                ),
                Arc(
                    p("2738.57", "10125.56"),
                    p("2649.57", "10036.58"),
                    p("2738.5695443638456", "10036.56045349087"),
                ),
                Line(p("2649.57", "10036.58"), p("2683.57", "10036.58")),
                Arc(
                    p("2683.57", "10036.58"),
                    p("2738.57", "9981.56"),
                    p("2738.5710476149957", "10036.561050869226"),
                    True,
                ),
                Arc(
                    p("2738.57", "9981.56"),
                    p("2683.57", "10036.54"),
                    p("2738.571520918034", "10036.561525108984"),
                    True,
                ),
                Line(p("2683.57", "10036.54"), p("2649.57", "10036.54")),
            ),
            True,
        )
        entities += (
            Entity(EntityId("entity:conditioned"), Kind.SHAPE, layer, conditioned, filled=True),
        )
        expected = replace(
            base,
            id=EntityId("footprint:exact-arcs"),
            name="Exact arcs",
            masters=(),
            padstacks=(),
            pins=(),
            artworks=(Artwork("artwork:exact-arcs", units, entities),),
            design=base.design.with_field(
                "extents",
                table(
                    freeze(
                        {
                            "min_x": -30000,
                            "min_y": -30000,
                            "max_x": 30000,
                            "max_y": 30000,
                        }
                    )
                ),
            ),
        )
        base_dir = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = base_dir / uuid4().hex[:8]
        print(f"Exact arc evidence: {root}", flush=True)
        package = expected.write(root / "source", root / "state")
        runtime = Runtime.discover(timeout=120)
        previous = None
        for generation in (1, 2):
            result = build(package, root / f"generation-{generation}.dra", root / "state", runtime)
            observed = observe(result.output, root / f"independent-{generation}", runtime)
            actual = read(observed, expected.id, expected.name).sources
            authored = {entity.id: entity for art in actual.artworks for entity in art.entities}
            self.assertEqual(set(authored), {entity.id for entity in entities})
            for entity in entities:
                restored = authored[entity.id]
                self.assertEqual(restored.kind, entity.kind)
                self.assertEqual(restored.layer, entity.layer)
                encode = area_geometry_data if entity.filled else geometry_data
                self.assertEqual(encode(restored.geometry), encode(entity.geometry))
            if previous is not None:
                verify(previous, actual)
            previous = actual
            package = actual.write(root / f"source-{generation}", root / "state")
            result.output.rename(root / f"unavailable-{generation}.dra")
