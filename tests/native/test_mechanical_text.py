"""Mechanical pins retain the distinction between absent and native empty text."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Pad, PadstackRef, Pin, PinText
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class MechanicalTextPersistenceTests(unittest.TestCase):
    def test_empty_number_text_and_absent_text_survive_two_readable_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Mechanical empty text evidence: {root}", flush=True)
        base = sources()
        recipe = replace(
            base.padstacks[0],
            pads=(Pad("TOP", "REGULAR", "CIRCLE", D(1), D(1), Point(D(0), D(0))),),
        )
        presentation = PinText(1, Point(D("0.25"), D("-0.5")), D(90), True, "RIGHT")
        authored = replace(
            base,
            masters=(),
            padstacks=(recipe,),
            pins=(
                Pin(
                    EntityId("pin:empty"),
                    0,
                    "MECHANICAL",
                    "",
                    "",
                    PadstackRef(recipe.name),
                    Point(D(-2), D(0)),
                    D(0),
                    False,
                    presentation,
                    True,
                ),
                Pin(
                    EntityId("pin:absent"),
                    1,
                    "MECHANICAL",
                    "",
                    "",
                    PadstackRef(recipe.name),
                    Point(D(2), D(0)),
                    D(0),
                    False,
                    PinText(1, Point(D(0), D(0)), D(0), False, "CENTER"),
                ),
            ),
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "result.dra", root / "state", runtime)
        actual = read(
            observe(first.output, root / "independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(actual.pins, authored.pins)
        self.assertIn("presentation", dict(actual.pins[0].document().entries))
        self.assertNotIn("presentation", dict(actual.pins[1].document().entries))
        relocated = actual.write(root / "relocated/sources", root / "state")
        second = build(relocated, root / "second.dra", root / "state", runtime)
        decoded = read(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(verify(actual, decoded), ())


if __name__ == "__main__":
    unittest.main()
