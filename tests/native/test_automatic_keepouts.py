"""Pad-derived keepouts survive independent DRA and compiled-library reconstruction."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import Text
from plaineda.native.allegro.automatic_keepouts import verify as verify_keepouts
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


def authored(units):
    factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[units.name]
    zero = Point(D(0), D(0))
    recipes = []
    pins = []
    for index, (shape, width, height) in enumerate(
        (
            ("CIRCLE", D(2), D(2)),
            ("RECTANGLE", D(3), D(2)),
            ("OBLONG_X", D(3), D(2)),
        )
    ):
        identity = EntityId(f"padstack:keepout-{index}")
        recipe = Padstack(
            identity,
            f"KEEP_{index}",
            "THROUGH_PIN",
            Drill("CIRCLE_DRILL", factor / 2, factor / 2, "NON_PLATED", zero),
            tuple(
                sorted(
                    (
                        pad
                        for layer in ("TOP", "BOTTOM", "DEFAULT_INTERNAL")
                        for pad in (
                            Pad(layer, "REGULAR", "CIRCLE", factor, factor, zero),
                            Pad(
                                layer,
                                "KEEPOUT",
                                shape,
                                width * factor,
                                height * factor,
                                Point(factor / 4, -factor / 2),
                            ),
                        )
                    ),
                    key=lambda pad: (pad.selector, pad.category),
                )
            ),
        )
        recipes.append(recipe)
        pins.append(
            Pin(
                EntityId(f"pin:keepout-{index}"),
                index,
                "MECHANICAL",
                "",
                "",
                PadstackRef(recipe.name),
                Point(D(index * 4 - 4) * factor, D(2) * factor),
                D(index * 90),
                False,
                PinText(1, zero, D(0), False, "CENTER"),
            )
        )
    return replace(sources(units), masters=(), padstacks=tuple(recipes), pins=tuple(pins))


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeAutomaticKeepoutTests(unittest.TestCase):
    def test_four_units_and_two_source_isolated_generations(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Automatic keepout evidence: {root}", flush=True)
                expected = authored(Units(unit, accuracy))
                package = expected.write(root / "source", root / "state")
                first = build(package, root / "first.dra", root / "state", runtime)
                observed = observe(first.output, root / "first-independent", runtime)
                self.assertEqual(len(verify_keepouts(observed, package.units).property_owners), 6)
                actual = read(observed, expected.id, expected.name).sources
                # First build initializes deterministic settings omitted by the blank.
                self.assertEqual(
                    tuple(item.document() for item in expected.padstacks),
                    tuple(item.document() for item in actual.padstacks),
                )
                self.assertEqual(expected.pins, actual.pins)
                self.assertFalse(actual.artworks)
                relocated = actual.write(root / "relocated/nested/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                result = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, result), ())

    def test_compiled_library_loads_without_original_native_resources(self):
        runtime = Runtime.discover(timeout=120)
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Compiled automatic keepout evidence: {root}", flush=True)
        expected = authored(Units("mm", 4))
        block = TextBlock(EntityId("text-block:reference"), 0, D("0.5"), D(1), D("0.1"), D(0), D(1))
        expected = replace(
            expected,
            text_blocks=(block,),
            texts=(
                Text(
                    EntityId("text:reference"),
                    0,
                    "REF*",
                    Point(D(0), D(-5)),
                    D(0),
                    False,
                    "REF DES/ASSEMBLY_TOP",
                    block.id,
                ),
            ),
        )
        package = expected.write(root / "source", root / "state")
        result = build(package, root / "library", root / "state", runtime, library=True)
        self.assertTrue(result.output.is_file())
