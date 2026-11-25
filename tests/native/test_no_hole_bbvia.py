"""Rebuild BBVIA usage without a hole, preserving all modeled contact semantics."""

import os
import shutil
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
from plaineda.footprint.package import read as read_package
from plaineda.native.allegro.build import build
from plaineda.native.allegro.build import verify as verify_build
from plaineda.native.allegro.contacts import verify_recipes
from plaineda.native.allegro.observation import Fields, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeNoHoleBbviaTests(unittest.TestCase):
    def test_signed_mask_offsets_relocated_source_only_second_generation(self):
        runtime = Runtime.discover(timeout=120)
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Signed mask offset evidence: {root}", flush=True)
        zero = Point(D(0), D(0))
        units = Units("mm", 4)
        recipe = Padstack(
            EntityId("padstack:offset-masks"),
            "OFFSET_BBVIA",
            "BBVIA",
            Drill("NONE", D(0), D(0), "", zero),
            tuple(
                sorted(
                    (
                        Pad("TOP", "REGULAR", "CIRCLE", D(".4"), D(".4"), zero),
                        Pad(
                            "SOLDERMASK_TOP",
                            "SOLDERMASK",
                            "CIRCLE",
                            D(".52"),
                            D(".52"),
                            Point(D(".035"), D("-.025")),
                        ),
                        Pad(
                            "PASTEMASK_TOP",
                            "PASTEMASK",
                            "CIRCLE",
                            D(".32"),
                            D(".32"),
                            Point(D("-.015"), D(".045")),
                        ),
                    ),
                    key=lambda pad: pad.selector,
                )
            ),
        )
        pin = Pin(
            EntityId("pin:offset"),
            0,
            "NUMBERED",
            "A1",
            "",
            PadstackRef(recipe.name),
            Point(D("1.25"), D("-.75")),
            D(0),
            False,
            PinText(1, zero, D(0), False, "CENTER"),
        )
        expected = replace(sources(units), masters=(), padstacks=(recipe,), pins=(pin,))
        g1 = root / "g1"
        package = expected.write(g1 / "source", g1 / "state")
        built = build(package, g1 / "first.dra", g1 / "state", runtime)
        observed = observe(built.output, g1 / "independent", runtime)
        verify_build(package, observed)
        self.check_offset_literals(observed)
        actual = read(observed, expected.id, expected.name).sources
        self.assertEqual(tuple(item.document() for item in actual.padstacks), (recipe.document(),))
        self.assertEqual(verify(replace(actual, pins=(pin,)), actual), ())
        self.assertEqual(len(actual.pins), 1)
        observed_pin = actual.pins[0]
        self.assertEqual(
            (observed_pin.kind, observed_pin.number, observed_pin.name, observed_pin.padstack),
            ("NUMBERED", "A1", "", PadstackRef("OFFSET_BBVIA")),
        )
        self.assertEqual(observed_pin.position, Point(D("1.25"), D("-.75")))
        self.assertEqual((observed_pin.rotation, observed_pin.mirrored), (D(0), False))
        self.assertEqual(observed_pin.presentation, PinText(1, zero, D(0), False, "CENTER"))
        self.assertFalse(observed_pin.empty_text)
        relocated = actual.write(root / "relocated/nested/source", root / "relocated/state")
        self.assertTrue(all(p.suffix == ".toml" for p in relocated.root.rglob("*") if p.is_file()))
        shutil.move(str(g1), str(root / "retired-g1"))
        persisted = read_package(relocated.root)
        rebuilt = build(persisted, root / "g2/second.dra", root / "g2/state", runtime)
        reopened = observe(rebuilt.output, root / "g2/independent", runtime)
        self.check_offset_literals(reopened)
        result = read(reopened, actual.id, actual.name).sources
        self.assertEqual(verify(actual, result), ())

    def check_offset_literals(self, observed):
        wanted = {
            "TOP": (D("0"), D("0"), D("0.4")),
            "SOLDERMASK_TOP": (D("0.035"), D("-0.025"), D("0.52")),
            "PASTEMASK_TOP": (D("-0.015"), D("0.045"), D("0.32")),
        }
        seen = set()
        for obj in observed.objects:
            fields = obj.attributes
            if fields.get("objType") != "pad" or fields.get("figureName") != "CIRCLE":
                continue
            layer = str(fields.get("layer")).split("/")[-1].upper()
            self.assertIn(layer, wanted)
            x, y, diameter = wanted[layer]
            offset, bounds = fields.get("offset"), fields.get("bBox")
            self.assertIsInstance(offset, tuple)
            self.assertIsInstance(bounds, tuple)
            self.assertEqual(len(offset), 2)
            self.assertEqual(len(bounds), 2)
            self.assertLessEqual(abs(offset[0] - x), D("1e-12"))
            self.assertLessEqual(abs(offset[1] - y), D("1e-12"))
            for axis in (0, 1):
                self.assertLessEqual(abs(bounds[1][axis] - bounds[0][axis] - diameter), D("1e-12"))
            seen.add(layer)
        self.assertEqual(seen, set(wanted))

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
        self.assertEqual(tuple(item.document() for item in actual.padstacks), (recipe.document(),))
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
