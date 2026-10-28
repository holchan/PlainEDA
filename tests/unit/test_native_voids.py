"""Final void membership must match the authored parent, including missing/extra holes."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Circle, Entity, Kind, Point
from plaineda.native.allegro import voids
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


class NativeVoidTests(unittest.TestCase):
    def setUp(self):
        self.parent = Entity(
            EntityId("entity:parent"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
        )
        self.hole = Entity(
            EntityId("entity:hole"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(1)),
            parent="entity:parent",
        )
        self.native_parent = NativeObject(
            "parent", Fields((("objType", "shape"), ("voids", (Foreign("hole"),)))), None
        )
        self.native_hole = NativeObject("hole", Fields((("objType", "polygon"),)), None)

    def test_final_membership_cannot_lose_move_duplicate_or_add_a_void(self):
        entities = self.parent, self.hole
        observed = Observation(
            "parent", ("SYMBOL", "PACKAGE"), (self.native_parent, self.native_hole), (), ()
        )
        identified = {
            self.parent.id.value: self.native_parent,
            self.hole.id.value: self.native_hole,
        }
        voids.verify(entities, observed, identified)
        for holes in (
            None,
            (Foreign("hole"), Foreign("extra")),
            (Foreign("hole"), Foreign("hole")),
        ):
            native_parent = replace(
                self.native_parent, attributes=Fields((("objType", "shape"), ("voids", holes)))
            )
            extra = replace(self.native_hole, locator="extra")
            with self.subTest(holes=holes), self.assertRaises(PlainEDAError):
                voids.verify(
                    entities,
                    replace(observed, objects=(native_parent, self.native_hole, extra)),
                    identified | {self.parent.id.value: native_parent},
                )
        with self.assertRaises(PlainEDAError):
            voids.verify(
                entities,
                observed,
                identified
                | {
                    self.hole.id.value: replace(
                        self.native_hole, attributes=Fields((("objType", "shape"),))
                    )
                },
            )
        with self.assertRaises(PlainEDAError):
            voids.verify((self.parent,), observed, identified)

    def test_layer_fill_and_net_are_validated_before_native_mutation(self):
        for invalid in (
            replace(self.hole, layer="ETCH/BOTTOM"),
            replace(self.hole, net="GND"),
            replace(self.hole, filled=True),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                voids.plan((self.parent, invalid), Units("mm", 4), lambda *_: [])
        code = "\n".join(voids.plan((self.parent, self.hole), Units("mm", 4), lambda *_: []))
        self.assertIn("axlDBCreateVoidCircle", code)
        self.assertIn("pedaShape->voids", code)
        self.assertNotIn("PLAINEDA_ENTITY_ID", code)


if __name__ == "__main__":
    unittest.main()
