"""Small installed-host canary for explicit text sessions, inheritance, and conflicts."""

import os
import shutil
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, table
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point, artwork_from_data
from plaineda.native.max.installation import install
from plaineda.native.max.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Max session canary.")
class MaxGeometryEditSessionTests(unittest.TestCase):
    def test_text_commit_inherited_override_explicit_reload_and_source_change_guard(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max geometry session evidence: {root}", flush=True)
        original = ROOT / "tests/fixtures/max/artwork.toml"
        shutil.copy2(original, root / "shared.toml")
        (root / "variant.toml").write_text('ref = "shared.toml"\n', encoding="utf-8")
        from decimal import Decimal

        scoped = Artwork(
            "scoped",
            Units("mm", 4),
            (
                Entity(
                    EntityId("body"),
                    Kind.CIRCLE,
                    "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                    Circle(Point(0, 0), Decimal(1)),
                ),
            ),
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
        )
        artwork_io.write(root / "layer.toml", scoped)
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        result = Runtime.discover(timeout=240).run(
            root / "native",
            ROOT / "tests/native/max_session_worker.py",
            table(freeze({"root": str(root)})),
            startup=installation.startup.parent,
        )
        self.assertTrue(result.get("complete"))
        self.assertEqual((root / "shared.toml").read_bytes(), original.read_bytes())
        changed = SourceGraph().resolve(root / "variant.toml", artwork_from_data).value
        self.assertEqual(changed, artwork_io.read(root / "committed.toml"))
        self.assertIn('source = "shared.toml"', (root / "variant.toml").read_text())
        self.assertIn("entities", (root / "variant.toml").read_text())
        self.assertNotIn("entities[art:circle].geometry", (root / "variant.toml").read_text())
        self.assertTrue((root / "toolbar.png").is_file())
        self.assertTrue(result.get("conflict_refused"))
        self.assertTrue(result.get("max_scene_optional"))
        self.assertTrue(result.get("layer_scope_retained"))
        self.assertTrue(result.get("same_layer_sources_independent"))
        saved = artwork_io.read(root / "layer.toml")
        self.assertEqual(saved.entities, ())
        self.assertEqual(saved.layer, scoped.layer)
