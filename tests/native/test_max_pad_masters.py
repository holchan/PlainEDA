"""Max edits explicit pad artwork while text remains the recipe's authority."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Circle, Point
from plaineda.footprint.contacts import PadstackRef, Pin, PinText, Via
from plaineda.footprint.package import read
from plaineda.native.max.installation import install
from plaineda.native.max.runtime import Runtime
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Max runtime test.")
class MaxPadMasterTests(unittest.TestCase):
    def test_manifest_context_outline_replacement_and_scene_reopen_preserve_recipe_ownership(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max pad master evidence: {root}", flush=True)
        source = sources()
        zero = Point(D(0), D(0))
        source = replace(
            source,
            pins=(
                Pin(
                    EntityId("pin:1"),
                    0,
                    "NUMBERED",
                    "1",
                    "",
                    PadstackRef(source.padstacks[0].name),
                    Point(D(5), D(6)),
                    D(90),
                    True,
                    PinText(1, zero, D(0), False, "CENTER"),
                ),
            ),
            vias=(
                Via(
                    EntityId("via:context"),
                    7,
                    PadstackRef(source.padstacks[0].name),
                    Point(D(-5), D(-6)),
                    D(90),
                    "GEOMETRY",
                ),
            ),
        )
        package = source.write(root / "sources", root / "state")
        recipe_digest = content_digest(package.root / "padstacks")
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("edit", "reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_pad_master_worker.py",
                table(freeze({"root": str(root), "phase": phase})),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))
        edited = read(package.root)
        self.assertEqual(Pin.read_all(edited.section("pins")), source.pins)
        self.assertEqual(Via.read_all(edited.section("pins")), source.vias)
        self.assertEqual(edited.padstacks, package.padstacks)
        self.assertEqual(content_digest(package.root / "padstacks"), recipe_digest)
        shape = edited.masters[0].artwork
        self.assertEqual(shape.id, source.masters[0].artwork.id)
        self.assertEqual(len(shape.entities), 1)
        self.assertNotEqual(shape.entities[0].id, source.masters[0].artwork.entities[0].id)
        self.assertIsInstance(shape.entities[0].geometry, Circle)
        self.assertEqual(shape.entities[0].geometry.radius, D("2.5"))
        self.assertEqual(
            artwork_io.by_layer((shape,)),
            artwork_io.by_layer((artwork_io.read(root / "reopened-shape.toml"),)),
        )
        expected_flash = artwork_io.by_layer((source.masters[1].artwork,))
        for path in (root / "flash-unchanged.toml", root / "reopened-flash.toml"):
            with self.subTest(path=path.name):
                self.assertEqual(expected_flash, artwork_io.by_layer((artwork_io.read(path),)))


if __name__ == "__main__":
    unittest.main()
