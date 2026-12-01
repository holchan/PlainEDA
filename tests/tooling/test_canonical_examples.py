"""Teaching sources stay editable while generated writers preserve stable semantics."""

import builtins
import contextlib
import importlib
import io
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import canonical_examples
import validate_examples
from jsonschema import Draft202012Validator

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.footprint import artwork_io
from plaineda.footprint.package import read
from plaineda.schematic.source import load_page
from plaineda.symbol.source import representation_views
from tests.support import temporary_directory


class CanonicalExampleTests(unittest.TestCase):
    def copy_blank(self, root):
        destination = root / "docs/examples/footprint/blank"
        shutil.copytree(ROOT / "docs/examples/footprint/blank", destination)
        self.assertEqual(canonical_examples.validate(root), [])
        return destination

    def validate_authored(self, root):
        schemas = validate_examples.schemas()
        with (
            patch.object(validate_examples, "ROOT", root),
            patch.object(validate_examples, "schemas", return_value=schemas),
        ):
            return validate_examples.validate()

    def test_accepted_legacy_empty_source_keeps_its_authored_bytes(self):
        with temporary_directory() as root:
            directory = self.copy_blank(root)
            path = directory / "footprint.sources/design.toml"
            path.write_text(dumps(load(path).with_field("source", "")), encoding="utf-8")
            before = canonical_examples.tree(directory)
            read(directory)  # The compatibility decoder accepts it.
            self.assertEqual(self.validate_authored(root), [])
            self.assertEqual(canonical_examples.tree(directory), before)

    def copy_routed(self, root):
        directory = root / "docs/examples/board/two-components-routed"
        shutil.copytree(ROOT / "docs/examples/board/two-components-routed", directory)
        return directory

    def comment_sources(self, root):
        blank = self.copy_blank(root)
        board = self.copy_routed(root)
        for path in (
            blank / "footprint.sources/design.toml",
            board / "board.sources/routing.toml",
        ):
            path.write_bytes(b"# Explain the authored design choice.\n" + path.read_bytes())
        return board

    def test_teaching_comments_and_neighboring_notes_preserve_authored_bytes(self):
        with temporary_directory() as root:
            board = self.comment_sources(root)
            (board / "notes.txt").write_text("Route width teaching notes.", encoding="utf-8")
            unit = root / "docs/examples/symbol/unit.toml"
            unit.parent.mkdir(parents=True)
            unit.write_bytes(
                b"# Standalone Unit explanation.\n"
                + (ROOT / "docs/examples/symbol/unit.toml").read_bytes()
            )
            before = canonical_examples.tree(root / "docs/examples")
            self.assertEqual(self.validate_authored(root), [])
            self.assertEqual(canonical_examples.tree(root / "docs/examples"), before)

    def test_commented_relocated_routing_is_valid_and_generated_packages_are_stable(self):
        with temporary_directory() as root:
            board = self.comment_sources(root)
            moved = board / "layout/signal-routing.toml"
            moved.parent.mkdir()
            (board / "board.sources/routing.toml").rename(moved)
            path = board / "board.toml"
            path.write_text(
                path.read_text().replace(
                    "board.sources/routing.toml", "layout/signal-routing.toml"
                ),
                encoding="utf-8",
            )
            before = canonical_examples.tree(root / "docs/examples")
            self.assertEqual(self.validate_authored(root), [])
            for index, source in enumerate(canonical_examples.packages(root)):
                first = root / f"generated/{index}/first"
                second = root / f"generated/{index}/second"
                generated, _ = canonical_examples.render(source, first)
                repeated, _ = canonical_examples.render(first / source.name, second)
                self.assertEqual(generated, repeated)
            self.assertEqual(canonical_examples.tree(root / "docs/examples"), before)

            path.write_text(
                path.read_text().replace(
                    "layout/signal-routing.toml", "board.sources/routing.toml"
                ),
                encoding="utf-8",
            )
            stale = canonical_examples.tree(root / "docs/examples")
            errors = self.validate_authored(root)
            self.assertTrue(any("routing.toml" in error for error in errors), errors)
            self.assertEqual(canonical_examples.tree(root / "docs/examples"), stale)

    def test_standalone_authored_schema_is_still_validated(self):
        with temporary_directory() as root:
            path = root / "docs/examples/symbol/unit.toml"
            path.parent.mkdir(parents=True)
            path.write_bytes((ROOT / "docs/examples/symbol/unit.toml").read_bytes())
            self.assertEqual(self.validate_authored(root), [])
            path.write_text(
                path.read_text() + "\nunknown_teaching_field = true\n", encoding="utf-8"
            )
            errors = self.validate_authored(root)
            self.assertTrue(any("unknown_teaching_field" in error for error in errors), errors)

    def test_standalone_artwork_checks_typed_semantics_after_schema(self):
        document = {
            "schema": "plaineda/artwork/1",
            "units": "mm",
            "accuracy": 4,
            "layer": "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            "entities": [
                {"kind": "CIRCLE", "geometry": {"type": "circle", "center": [0, 0], "radius": 1}}
            ],
        }
        schema = Draft202012Validator(validate_examples.schemas()[document["schema"]])
        for malformed, code in (
            ({"kind": "LINE"}, "GEOMETRY_KIND_MISMATCH"),
            ({"layer": "PACKAGE GEOMETRY/ASSEMBLY_TOP"}, "ARTWORK_LAYER_MISMATCH"),
        ):
            with self.subTest(code=code), temporary_directory() as root:
                path = root / "docs/examples/standalone/artwork.toml"
                path.parent.mkdir(parents=True)
                valid = dumps(table(freeze(document)))
                path.write_text("# Explain the circle.\n" + valid, encoding="utf-8")
                self.assertEqual(self.validate_authored(root), [])
                self.assert_public_validation(path, 0)
                entity = document["entities"][0] | malformed
                invalid = document | {"entities": [entity]}
                self.assertEqual(list(schema.iter_errors(invalid)), [])
                path.write_text(dumps(table(freeze(invalid))), encoding="utf-8")
                with self.assertRaises(PlainEDAError) as caught:
                    artwork_io.read(path)
                self.assertEqual(caught.exception.diagnostic.code, code)
                self.assert_standalone_rejected(root, path, caught.exception, code)

    def test_standalone_unit_and_page_keep_existing_typed_checks(self):
        for name, document, decode, code in (
            (
                "unit",
                {
                    "schema": "plaineda/symbol-unit/1",
                    "id": "main",
                    "pins": [
                        {"id": "p", "name": "P", "position": -1, "start": [0, 0], "hotspot": [0, 0]}
                    ],
                },
                lambda path: representation_views(load(path)),
                "INVALID_PIN",
            ),
            (
                "page",
                {
                    "schema": "plaineda/schematic-page/1",
                    "id": "main",
                    "name": "Main",
                    "instances": [
                        {"reference": "R1", "definition": "missing", "unit": "main", "at": [0, 0]}
                    ],
                },
                load_page,
                "REFERENCE_NOT_FOUND",
            ),
        ):
            with self.subTest(name=name), temporary_directory() as root:
                path = root / f"docs/examples/standalone/{name}.toml"
                path.parent.mkdir(parents=True)
                path.write_text(dumps(table(freeze(document))), encoding="utf-8")
                with self.assertRaises(PlainEDAError) as caught:
                    decode(path)
                self.assertEqual(caught.exception.diagnostic.code, code)
                self.assert_standalone_rejected(root, path, caught.exception, code)

    def assert_public_validation(self, path, status, code=None):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            actual = main(["--json", "validate", str(path)])
        self.assertEqual(actual, status, stream.getvalue())
        if code is not None:
            self.assertEqual(json.loads(stream.getvalue())["error"], code)

    def assert_standalone_rejected(self, root, path, failure, code):
        before = canonical_examples.tree(root / "docs/examples")
        schemas = validate_examples.schemas()
        with (
            patch.object(validate_examples, "ROOT", root),
            patch.object(validate_examples, "schemas", return_value=schemas),
        ):
            for canonical in (False, True):
                with self.subTest(canonical=canonical):
                    errors = validate_examples.validate(canonical=canonical)
                    self.assertTrue(
                        any(path.name in error and str(failure) in error for error in errors),
                        errors,
                    )
        self.assert_public_validation(path, 1, code)
        self.assertEqual(canonical_examples.tree(root / "docs/examples"), before)

    def test_writer_package_drift_is_still_detected(self):
        with temporary_directory() as root:
            self.copy_blank(root)
            writer = canonical_examples.render

            def drift(source, destination):
                generated, inputs = writer(source, destination)
                if destination.name == "second":
                    generated["unexpected.txt"] = b"writer drift"
                return generated, inputs

            with patch.object(canonical_examples, "render", side_effect=drift):
                errors = canonical_examples.validate(root)
            self.assertTrue(any("not a package fixed point" in error for error in errors))

    def test_legacy_artwork_fixture_retains_the_same_semantics_as_the_official_package(self):
        legacy = read(ROOT / "tests/fixtures/source-compatibility/legacy-artwork")
        current = read(ROOT / "docs/examples/footprint/artwork-basics")
        self.assertEqual(legacy.semantic_state, current.semantic_state)

    def test_dual_amplifier_source_is_a_byte_stable_second_generation(self):
        with temporary_directory() as root:
            source = root / "dual-amplifier"
            shutil.copytree(ROOT / "docs/examples/symbol/dual-amplifier", source)
            expected, _ = canonical_examples.render(source / "symbol.toml", root / "first")
            repeated, _ = canonical_examples.render(root / "first/symbol.toml", root / "second")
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
                unit_path.write_text(dumps(document.with_field("pins", pins)), encoding="utf-8")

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
