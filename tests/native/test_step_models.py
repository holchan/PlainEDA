"""Native STEP creation and observed-surface extraction are verified."""

import hashlib
import os
import shutil
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.display import LayerStyle
from plaineda.footprint.package import Asset, blank
from plaineda.footprint.parameters import Display, Settings
from plaineda.footprint.sources import Sources
from plaineda.footprint.step import Model, Step
from plaineda.footprint.technology import Technology
from plaineda.native.allegro import layer_state
from plaineda.native.allegro.build import build
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeStepModelTests(unittest.TestCase):
    def test_native_reopen_verifies_step_and_reports_dictionary_gap(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Public STEP evidence: {root}", flush=True)
        root.mkdir(parents=True)
        fixture = ROOT / "tests/fixtures/step-geometry/box-source.step"
        asset = (root / "authored-box.step").resolve()
        shutil.copy2(fixture, asset)
        raw_sha = hashlib.sha256(asset.read_bytes()).hexdigest()
        models = Step(
            (
                Model(
                    EntityId("model:authored-body"),
                    str(asset),
                    "primary",
                    (D(".1"), D("-.2"), D(".3")),
                    (D(10), D(20), D(30)),
                    9,
                ),
                Model(
                    EntityId("model:alt"),
                    str(asset),
                    "alt",
                    (D("-.7"), D(".8"), D(".9")),
                    (D(40), D(50), D(60)),
                    0,
                ),
            )
        )
        default = layer_state.profile().style("ETCH/TOP")
        display = Display(
            layers=(
                ("ETCH/BOTTOM", LayerStyle(0, 3, True)),
                ("ETCH/TOP", LayerStyle(default.color, default.pattern, False)),
            ),
            palette=layer_state.profile().palette,
        )
        authored = Sources(
            EntityId("footprint:public-step"),
            "Public STEP solid",
            blank("design").without("source"),
            Technology((), ()),
            (),
            (),
            (),
            (),
            Settings(display),
            (),
            (),
            (),
            step=models,
            assets=tuple(Asset(model.id.value, asset, raw_sha) for model in models.models),
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "authored", root / "state")
        native = build(package, root / "authored.dra", root / "state", runtime)
        self.assertTrue(
            any(note.field == "step.asset_serialization" for note in native.geometry_normalizations)
        )
        native_digest = content_digest(native.output)
        # Move both original asset locations away before public recovery. The
        # Native actor receives only its DRA and exports the embedded body.
        package.root.rename(root / "retired-authored")
        asset.rename(root / "retired-box.step")
        report_path = root / "extraction-report.toml"
        destination = root / "recovered"
        try:
            extracted = extract(
                native.output,
                destination,
                root / "recovery-state",
                runtime,
                report_output=report_path,
            )
        except PlainEDAError as exc:
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "REFUSED")
            self.assertEqual(report.require("error_code"), exc.diagnostic.code)
            self.assertNotEqual(exc.diagnostic.code, "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED")
            self.assertFalse(destination.exists())
        else:
            self.assertTrue((extracted.root / "footprint.toml").is_file())
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "SUCCEEDED")
        self.assertEqual(
            report.require("hidden_unused_property_dictionary_completeness"),
            "NOT_GUARANTEED",
        )
        self.assertFalse(report.require("full_fidelity_claimed"))
        self.assertEqual(content_digest(native.output), native_digest)
        self.assertEqual(
            hashlib.sha256((root / "retired-box.step").read_bytes()).hexdigest(), raw_sha
        )
        self.assertEqual(hashlib.sha256(fixture.read_bytes()).hexdigest(), raw_sha)
