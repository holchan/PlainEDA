"""Keep native unit/accuracy limits scoped to each Allegro design owner."""

import hashlib
import unittest
from dataclasses import replace
from pathlib import Path
from typing import cast

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.values import Units
from plaineda.footprint.package import read
from plaineda.native.allegro.board.port import bootstrap
from plaineda.native.allegro.build import build, plan
from plaineda.native.allegro.extraction import _require_certified_target
from plaineda.native.allegro.runtime import Runtime
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


def footprint_with_units(units: Units):
    package = read(ROOT / "docs/examples/footprint/blank")
    design = (
        package.section("design")
        .with_field("units", units.name)
        .with_field("accuracy", units.accuracy)
    )
    sections = tuple(
        replace(section, document=design) if section.name == "design" else section
        for section in package.sections
    )
    return replace(package, sections=sections, artworks=(), padstacks=(), masters=())


class FootprintAccuracyProfileTests(unittest.TestCase):
    def test_mils_accuracy_five_is_not_certified_for_geometry(self):
        package = footprint_with_units(Units("mil", 5))

        with self.assertRaises(PlainEDAError) as caught:
            plan(package)

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_ACCURACY_NOT_CERTIFIED")
        self.assertIn("mil/5", caught.exception.diagnostic.message)
        self.assertIn("not certified", caught.exception.diagnostic.message)
        self.assertIn("0–4", caught.exception.diagnostic.message)
        self.assertIn("design.accuracy=5", caught.exception.diagnostic.location)

    def test_preflight_preserves_source_and_existing_output(self):
        package = footprint_with_units(Units("mil", 5))
        with temporary_directory() as root:
            destination = root / "existing.dra"
            destination.write_bytes(b"previous published artifact")
            state = root / "state"
            source_hashes = {
                path: hashlib.sha256(path.read_bytes()).hexdigest()
                for path, _ in package.inputs
            }

            with self.assertRaises(PlainEDAError) as caught:
                build(
                    package,
                    destination,
                    state,
                    cast(Runtime, object()),
                    replace=True,
                )

            self.assertEqual(
                caught.exception.diagnostic.code, "NATIVE_ACCURACY_NOT_CERTIFIED"
            )
            self.assertEqual(destination.read_bytes(), b"previous published artifact")
            self.assertFalse(state.exists())
            self.assertEqual(
                source_hashes,
                {
                    path: hashlib.sha256(path.read_bytes()).hexdigest()
                    for path, _ in package.inputs
                },
            )

    def test_invalid_unit_accuracy_pair_is_rejected_before_native_launch(self):
        package = footprint_with_units(Units("mm", 0))

        with self.assertRaises(PlainEDAError) as caught:
            plan(package)

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_ACCURACY_NOT_CERTIFIED")

    def test_unqualified_original_grid_is_recorded_without_downgrade(self):
        with temporary_directory() as root:
            source = root / "original.dra"
            source.write_bytes(b"preserved native source")
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            report = root / "state/extraction-status.toml"

            with self.assertRaises(PlainEDAError) as caught:
                _require_certified_target(
                    source, Units("mil", 5), Units("mil", 5), report
                )

            self.assertEqual(
                caught.exception.diagnostic.code, "NATIVE_ACCURACY_NOT_CERTIFIED"
            )
            self.assertIn("mil/5", caught.exception.diagnostic.message)
            self.assertIn("no downgrade", caught.exception.diagnostic.message)
            status = load(report)
            self.assertEqual(status.get("observed_units"), "mil")
            self.assertEqual(status.get("observed_accuracy"), 5)
            self.assertEqual(status.get("requested_target_accuracy"), 5)
            self.assertIs(status.get("source_accuracy_preserved"), True)
            self.assertIs(status.get("silent_downgrade"), False)
            self.assertEqual(status.get("reconstruction"), "NOT_CERTIFIED")
            self.assertIs(status.get("canonical_source_published"), False)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)

    def test_explicit_supported_target_allows_quantizing_an_original_grid(self):
        with temporary_directory() as root:
            report = root / "state/extraction-status.toml"
            _require_certified_target(
                root / "original.dra",
                Units("mil", 5),
                Units("mil", 4),
                report,
            )
            self.assertFalse(report.exists())

    def test_board_profile_reports_uncertified_accuracy_without_downgrade(self):
        with self.assertRaises(PlainEDAError) as caught:
            bootstrap(Units("mil", 5))

        self.assertEqual(caught.exception.diagnostic.code, "BOARD_ACCURACY_NOT_CERTIFIED")
        self.assertIn("mil/5", caught.exception.diagnostic.message)
        self.assertIn("not certified", caught.exception.diagnostic.message)


if __name__ == "__main__":
    unittest.main()
