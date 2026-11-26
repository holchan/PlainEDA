"""Mask category aliases own one effective slot without losing authored figures."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Pad, PadContext, Padstack, pad_slots
from tests.support import temporary_directory

SELECTORS = (
    ("SOLDERMASK_TOP", "SOLDERMASK"),
    ("SOLDERMASK_BOTTOM", "SOLDERMASK"),
    ("PASTEMASK_TOP", "PASTEMASK"),
    ("PASTEMASK_BOTTOM", "PASTEMASK"),
)
CONTEXT = PadContext(("TOP", "L2", "BOTTOM"), ("SOLDERMASK_CUSTOM", "USER_MASK"))


def recipe(pads):
    return Padstack.read(
        table(
            freeze(
                {
                    "schema": "plaineda/footprint-padstack/1",
                    "name": "MASKS",
                    "usage": "SMD",
                    "drill": {"kind": "NONE"},
                    "pads": tuple(pad.document() for pad in pads),
                }
            )
        )
    )


def circle(selector, category):
    return Pad(selector, category, "CIRCLE", D("1.2"), D("1.2"), Point(D("0.1"), D("-0.2")))


def slots(value):
    return {(selector, category): pad for selector, category, pad in pad_slots(value, CONTEXT)}


class PadMaskSlotTests(unittest.TestCase):
    def test_mask_and_readable_alias_resolve_the_complete_authored_pad(self):
        for selector, alias in SELECTORS:
            for spelling in (selector, selector.lower(), selector.title()):
                for category in ("MASK", alias):
                    pad = circle(spelling, category)
                    with self.subTest(selector=spelling, category=category):
                        value = recipe((pad,))
                        self.assertEqual(slots(value)[selector, "MASK"], pad)
                        self.assertIsNone(slots(value)["TOP", "REGULAR"])

    def test_mixed_mask_recipe_has_stable_source_and_independent_roles(self):
        pads = tuple(
            replace(
                circle(selector, "MASK" if index % 2 else alias),
                width=D(index + 1),
                height=D(index + 1),
            )
            for index, (selector, alias) in enumerate(SELECTORS)
        ) + (
            circle("USER_MASK", "MASK"),
            circle("SOLDERMASK_CUSTOM", "MASK"),
            circle("BACKDRILL_SOLDERMASK", "MASK"),
            circle("TOP", "REGULAR"),
            circle("BOTTOM", "REGULAR"),
        )
        original = recipe(pads)
        with temporary_directory() as root:
            path = root / "recipe.toml"
            path.write_text(dumps(original.document()), encoding="utf8")
            restored = Padstack.read(load(path))
            self.assertEqual(slots(restored), slots(original))
            self.assertEqual(dumps(restored.document()), path.read_text(encoding="utf8"))
            path.write_text(dumps(restored.document()), encoding="utf8")
            self.assertEqual(Padstack.read(load(path)), restored)
        for pad in pads:
            category = "REGULAR" if pad.category == "REGULAR" else "MASK"
            self.assertEqual(slots(restored)[pad.selector, category], pad)

    def test_duplicate_aliases_are_refused_in_sources_and_typed_recipes(self):
        for selector, alias in SELECTORS:
            for first, second in (("MASK", alias), (alias, "MASK"), ("MASK", "MASK")):
                for shape in ("CIRCLE", "NULL"):
                    pad = circle(selector, first)
                    other = replace(pad, selector=selector.lower(), category=second)
                    if shape == "NULL":
                        other = replace(other, shape="NULL", width=D(0), height=D(0))
                    with self.subTest(selector=selector, categories=(first, second), shape=shape):
                        with self.assertRaises(PlainEDAError) as source_error:
                            recipe((pad, other))
                        self.assertEqual(
                            source_error.exception.diagnostic.code, "DUPLICATE_PAD_SELECTOR"
                        )
                        with self.assertRaises(PlainEDAError) as typed_error:
                            replace(recipe((pad,)), pads=(pad, other))
                        self.assertEqual(
                            typed_error.exception.diagnostic.code, "DUPLICATE_PAD_SELECTOR"
                        )

    def test_null_masks_do_not_inherit_internal_conductor_defaults(self):
        for selector, alias in SELECTORS:
            for category in ("MASK", alias):
                pad = replace(circle(selector, category), shape="NULL", width=D(0), height=D(0))
                value = recipe(
                    (
                        circle("TOP", "REGULAR"),
                        circle("BOTTOM", "REGULAR"),
                        circle("DEFAULT_INTERNAL", "REGULAR"),
                        pad,
                    )
                )
                with self.subTest(selector=selector, category=category):
                    self.assertIsNone(slots(value)[selector, "MASK"])
                    self.assertIsNotNone(slots(value)["L2", "REGULAR"])
                    self.assertIn(pad, Padstack.read(value.document()).pads)

    def test_invalid_category_roles_and_unknown_selectors_still_refuse(self):
        for selector, category in (
            ("SOLDERMASK_TOP", "PASTEMASK"),
            ("PASTEMASK_BOTTOM", "SOLDERMASK"),
            ("SOLDERMASK_TOP", "REGULAR"),
            ("TOP", "MASK"),
            ("UNKNOWN_MASK", "MASK"),
            ("SOLDERMASK_CUSTOM", "SOLDERMASK"),
            ("BACKDRILL_SOLDERMASK", "SOLDERMASK"),
        ):
            with self.subTest(selector=selector, category=category):
                with self.assertRaises(PlainEDAError) as caught:
                    slots(recipe((circle(selector, category),)))
                self.assertEqual(caught.exception.diagnostic.code, "PAD_SELECTOR_INVALID")


if __name__ == "__main__":
    unittest.main()
