"""No-hole BBVIA usage remains explicit while compatibility type is derived."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from xml.etree.ElementTree import fromstring

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, PadContext, Padstack
from plaineda.footprint.drilling import Manufacturing, Tolerance
from plaineda.native.allegro.contacts import plan
from plaineda.native.allegro.padstack_xml import document, validate


class NoHoleBbviaTests(unittest.TestCase):
    def setUp(self):
        zero = Point(D(0), D(0))
        self.recipe = Padstack(
            EntityId("padstack:no-hole-via"),
            "NO_HOLE_VIA",
            "BBVIA",
            Drill(
                "NONE", D(0), D(0), "", zero, Manufacturing(tolerance=Tolerance(D("0.2"), D("0.3")))
            ),
            tuple(
                Pad(selector, category, "CIRCLE", D(1), D(1), zero)
                for selector, category in (("TOP", "REGULAR"), ("SOLDERMASK_TOP", "SOLDERMASK"))
            ),
        )
        self.units = Units("mm", 4)
        self.context = PadContext(("TOP", "BOTTOM"))
        self.recipe = replace(
            self.recipe, pads=tuple(sorted(self.recipe.pads, key=lambda pad: pad.selector))
        )

    def test_xml_keeps_no_hole_usage_and_the_public_setter_keeps_inactive_tolerance(self):
        xml = fromstring(document((self.recipe,), self.units, self.context))
        self.assertEqual(xml.findtext("padstack/padstackusage"), "BBVIA")
        self.assertEqual(xml.findtext("padstack/drillinfo/slothole/holetype"), "NONE")
        self.assertEqual(
            [pad.findtext("layer") for pad in xml.findall("padstack/pad")],
            ["TOP_SOLDER_MASK_PAD", "BEGIN_LAYER"],
        )
        code = "\n".join(plan((self.recipe,), (), self.units, self.context))
        self.assertIn("'holeTolerance (list 0.2 0.3)", code)
        self.assertNotIn("'CIRCLE_DRILL", code)
        self.assertEqual(
            Padstack.read(self.recipe.document()).document(compact=False),
            self.recipe.document(compact=False),
        )

    def test_extra_conductor_wrong_side_mask_and_unsupported_controls_fail_preflight(self):
        regular = next(pad for pad in self.recipe.pads if pad.category == "REGULAR")
        mask = next(pad for pad in self.recipe.pads if pad.category == "SOLDERMASK")
        for changed in (
            replace(self.recipe, pads=(*self.recipe.pads, replace(regular, selector="BOTTOM"))),
            replace(self.recipe, pads=(regular, replace(mask, selector="SOLDERMASK_BOTTOM"))),
            replace(self.recipe, fixed=True),
            replace(
                self.recipe,
                drill=replace(
                    self.recipe.drill, manufacturing=Manufacturing(tool_size="inactive-tool")
                ),
            ),
        ):
            with self.subTest(recipe=changed), self.assertRaises(PlainEDAError):
                validate(changed, self.units, self.context)
