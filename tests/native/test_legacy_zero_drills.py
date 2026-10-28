"""Zero circular drills and empty text remain explicit through independent rebuilds."""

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
from plaineda.footprint.contacts import Drill, Pad, Padstack
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeLegacyZeroDrillTests(unittest.TestCase):
    def test_zero_drill_and_empty_text_in_four_units_and_two_generations(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Zero drill and empty text evidence: {root}", flush=True)
                units = Units(unit, accuracy)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]
                zero = Point(D(0), D(0))
                recipe = Padstack(
                    EntityId("padstack:zero"),
                    "ZERO_CIRCLE",
                    "THROUGH_PIN",
                    Drill("CIRCLE_DRILL", D(0), D(0), "PLATED", zero),
                    tuple(
                        Pad(layer, "REGULAR", "CIRCLE", factor, factor, zero)
                        for layer in ("BOTTOM", "TOP")
                    ),
                )
                block = TextBlock(
                    EntityId("text-block:labels"),
                    0,
                    factor / 2,
                    factor,
                    factor / 10,
                    D(0),
                    factor,
                    "Labels",
                )
                texts = tuple(
                    Text(
                        EntityId(f"text:empty-{index}"),
                        index,
                        value,
                        Point(D(index) * factor, D(2) * factor),
                        D(index * 90),
                        bool(index),
                        "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                        block.id,
                    )
                    for index, value in enumerate(("", ""))
                )
                expected = replace(
                    sources(units),
                    masters=(),
                    padstacks=(recipe,),
                    texts=texts,
                    text_blocks=(block,),
                )
                package = expected.write(root / "source", root / "state")
                first = build(package, root / "first.dra", root / "state", runtime)
                actual = read(
                    observe(first.output, root / "first-independent", runtime),
                    expected.id,
                    expected.name,
                ).sources
                self.assertEqual(
                    tuple(item.document() for item in expected.padstacks),
                    tuple(item.document() for item in actual.padstacks),
                )
                self.assertEqual(expected.texts, actual.texts)
                relocated = actual.write(root / "relocated/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                result = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, result), ())
