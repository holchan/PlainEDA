"""Native auto-connection preserves unassigned intent and independently checked members."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from uuid import uuid4

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Path, Point
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import Foreign, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from plaineda.native.allegro.unassigned_connections import verify_pin
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeUnassignedPinConnectionTests(unittest.TestCase):
    def test_four_units_and_two_generations_preserve_unassigned_pin_and_path(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Unassigned pin connection evidence: {root}", flush=True)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]
                units = Units(unit, accuracy)
                zero = Point(D(0), D(0))
                recipe = Padstack(
                    EntityId("padstack:pin"),
                    "CONNECTED_PIN",
                    "THROUGH_PIN",
                    Drill("CIRCLE_DRILL", factor / 2, factor / 2, "PLATED", zero),
                    tuple(
                        Pad(layer, "REGULAR", "CIRCLE", factor, factor, zero)
                        for layer in ("BOTTOM", "TOP")
                    ),
                )
                pin = Pin(
                    EntityId("pin:one"),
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
                end = Point(4 * factor, D(0))
                path = Entity(
                    EntityId("entity:connected"),
                    Kind.CLINE,
                    "ETCH/TOP",
                    Path((Line(zero, end), Line(end, Point(4 * factor, 3 * factor)))),
                    factor / 10,
                )
                expected = replace(
                    sources(units),
                    masters=(),
                    padstacks=(recipe,),
                    pins=(pin,),
                    artworks=(Artwork("artwork:connected", units, (path,)),),
                )
                package = expected.write(root / "source", root / "state")
                first = build(package, root / "first.dra", root / "state", runtime)
                observed = observe(first.output, root / "first-independent", runtime)
                native_pin = next(
                    item
                    for item in observed.objects
                    if dict(item.attributes.entries).get("objType") == "pin"
                )
                branch = native_pin.attributes.get("branch")
                self.assertIsInstance(branch, Foreign)
                self.assertEqual(
                    len(observed.object(branch.representation).attributes.get("children")), 2
                )
                verify_pin(native_pin, observed)
                actual = read(observed, expected.id, expected.name).sources
                self.assertEqual(actual.pins, expected.pins)
                self.assertEqual(actual.artworks[0].entities, expected.artworks[0].entities)
                relocated = actual.write(root / "relocated/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                result = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, result), ())
