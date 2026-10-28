"""Empty recipes preserve placeholder identity without inventing conductive geometry."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, Padstack
from plaineda.native.allegro.contacts import plan


class EmptyPadstackTests(unittest.TestCase):
    def setUp(self):
        self.recipe = Padstack(
            EntityId("padstack:placeholder"),
            "PLACEHOLDER",
            "THROUGH",
            Drill("NONE", D(0), D(0), "", Point(D(0), D(0))),
            (),
        )

    def test_empty_source_and_constructor_do_not_require_an_original_pad_file(self):
        for usage in ("THROUGH", "THROUGH_PIN"):
            recipe = replace(self.recipe, usage=usage)
            self.assertEqual(
                Padstack.read(recipe.document()).document(compact=False),
                recipe.document(compact=False),
            )
            code = "\n".join(plan((recipe,), (), Units("mm", 4)))
            self.assertNotIn("axlLoadPadstack", code)
            self.assertNotIn("CIRCLE_DRILL", code)
            self.assertIn("?figure 'NULL", code)

    def test_absent_span_does_not_authorize_arbitrary_no_hole_recipes(self):
        zero = Point(D(0), D(0))
        for recipe in (
            replace(self.recipe, usage="BBVIA"),
            replace(self.recipe, usage="MECHANICAL"),
            replace(self.recipe, fixed=True),
            replace(self.recipe, span_locked=True),
            replace(self.recipe, pads=(Pad("TOP", "REGULAR", "CIRCLE", D(1), D(1), zero),)),
            replace(
                self.recipe, pads=(Pad("TOP", "REGULAR", "NULL", D(0), D(0), Point(D(1), D(0))),)
            ),
        ):
            with self.subTest(recipe=recipe), self.assertRaises(PlainEDAError):
                plan((recipe,), (), Units("mm", 4))
