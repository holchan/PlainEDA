"""Real saved layer appearance, sparse default presence and source-isolated extraction."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import dumps, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.display import LayerStyle, Palette
from plaineda.footprint.operations import create
from plaineda.footprint.package import read
from plaineda.footprint.parameters import Display, Settings, Smoothing
from plaineda.footprint.technology import DrawingLayer, Technology
from plaineda.native.allegro import layer_state, settings
from plaineda.native.allegro.build import build
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in native test.")
class LayerDisplayPersistenceTests(unittest.TestCase):
    def test_custom_palette_hidden_layers_and_explicit_default_presence_survive(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Layer appearance persistence evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        package = create(root / "authored", "Layer appearance", root / "state")
        technology = Technology(
            tuple(
                DrawingLayer(EntityId("layer:" + name.lower()), index, "BOARD GEOMETRY/" + name)
                for index, name in enumerate(("ALPHA", "BETA"))
            ),
            (),
        )
        colors = list(layer_state.profile().palette.colors)
        colors[0], colors[-1] = (13, 27, 191), (255, 128, 0)
        requested = Settings(
            Display(
                active_layer="PACKAGE GEOMETRY/SILKSCREEN_TOP",
                alternate_layer="ETCH/BOTTOM",
                layers=(
                    ("BOARD GEOMETRY/ALPHA", LayerStyle(27, 3, False)),
                    ("BOARD GEOMETRY/BETA", LayerStyle(0, 15, True)),
                    ("BOARD GEOMETRY/OUTLINE", LayerStyle(192, 1, False)),
                    ("ETCH/TOP", LayerStyle(81, 0, True)),
                ),
                palette=Palette((9, 17, 32), tuple(colors)),
            ),
            Smoothing(),
        )
        for name, document in (
            ("technology", technology.document()),
            ("parameters", requested.document()),
        ):
            (package.root / (name + ".toml")).write_text(dumps(document), encoding="utf-8")
        domains = table(package.manifest.require("domains"))
        for name in ("technology", "parameters"):
            domains = domains.with_field(name, name + ".toml")
        (package.root / "footprint.toml").write_text(
            dumps(package.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        first = build(read(package.root), root / "first.dra", root / "state", runtime)
        before = content_digest(first.output)
        live = observe(first.output, root / "first-independent", runtime)
        self.assertEqual(
            settings.read(
                live, package.units, layer_presence=layer_state.presence(requested.display)
            ),
            requested,
        )
        recovered = extract(
            first.output, root / "sources", root / "state", runtime, mode="debug"
        )
        self.assertEqual(Settings.read(recovered.section("parameters")).display, requested.display)
        self.assertEqual(content_digest(first.output), before)
        # The public extraction performs a source-isolated build, relocation,
        # second build and independent complete semantic comparison internally.
        report = next((root / "state/extractions").glob("*/preservation.toml"))
        self.assertIn("complete = true", report.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
