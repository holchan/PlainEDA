"""Standard MASK slots preserve geometry through relocated native reconstruction."""

import hashlib
import os
import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Pad
from plaineda.footprint.package import read as read_package
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.build import verify as verify_build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read
from tests.fixtures.slot_backdrill import sources

MASKS = {
    "SOLDERMASK_TOP": D("3.2"),
    "SOLDERMASK_BOTTOM": D("3.4"),
    "PASTEMASK_TOP": D("3.6"),
    "PASTEMASK_BOTTOM": D("3.8"),
}


def hashes(root):
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def mask_facts(test, observed):
    """Check raw native records without the production slot/category resolver."""

    def point(actual, expected):
        test.assertIsInstance(actual, tuple)
        test.assertEqual(len(actual), 2)
        for coordinate, wanted in zip(actual, expected, strict=True):
            test.assertIsInstance(coordinate, D | int)
            test.assertLessEqual(abs(coordinate - wanted), D("1e-12"))

    stacks = related(observed.object(observed.root).attributes.get("padstacks"), observed)
    test.assertEqual(len(stacks), 1)
    test.assertEqual(stacks[0].attributes.get("name"), "HDI_OVAL")
    pads = related(stacks[0].attributes.get("pads"), observed)
    active = [pad for pad in pads if pad.attributes.get("figureName") != "NULL"]
    test.assertEqual(len(active), 6)
    by_layer = {pad.attributes.get("layer"): pad for pad in active}
    test.assertEqual(set(by_layer), {"ETCH/TOP", "ETCH/BOTTOM", *("PIN/" + x for x in MASKS)})
    result = {}
    for selector, diameter in MASKS.items():
        pad = by_layer["PIN/" + selector].attributes
        test.assertEqual(pad.get("type"), "REGULAR")
        test.assertEqual(pad.get("figureName"), "CIRCLE")
        point(pad.get("offset"), (D(".1"), D("-.2")))
        radius = diameter / 2
        bounds = pad.get("bBox")
        test.assertIsInstance(bounds, tuple)
        test.assertEqual(len(bounds), 2)
        point(bounds[0], (-radius, -radius))
        point(bounds[1], (radius, radius))
        result[selector] = (pad.get("offset"), bounds)
    return result


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeMaskSlotTests(unittest.TestCase):
    def test_four_mask_slots_with_signed_offsets_survive_source_only_generation_two(self):
        base = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        if not base:
            self.skipTest("Set PLAINEDA_NATIVE_TEST_ROOT to an external evidence directory.")
        root = Path(base) / "mask-slots" / uuid4().hex
        print(f"Mask slot evidence: {root}", flush=True)
        value = sources()
        recipe = value.padstacks[0]
        recipe = replace(
            recipe,
            pads=recipe.pads
            + tuple(
                Pad(selector, "MASK", "CIRCLE", diameter, diameter, Point(D(".1"), D("-.2")))
                for selector, diameter in MASKS.items()
            ),
        )
        value = replace(value, padstacks=(recipe,), pins=(value.pins[0],))
        active = root / "active-g1"
        package = value.write(active / "source", active / "writer-state")
        manifest = package.manifest_path
        self.assertIsNotNone(manifest)
        authored_hashes = hashes(package.root)
        runtime = Runtime.discover(timeout=120)
        first_facts = None
        relocated = root / "relocated/source"
        for generation in (1, 2):
            work = active if generation == 1 else root / "g2"
            native = build(read_package(manifest), work / "result.dra", work / "state", runtime)
            before_native = hashlib.sha256(native.output.read_bytes()).hexdigest()
            observed = observe(native.output, work / "reopen", runtime)
            literal = mask_facts(self, observed)
            verify_build(read_package(manifest), observed)
            if first_facts is None:
                first_facts = literal
            self.assertEqual(literal, first_facts)
            actual = read(observed, value.id, value.name).sources
            actual_masks = {
                pad.selector: pad
                for r in actual.padstacks
                for pad in r.pads
                if pad.selector in MASKS
            }
            self.assertEqual(set(actual_masks), set(MASKS))
            for selector, diameter in MASKS.items():
                pad = actual_masks[selector]
                self.assertEqual(pad.category, selector.split("_")[0])
                self.assertEqual((pad.width, pad.height), (diameter, diameter))
                self.assertEqual(pad.offset, Point(D(".1"), D("-.2")))
            extracted = actual.write(work / "extracted", work / "extract-state")
            self.assertEqual(hashlib.sha256(native.output.read_bytes()).hexdigest(), before_native)
            if generation == 1:
                self.assertEqual(hashes(package.root), authored_hashes)
                self.assertIsNotNone(extracted.manifest_path)
                shutil.copytree(extracted.root, relocated)
                manifest = relocated / extracted.manifest_path.relative_to(extracted.root)
                before = hashes(relocated)
                self.assertTrue(before)
                self.assertTrue(all(Path(p).suffix == ".toml" for p in before))
                fixed = Sources.resolved(read_package(manifest)).write(
                    work / "fixed", work / "fixed-state"
                )
                self.assertEqual(hashes(fixed.root), before)
                active.rename(root / "retired-g1")
                self.assertFalse(active.exists())
        self.assertEqual(hashes(relocated), before)
