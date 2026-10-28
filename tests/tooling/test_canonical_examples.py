"""Example checks reject valid but noncanonical source trees and retain legacy decoding."""

import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from canonical_examples import validate

from plaineda.core.document import dumps, load, table
from plaineda.footprint.package import read
from tests.support import temporary_directory


class CanonicalExampleTests(unittest.TestCase):
    def copy_blank(self, root):
        destination = root / "docs/examples/footprint/blank"
        shutil.copytree(ROOT / "docs/examples/footprint/blank", destination)
        self.assertEqual(validate(root), [])
        return destination

    def test_accepted_legacy_empty_source_is_not_a_canonical_example(self):
        with temporary_directory() as root:
            directory = self.copy_blank(root)
            path = directory / "footprint.sources/design.toml"
            path.write_text(dumps(load(path).with_field("source", "")), encoding="utf-8")
            read(directory)  # The compatibility decoder accepts it.
            self.assertTrue(
                any("Noncanonical example package" in error for error in validate(root))
            )

    def test_valid_relocated_owned_file_still_reports_package_layout_drift(self):
        with temporary_directory() as root:
            directory = self.copy_blank(root)
            (directory / "footprint.sources/design.toml").rename(directory / "renamed.toml")
            path = directory / "footprint.toml"
            document = load(path)
            domains = table(document.require("domains")).with_field("design", "renamed.toml")
            path.write_text(dumps(document.with_field("domains", domains)), encoding="utf-8")
            read(directory)
            self.assertTrue(any("renamed.toml" in error for error in validate(root)))

    def test_unexplained_file_in_an_official_package_is_detected(self):
        with temporary_directory() as root:
            directory = self.copy_blank(root)
            (directory / "leftover.txt").write_text("stale generated output", encoding="utf-8")
            self.assertTrue(any("leftover.txt" in error for error in validate(root)))

    def test_legacy_artwork_fixture_retains_the_same_semantics_as_the_official_package(self):
        legacy = read(ROOT / "tests/fixtures/source-compatibility/legacy-artwork")
        current = read(ROOT / "docs/examples/footprint/artwork-basics")
        self.assertEqual(legacy.semantic_state, current.semantic_state)
