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

    def test_signed_mask_offsets_emit_canonical_xml_on_either_outer_side(self):
        for side in ("TOP", "BOTTOM"):
            with self.subTest(side=side):
                recipe = self.offset_recipe(side)
                xml = fromstring(document((recipe,), self.units, self.context))
                pads = {
                    pad.findtext("layer"): (
                        pad.findtext("width"),
                        pad.findtext("height"),
                        pad.findtext("offset"),
                    )
                    for pad in xml.findall("padstack/pad")
                }
                conductor = "BEGIN_LAYER" if side == "TOP" else "END_LAYER"
                self.assertEqual(pads[conductor], ("0.4", "0.4", "(0;0)"))
                self.assertEqual(
                    pads[f"{side}_SOLDER_MASK_PAD"], ("0.52", "0.52", "(0.035;-0.025)")
                )
                self.assertEqual(pads[f"{side}_PASTE_MASK_PAD"], ("0.32", "0.32", "(-0.015;0.045)"))
                self.assertEqual(
                    Padstack.read(recipe.document()).document(compact=False),
                    recipe.document(compact=False),
                )
                plan((recipe,), (), self.units, self.context)

    def offset_recipe(self, side="TOP"):
        return replace(
            self.recipe,
            drill=replace(self.recipe.drill, manufacturing=Manufacturing()),
            pads=tuple(
                sorted(
                    (
                        Pad(side, "REGULAR", "CIRCLE", D(".4"), D(".4"), Point(D(0), D(0))),
                        Pad(
                            f"SOLDERMASK_{side}",
                            "SOLDERMASK",
                            "CIRCLE",
                            D(".52"),
                            D(".52"),
                            Point(D(".03500"), D("-.02500")),
                        ),
                        Pad(
                            f"PASTEMASK_{side}",
                            "PASTEMASK",
                            "CIRCLE",
                            D(".32"),
                            D(".32"),
                            Point(D("-.01500"), D(".04500")),
                        ),
                    ),
                    key=lambda pad: pad.selector,
                )
            ),
        )

    def test_offsets_require_exact_grid_and_keep_conductor_and_family_guards(self):
        recipe = self.offset_recipe()
        for index, pad in enumerate(recipe.pads):
            for axis in ("x", "y"):
                changed = replace(pad, offset=replace(pad.offset, **{axis: D("-.00001")}))
                pads = tuple(changed if i == index else p for i, p in enumerate(recipe.pads))
                with (
                    self.subTest(pad=pad.selector, axis=axis),
                    self.assertRaises(PlainEDAError) as cm,
                ):
                    validate(replace(recipe, pads=pads), self.units, self.context)
                self.assertEqual(
                    cm.exception.diagnostic.code,
                    "NATIVE_CAPABILITY_UNAVAILABLE"
                    if pad.category == "REGULAR"
                    else "OFF_NATIVE_GRID",
                )
        regular = next(p for p in recipe.pads if p.category == "REGULAR")
        mask = next(p for p in recipe.pads if p.category == "SOLDERMASK")
        for changed in (
            replace(recipe, pads=(replace(regular, offset=Point(D(".01"), D(0))), mask)),
            replace(recipe, pads=(regular, replace(mask, selector="SOLDERMASK_BOTTOM"))),
            replace(recipe, pads=(regular, replace(mask, shape="RECTANGLE"))),
            replace(recipe, usage="SMD"),
            replace(recipe, fixed=True),
            replace(recipe, span_locked=True),
            replace(
                recipe,
                drill=replace(
                    recipe.drill,
                    kind="CIRCLE_DRILL",
                    width=D(".2"),
                    height=D(".2"),
                    plating="PLATED",
                ),
            ),
        ):
            with self.subTest(recipe=changed), self.assertRaises(PlainEDAError):
                validate(changed, self.units, self.context)
        with self.assertRaises(PlainEDAError) as cm:
            replace(mask, height=D(".53"))
        self.assertEqual(cm.exception.diagnostic.code, "INVALID_PAD_FIGURE")
        with self.assertRaises(PlainEDAError) as cm:
            replace(recipe, plural_via=True)
        self.assertEqual(cm.exception.diagnostic.code, "INVALID_PLURAL_VIA")
