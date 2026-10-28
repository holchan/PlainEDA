"""Canonical boundary geometry independently reconstructs native root indexes."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.native.allegro import boundaries
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeBoundaryTests(unittest.TestCase):
    def test_boundary_indexes_are_derived_from_exact_owned_geometry(self):
        base = sources()
        points = (Point(D(-2), D(-2)), Point(D(2), D(-2)), Point(D(2), D(2)), Point(D(-2), D(2)))
        geometry = GeometryPath(
            tuple(Line(a, b) for a, b in zip(points, (*points[1:], points[0]), strict=True)), True
        )
        entities = tuple(
            Entity(EntityId("entity:" + field), Kind.SHAPE, layer, geometry)
            for field, layer in boundaries.LAYERS.items()
        )
        expected = replace(
            base,
            design=base.design.with_field("design_type", "MECHANICAL"),
            masters=(),
            padstacks=(),
            pins=(),
            artworks=(Artwork("artwork:keepins", base.units, entities),),
        )
        root = ROOT / ".plaineda/native-tests" / uuid4().hex[:8]
        print(f"Native boundary evidence: {root}", flush=True)
        package = expected.write(root / "source", root / "state")
        runtime = Runtime.discover(timeout=120)
        first = build(package, root / "first.dra", root / "state", runtime)
        for generation in (1, 2):
            snapshot = observe(first.output, root / f"independent-{generation}", runtime)
            decoded = read(snapshot, expected.id, expected.name)
            for field in boundaries.LAYERS:
                self.assertTrue(boundaries.derived(snapshot, decoded, field))
            # This gate proves boundary reconstruction. The full extraction gate
            # separately audits vendor attachments and every other native surface.
            package = decoded.sources.write(root / f"extracted-{generation}", root / "state")
            first.output.rename(root / f"unavailable-{generation}.dra")
            if generation == 1:
                first = build(package, root / "second.dra", root / "state", runtime)
