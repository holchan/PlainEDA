"""Opt-in Allegro readback for unflagged Footprint unit extraction."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import load
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read_units


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeFootprintUnitExtractionTests(unittest.TestCase):
    def test_unflagged_dra_extraction_preserves_native_mil3_in_toml(self):
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT",
                str(Path(os.environ.get("TEMP", ".")) / "plaineda-native-tests"),
            )
        )
        root = base / f"footprint-mil3-extraction-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Unflagged Footprint mil/3 extraction evidence: {root}", flush=True)

        runtime = Runtime.discover(timeout=120)
        authored = Sources.empty(
            EntityId("footprint:mil3-extraction"), "DRA mil/3 readback", Units("mil", 3)
        ).write(root / "authored", root / "source-state")
        native = build(authored, root / "input.dra", root / "build-state", runtime)
        original_digest = content_digest(native.output)

        independent = observe(native.output, root / "independent-native-readback", runtime)
        self.assertEqual(read_units(independent), Units("mil", 3))

        report_path = root / "extraction-report.toml"
        extracted = extract(
            native.output,
            root / "canonical",
            root / "extract-state",
            runtime,
            report_output=report_path,
        )
        report = load(report_path)
        self.assertEqual(Sources.resolved(read(extracted.root)).units, Units("mil", 3))
        self.assertEqual(report.require("observed_units"), "mil")
        self.assertEqual(report.require("observed_accuracy"), 3)
        self.assertTrue(report.require("canonical_source_published"))
        self.assertEqual(content_digest(native.output), original_digest)

        design = load(extracted.root / "footprint.sources" / "design.toml")
        self.assertEqual(design.require("units"), "mil")
        self.assertEqual(design.require("accuracy"), 3)


if __name__ == "__main__":
    unittest.main()
