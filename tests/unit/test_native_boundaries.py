"""A keepin index requires one exact canonical shape owner on its dedicated layer."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.native.allegro import boundaries
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.pad_masters import sources


class NativeBoundaryTests(unittest.TestCase):
    def test_only_the_unique_mapped_shape_can_own_the_native_keepin_index(self):
        for field, layer in boundaries.LAYERS.items():
            entity = Entity(
                EntityId("entity:boundary"),
                Kind.SHAPE,
                layer,
                Circle(Point(D(0), D(0)), D(2)),
            )
            value = replace(
                sources(), artworks=(Artwork("artwork:boundary", Units("mm", 4), (entity,)),)
            )
            decoded = Decoded(
                value, ((EntityId(artwork_handle(entity)), "boundary"),), ()
            )
            root = NativeObject("root", Fields(((field, Foreign("boundary")),)), None)
            boundary = NativeObject(
                "boundary", Fields((("layer", layer), ("objType", "polygon"))), None
            )
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (root, boundary), (), ())
            self.assertTrue(boundaries.derived(observed, decoded, field))
            wrong_root = replace(root, attributes=Fields(((field, Foreign("other")),)))
            self.assertFalse(
                boundaries.derived(
                    replace(observed, objects=(wrong_root, boundary)), decoded, field
                )
            )
            wrong_layer = replace(
                boundary,
                attributes=Fields((("layer", "BOARD GEOMETRY/OUTLINE"), ("objType", "polygon"))),
            )
            self.assertFalse(
                boundaries.derived(replace(observed, objects=(root, wrong_layer)), decoded, field)
            )
            unmapped = replace(decoded, locators=())
            self.assertFalse(boundaries.derived(observed, unmapped, field))
            second = replace(entity, id=EntityId("entity:second"))
            ambiguous = replace(
                decoded,
                sources=replace(
                    value, artworks=(Artwork("artwork:boundary", value.units, (entity, second)),)
                ),
                locators=(
                    *decoded.locators,
                    (EntityId(artwork_handle(second)), "boundary"),
                ),
            )
            self.assertFalse(boundaries.derived(observed, ambiguous, field))


if __name__ == "__main__":
    unittest.main()
