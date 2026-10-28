"""Source-isolated custom material add/change/delete ownership across generations."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.footprint.materials import Library, Material, Model
from plaineda.native.allegro import materials
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeMaterialsTests(unittest.TestCase):
    def test_material_add_change_remove_and_relocated_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Material library evidence: {root}", flush=True)
        custom = Material(
            "AUTHOR_CUSTOM",
            (),
            (Model("dielectric", ((D(1000), D("3.75"), D("0.0015")),)),),
            D("0.25"),
            "mm",
        )
        dielectric = next(item for item in materials.defaults().materials if item.name == "FR-4")
        changed = replace(
            dielectric,
            models=tuple(
                replace(model, rows=((D(1000), D("4.25"), D("0.0125")),))
                if model.kind == "dielectric"
                else model
                for model in dielectric.models
            ),
        )
        state = Library((custom, changed), ("AIR",))
        authored = replace(sources(), padstacks=(), masters=(), materials=state)
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "first.dra", root / "state", runtime)
        actual = read(
            observe(first.output, root / "first-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(actual.materials, state)
        second = build(
            actual.write(root / "relocated/sources", root / "state"),
            root / "second.dra",
            root / "state",
            runtime,
        )
        after = read(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(verify(actual, after), ())
