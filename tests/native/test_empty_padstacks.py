"""Empty recipes and their consuming pins persist without original native resources."""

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
from plaineda.footprint.contacts import Drill, Padstack, PadstackRef, Pin, PinText
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import verify_recipes
from plaineda.native.allegro.observation import Fields, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeEmptyPadstackTests(unittest.TestCase):
    def test_consuming_pins_four_units_and_two_source_isolated_generations(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Empty padstack evidence: {root}", flush=True)
                units = Units(unit, accuracy)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]
                zero = Point(D(0), D(0))
                recipes = tuple(
                    Padstack(
                        EntityId(f"padstack:empty-{index}"),
                        f"EMPTY_{index}",
                        usage,
                        Drill("NONE", D(0), D(0), "", zero),
                        (),
                    )
                    for index, usage in enumerate(("THROUGH", "THROUGH_PIN"))
                )
                pins = tuple(
                    Pin(
                        EntityId(f"pin:placeholder-{index}"),
                        index,
                        "NUMBERED",
                        str(index + 1),
                        "",
                        PadstackRef(recipe.name),
                        Point(factor * index, D(0)),
                        D(index * 90),
                        False,
                        PinText(1, Point(D(0), factor), D(0), False, "CENTER"),
                    )
                    for index, recipe in enumerate(recipes)
                )
                expected = replace(sources(units), masters=(), padstacks=recipes, pins=pins)
                package = expected.write(root / "source", root / "state")
                first = build(package, root / "first.dra", root / "state", runtime)
                observed = observe(first.output, root / "first-independent", runtime)
                actual = read(observed, expected.id, expected.name).sources
                self.assertEqual(
                    tuple(item.document() for item in actual.padstacks),
                    tuple(item.document() for item in recipes),
                )
                self.assertEqual(actual.pins, pins)
                stack = next(
                    item
                    for item in observed.objects
                    if dict(item.attributes.entries).get("objType") == "padstack"
                )
                for key, value in (
                    ("startEnd", ("ETCH/TOP", "ETCH/BOTTOM")),
                    ("bBox", ((0, 0), (1, 1))),
                    ("isThrough", None),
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
                        verify_recipes(recipes, units, mutated)
                relocated = actual.write(root / "relocated/nested/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                result = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, result), ())
