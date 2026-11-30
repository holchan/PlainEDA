"""Example checks reject valid but noncanonical source trees and retain legacy decoding."""

import builtins
import importlib
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import canonical_examples

from plaineda.core.document import dumps, load, sequence, table
from plaineda.footprint.package import read
from tests.support import temporary_directory


class CanonicalExampleTests(unittest.TestCase):
    def copy_blank(self, root):
        destination = root / "docs/examples/footprint/blank"
        shutil.copytree(ROOT / "docs/examples/footprint/blank", destination)
        self.assertEqual(canonical_examples.validate(root), [])
        return destination

    def test_accepted_legacy_empty_source_is_not_a_canonical_example(self):
        with temporary_directory() as root:
            directory = self.copy_blank(root)
            path = directory / "footprint.sources/design.toml"
            path.write_text(dumps(load(path).with_field("source", "")), encoding="utf-8")
            read(directory)  # The compatibility decoder accepts it.
            self.assertTrue(any(
                "Noncanonical example package" in error
                for error in canonical_examples.validate(root)
            ))

    def test_valid_relocated_owned_file_still_reports_package_layout_drift(self):
        with temporary_directory() as root:
            directory = self.copy_blank(root)
            (directory / "footprint.sources/design.toml").rename(directory / "renamed.toml")
            path = directory / "footprint.toml"
            document = load(path)
            domains = table(document.require("domains")).with_field("design", "renamed.toml")
            path.write_text(dumps(document.with_field("domains", domains)), encoding="utf-8")
            read(directory)
            self.assertTrue(
                any("renamed.toml" in error for error in canonical_examples.validate(root))
            )

    def test_unexplained_file_in_an_official_package_is_detected(self):
        with temporary_directory() as root:
            directory = self.copy_blank(root)
            (directory / "leftover.txt").write_text("stale generated output", encoding="utf-8")
            self.assertTrue(
                any("leftover.txt" in error for error in canonical_examples.validate(root))
            )

    def test_legacy_artwork_fixture_retains_the_same_semantics_as_the_official_package(self):
        legacy = read(ROOT / "tests/fixtures/source-compatibility/legacy-artwork")
        current = read(ROOT / "docs/examples/footprint/artwork-basics")
        self.assertEqual(legacy.semantic_state, current.semantic_state)

    def test_dual_amplifier_source_is_a_byte_stable_second_generation(self):
        with temporary_directory() as root:
            source = root / "dual-amplifier"
            shutil.copytree(ROOT / "docs/examples/symbol/dual-amplifier", source)
            expected, _ = canonical_examples.render(source / "symbol.toml", root / "first")
            repeated, _ = canonical_examples.render(
                root / "first/symbol.toml", root / "second"
            )
            self.assertEqual(repeated, expected)

    def test_authored_unit_selector_change_is_detected_after_symbol_reload(self):
        with temporary_directory() as root:
            source = root / "dual-amplifier"
            shutil.copytree(ROOT / "docs/examples/symbol/dual-amplifier", source)
            writer = canonical_examples.write_symbol

            def rename_normal_selector(value, path):
                writer(value, path)
                unit_path = path.parent / "symbol.sources/units/A.toml"
                document = load(unit_path)
                pins = tuple(
                    table(row).with_field("id", "renamed-plus")
                    if table(row).get("id") == "plus"
                    else table(row)
                    for row in sequence(document.require("pins"))
                )
                unit_path.write_text(
                    dumps(document.with_field("pins", pins)), encoding="utf-8"
                )

            with (
                patch.object(
                    canonical_examples, "write_symbol", side_effect=rename_normal_selector
                ),
                self.assertRaisesRegex(ValueError, "changed source semantics"),
            ):
                canonical_examples.render(source / "symbol.toml", root / "rendered")

            emitted_unit = load(root / "rendered/symbol.sources/units/A.toml")
            renamed = next(
                table(row)
                for row in sequence(emitted_unit.require("pins"))
                if table(row).get("id") == "renamed-plus"
            )
            self.assertEqual(renamed.get("name"), "+")
            self.assertEqual(renamed.get("position"), 0)
            symbol = load(root / "rendered/symbol.toml")
            mapping = next(
                table(row)
                for row in sequence(symbol.require("mappings"))
                if table(row).get("unit") == "A"
            )
            physical = next(
                table(row)
                for row in sequence(mapping.require("numbers"))
                if table(row).get("position") == 0
            )
            self.assertEqual(physical.get("number"), "3")

    def test_example_checks_pass_without_capture_imports(self):
        original_import = builtins.__import__

        def import_without_capture(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "plaineda.native.capture" or name.startswith("plaineda.native.capture."):
                raise ModuleNotFoundError("Capture imports are unavailable during this check.")
            if name == "plaineda.native" and "capture" in fromlist:
                raise ModuleNotFoundError("Capture imports are unavailable during this check.")
            return original_import(name, globals, locals, fromlist, level)

        with patch("builtins.__import__", side_effect=import_without_capture):
            importlib.reload(canonical_examples)
            import validate_examples

            importlib.reload(validate_examples)
            self.assertEqual(canonical_examples.validate(ROOT), [])
            self.assertEqual(validate_examples.validate(canonical=False), [])
