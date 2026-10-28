"""Rebuild BBVIA usage without a hole, preserving all modeled contact semantics."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.drilling import Manufacturing, Tolerance
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import verify_recipes
from plaineda.native.allegro.observation import Fields, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeNoHoleBbviaTests(unittest.TestCase):
    def test_bottom_regular_pad_and_masks_after_independent_reopen(self):
        runtime = Runtime.discover(timeout=120)
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Bottom no-hole BBVIA evidence: {root}", flush=True)
        units = Units("mm", 4)
        zero = Point(D(0), D(0))
        recipe = Padstack(
            EntityId("padstack:bottom-bbvia"),
            "BOTTOM_NO_HOLE",
            "BBVIA",
            Drill("NONE", D(0), D(0), "", zero),
            tuple(
                Pad(selector, category, "CIRCLE", D(1), D(1), zero)
                for selector, category in (
                    ("BOTTOM", "REGULAR"),
                    ("PASTEMASK_BOTTOM", "PASTEMASK"),
                    ("SOLDERMASK_BOTTOM", "SOLDERMASK"),
                )
            ),
        )
        pin = Pin(
            EntityId("pin:bottom"),
            0,
            "NUMBERED",
            "1",
            "",
            PadstackRef(recipe.name),
            zero,
            D(0),
            False,
            PinText(1, zero, D(0), False, "CENTER"),
        )
        expected = replace(sources(units), masters=(), padstacks=(recipe,), pins=(pin,))
        package = expected.write(root / "source", root / "state")
        built = build(package, root / "result.dra", root / "state", runtime)
        actual = read(
            observe(built.output, root / "independent", runtime), expected.id, expected.name
        ).sources
        self.assertEqual(
            tuple(item.document() for item in actual.padstacks), (recipe.document(),)
        )
        self.assertEqual(actual.pins, (pin,))

    def test_usage_geometry_and_inactive_tolerance_four_units_and_two_generations(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"No-hole BBVIA evidence: {root}", flush=True)
                units = Units(unit, accuracy)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]
                zero = Point(D(0), D(0))
                recipe = Padstack(
                    EntityId("padstack:bbvia"),
                    "NO_HOLE_VIA",
                    "BBVIA",
                    Drill(
                        "NONE",
                        D(0),
                        D(0),
                        "",
                        zero,
                        Manufacturing(tolerance=Tolerance(factor / 10, factor / 5)),
                    ),
                    tuple(
                        Pad(selector, category, "CIRCLE", factor, factor, zero)
                        for selector, category in (
                            ("TOP", "REGULAR"),
                            ("SOLDERMASK_TOP", "SOLDERMASK"),
                            ("PASTEMASK_TOP", "PASTEMASK"),
                        )
                    ),
                )
                recipe = replace(
                    recipe, pads=tuple(sorted(recipe.pads, key=lambda pad: pad.selector))
                )
                pin = Pin(
                    EntityId("pin:bbvia"),
                    0,
                    "NUMBERED",
                    "1",
                    "",
                    PadstackRef(recipe.name),
                    zero,
                    D(0),
                    False,
                    PinText(1, zero, D(0), False, "CENTER"),
                )
                expected = replace(sources(units), masters=(), padstacks=(recipe,), pins=(pin,))
                package = expected.write(root / "source", root / "state")
                first = build(package, root / "first.dra", root / "state", runtime)
                observed = observe(first.output, root / "first-independent", runtime)
                stack = next(
                    item
                    for item in observed.objects
                    if dict(item.attributes.entries).get("objType") == "padstack"
                )
                self.assertEqual(stack.attributes.get("usage"), "Bbvia")
                self.assertEqual(stack.attributes.get("type"), "smd")
                actual = read(observed, expected.id, expected.name).sources
                self.assertEqual(
                    tuple(item.document() for item in actual.padstacks), (recipe.document(),)
                )
                for key, value in (
                    ("usage", "Smd"),
                    ("type", "uvia"),
                    ("isThrough", True),
                    ("startEnd", ("ETCH/TOP", "ETCH/BOTTOM")),
                ):
                    changed = replace(
                        stack,
                        attributes=Fields(
                            tuple(sorted((dict(stack.attributes.entries) | {key: value}).items()))
                        ),
                    )
                    mutated = replace(
                        observed,
                        objects=tuple(
                            changed if item == stack else item for item in observed.objects
                        ),
                    )
                    with self.subTest(field=key), self.assertRaises(PlainEDAError):
                        verify_recipes((recipe,), units, mutated)
                relocated = actual.write(root / "relocated/nested/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                result = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, result), ())
