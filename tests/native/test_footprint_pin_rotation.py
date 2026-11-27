"""Unmirrored circular local pins retain authored rotations across native rebuilds."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
NATIVE_ROOT = Path(os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", ROOT / ".plaineda/native-tests"))
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Observation, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read as decode
from tests.fixtures.padstack_names import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class FootprintPinRotationTests(unittest.TestCase):
    def _assert_raw_pins(self, observation: Observation) -> None:
        fields = observation.object(observation.root).attributes
        pins = related(fields.get("pins"), observation)
        self.assertEqual(len(pins), 2)
        self.assertEqual({pin.attributes.get("number") for pin in pins}, {"1", "2"})
        for pin in pins:
            raw = pin.attributes
            x, y, angle = {"1": (D(1), D(2), D("37.5")), "2": (D(3), D(4), D(90))}[
                str(raw.get("number"))
            ]
            self.assertEqual(tuple(D(str(value)) for value in raw.get("xy")), (x, y))
            self.assertEqual(D(str(raw.get("rotation"))), angle)
            self.assertIsNone(raw.get("isMirrored"))
            self.assertEqual(
                tuple(tuple(D(str(value)) for value in point) for point in raw.get("bBox")),
                ((x - D(".5"), y - D(".5")), (x + D(".5"), y + D(".5"))),
            )
        recipes = related(fields.get("padstacks"), observation)
        self.assertEqual(len(recipes), 1)
        pads = related(recipes[0].attributes.get("pads"), observation)
        selected = [
            pad
            for pad in pads
            if pad.attributes.get("layer") == "ETCH/TOP" and pad.attributes.get("type") == "REGULAR"
        ]
        self.assertEqual(len(selected), 1)
        raw = selected[0].attributes
        self.assertEqual(raw.get("figureName"), "CIRCLE")
        self.assertEqual(tuple(D(str(value)) for value in raw.get("offset")), (D(0), D(0)))
        self.assertEqual(
            tuple(tuple(D(str(value)) for value in point) for point in raw.get("bBox")),
            ((D("-.5"), D("-.5")), (D(".5"), D(".5"))),
        )
        self.assertTrue(
            all(
                pad.attributes.get("figureName") == "NULL"
                for pad in pads
                if pad.locator != selected[0].locator
            )
        )

    def test_complete_authored_and_relocated_source_only_generations(self):
        root = NATIVE_ROOT / str(uuid4())
        print(f"Footprint pin rotation evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)
        base = sources()
        bootstrap = Sources.empty(base.id, base.name, base.units)
        seed_package = bootstrap.write(root / "bootstrap-source", root / "bootstrap-state")
        seed = build(seed_package, root / "bootstrap.dra", root / "bootstrap-state", runtime)
        complete = decode(
            observe(seed.output, root / "bootstrap-independent", runtime), base.id, base.name
        ).sources
        value = replace(
            complete,
            padstacks=(base.padstacks[0],),
            pins=tuple(
                replace(
                    base.pins[0],
                    id=EntityId("pin:" + str(number)),
                    index=number - 1,
                    kind="NUMBERED",
                    number=str(number),
                    position=Point(D(x), D(y)),
                    rotation=D(angle),
                    mirrored=False,
                )
                for number, x, y, angle in ((1, 1, 2, "37.5"), (2, 3, 4, "90"))
            ),
        )
        first = root / "g1"
        package = value.write(first / "source", first / "state")
        expected = Sources.resolved(package)
        source_guard = content_digest(package.root)
        native = build(package, first / "result.dra", first / "state", runtime)
        native_guard = content_digest(native.output)
        observed = observe(native.output, first / "independent", runtime)
        self._assert_raw_pins(observed)
        actual = decode(observed, value.id, value.name).sources
        self.assertEqual(verify(expected, actual), ())
        self.assertEqual(content_digest(package.root), source_guard)
        self.assertEqual(content_digest(native.output), native_guard)
        relocated = actual.write(root / "relocated/source", root / "relocated/state")
        relocated_guard = content_digest(relocated.root)
        self.assertTrue(relocated.inputs)
        self.assertTrue(all(path.suffix == ".toml" for path, _ in relocated.inputs))
        self.assertTrue(
            all(path.suffix == ".toml" for path in relocated.root.rglob("*") if path.is_file())
        )
        fixed = Sources.resolved(read(relocated.root)).write(root / "fixed", root / "fixed-state")
        self.assertEqual(content_digest(fixed.root), relocated_guard)
        first.rename(root / "retired-g1")
        seed_package.root.rename(root / "retired-bootstrap-source")
        seed.output.rename(root / "retired-bootstrap.dra")
        self.assertFalse(first.exists())
        second = root / "g2"
        value = Sources.resolved(read(relocated.root))
        package = value.write(second / "source", second / "state")
        native = build(package, second / "result.dra", second / "state", runtime)
        observed = observe(native.output, second / "independent", runtime)
        self._assert_raw_pins(observed)
        rebuilt = decode(observed, value.id, value.name).sources
        self.assertEqual(verify(value, rebuilt), ())
        self.assertEqual(verify(actual, rebuilt), ())
        self.assertEqual(content_digest(relocated.root), relocated_guard)
