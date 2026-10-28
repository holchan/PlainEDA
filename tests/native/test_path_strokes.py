"""Actual native path strokes and zero-error traversal carriers persist in all units."""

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
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Path, Point
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import artwork as verify_artwork
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class NativePathStrokeTests(unittest.TestCase):
    def test_variable_width_paths_preserve_topology_in_four_units_and_two_generations(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Path stroke evidence: {root}", flush=True)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]

                def point(x, y, scale=factor):
                    return Point(D(x) * scale, D(y) * scale)

                points = (point(0, 0), point(4, 0), point(4, 2), point(2, 2), point(1, 2))
                geometry = Path(tuple(Line(a, b) for a, b in zip(points, points[1:], strict=False)))
                plain = Entity(
                    EntityId("entity:retrace"), Kind.LINE, "PACKAGE GEOMETRY/ASSEMBLY_TOP", geometry
                )
                varied = Entity(
                    EntityId("entity:variable"),
                    Kind.LINE,
                    "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                    Path(geometry.segments[:3]),
                    factor / 10,
                    segment_widths=(factor / 10, D(0), factor / 5),
                )
                units = Units(unit, accuracy)
                expected = replace(
                    sources(units),
                    masters=(),
                    padstacks=(),
                    artworks=(Artwork("artwork:strokes", units, (plain, varied)),),
                )
                package = expected.write(root / "source", root / "state")
                expected = Sources.resolved(package)
                first = build(package, root / "first.dra", root / "state", runtime)
                actual = read(
                    observe(first.output, root / "independent", runtime), expected.id, expected.name
                ).sources
                # A blank's unrequested native defaults are materialized by
                # the reader. Check the authored artwork independently here;
                # compare the complete explicit state across the next build.
                self.assertEqual(len(actual.artworks), 2)
                for source, observed in zip(expected.artworks, actual.artworks, strict=True):
                    self.assertEqual(verify_artwork(source, observed), ())
                relocated = actual.write(root / "relocated/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                decoded = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, decoded), ())

    def test_terminal_retrace_refuses_before_a_native_artifact_is_published(self):
        units = Units("mm", 4)
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Terminal retrace refusal evidence: {root}", flush=True)
        geometry = Path(
            (
                Line(Point(D(0), D(0)), Point(D(4), D(0))),
                Line(Point(D(4), D(0)), Point(D(4), D(2))),
                Line(Point(D(4), D(2)), Point(D(2), D(2))),
                Line(Point(D(2), D(2)), Point(D(3), D(2))),
            )
        )
        retrace = Entity(
            EntityId("entity:terminal-retrace"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            geometry,
        )
        source = replace(
            sources(units),
            masters=(),
            padstacks=(),
            artworks=(Artwork("artwork:retrace", units, (retrace,)),),
        )
        package = source.write(root / "source", root / "state")
        with self.assertRaises(PlainEDAError) as caught:
            build(package, root / "retrace.dra", root / "build-state", Runtime.discover())
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        self.assertFalse((root / "retrace.dra").exists())
