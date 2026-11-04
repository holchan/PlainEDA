"""Deliberate native refusals use bounded data and preserve source locations."""

import contextlib
import io
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.transactions import content_digest
from plaineda.footprint.package import read
from plaineda.footprint.parameters import Settings
from plaineda.footprint.test_preparation import TestPreparation as PreparationSettings
from plaineda.native.allegro import failures
from plaineda.native.allegro.build import build
from tests.support import temporary_directory

FRAME = (
    '("plaineda/native-error/1" "NATIVE_CAPABILITY_UNAVAILABLE" '
    '"shapes.dynamic.thermal_width" "Cannot preserve this mode.")'
)


class NativeFailureTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.path = self.root / failures.FILENAME

    def test_absent_frame_and_precise_failure_fields(self):
        self.assertIsNone(failures.read(self.path))
        self.path.write_text(FRAME, encoding="utf-8")
        diagnostic = failures.read(self.path)
        self.assertEqual(diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        self.assertEqual(diagnostic.location, "shapes.dynamic.thermal_width")
        self.assertEqual(diagnostic.message, "Cannot preserve this mode.")

    def test_equal_logical_pin_name_refusal_preserves_work_before_native_execution(self):
        directory = self.root / "authored"
        shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", directory)
        path = next(section.path for section in read(directory).sections if section.name == "pins")
        document = load(path)
        pins = sequence(document.require("pins"))
        first = next(table(row) for row in pins if table(row).get("kind") == "NUMBERED")
        remaining = tuple(row for row in pins if table(row) is not first)
        first = first.with_field("name", first.require("number"))
        path.write_text(dumps(document.with_field("pins", (first, *remaining))), encoding="utf-8")
        source = read(directory)
        before = content_digest(directory)
        destination = self.root / "edited.dra"
        destination.write_bytes(b"previous native work")
        native = Mock()
        with self.assertRaises(PlainEDAError) as caught:
            build(source, destination, self.root / "state", native, replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        self.assertEqual(caught.exception.diagnostic.location, "pin:number:1.name")
        self.assertEqual(content_digest(directory), before)
        self.assertEqual(destination.read_bytes(), b"previous native work")
        native.run.assert_not_called()
        self.assertFalse((self.root / "state").exists())

    def test_unused_pin_test_refusal_preserves_work_before_native_execution(self):
        directory = self.root / "authored"
        shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", directory)
        path = directory / "parameters.toml"
        original = read(directory)
        Settings.read(original.section("parameters"))
        domains = table(original.manifest.require("domains")).with_field(
            "parameters", "parameters.toml"
        )
        (directory / "footprint.toml").write_text(
            dumps(original.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        path.write_text(
            dumps(Settings(test_preparation=PreparationSettings(unused_pins=True)).document()),
            encoding="utf-8",
        )
        source = read(directory)
        before = content_digest(directory)
        destination = self.root / "edited.dra"
        destination.write_bytes(b"previous native work")
        native = Mock()
        with self.assertRaises(PlainEDAError) as caught:
            build(source, destination, self.root / "state", native, replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        self.assertEqual(caught.exception.diagnostic.location, "test_preparation.unused_pins")
        self.assertEqual(content_digest(directory), before)
        self.assertEqual(destination.read_bytes(), b"previous native work")
        native.run.assert_not_called()
        self.assertFalse((self.root / "state").exists())

    def test_compiled_package_requires_explicit_refdes_before_native_execution(self):
        source = read(ROOT / "docs/examples/footprint/contacts-basics")
        before = content_digest(source.root)
        destination = self.root / "library"
        destination.mkdir()
        (destination / "edited.dra").write_bytes(b"unextracted native work")
        previous = content_digest(destination)
        native = Mock()
        with self.assertRaises(PlainEDAError) as caught:
            build(source, destination, self.root / "state", native, library=True, replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "PACKAGE_REFDES_REQUIRED")
        self.assertEqual(caught.exception.diagnostic.location, "text")
        self.assertIn("REF DES/ASSEMBLY_TOP", caught.exception.diagnostic.remedy)
        self.assertEqual(content_digest(source.root), before)
        self.assertEqual(content_digest(destination), previous)
        native.run.assert_not_called()
        self.assertFalse((self.root / "state").exists())

    def test_malformed_and_unbounded_native_data_are_not_diagnostics(self):
        invalid = (
            FRAME + ' ("another expression")',
            FRAME[:-1],
            FRAME.replace("native-error/1", "native-error/2"),
            FRAME.replace('"NATIVE_CAPABILITY_UNAVAILABLE"', "nil"),
            FRAME.replace("NATIVE_CAPABILITY_UNAVAILABLE", "not a code"),
            FRAME.replace("Cannot preserve this mode.", "bad\\nmessage"),
            FRAME.replace("Cannot preserve this mode.", ""),
            FRAME.replace("Cannot preserve this mode.", "x" * 4097),
            FRAME.replace("shapes.dynamic.thermal_width", "x" * 1025),
            "x" * (failures.MAX_BYTES + 1),
        )
        for value in invalid:
            with self.subTest(value=value[:150]):
                self.path.write_text(value, encoding="utf-8")
                with self.assertRaises(PlainEDAError) as caught:
                    failures.read(self.path)
                self.assertEqual(caught.exception.diagnostic.code, "INVALID_NATIVE_DIAGNOSTIC")
        self.path.write_bytes(b"\xff")
        with self.assertRaises(PlainEDAError):
            failures.read(self.path)
        self.path.unlink()
        self.path.mkdir()
        with self.assertRaises(PlainEDAError):
            failures.read(self.path)

    def test_cli_retains_actionable_location_in_text_and_json(self):
        error = PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Cannot preserve this mode.",
            "shapes.dynamic.thermal_width",
            "Inspect the retained diagnostics.",
        )
        with (
            patch("plaineda.cli.serve_manual", side_effect=error),
            patch("plaineda.cli.manual_path", return_value=self.root),
        ):
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                self.assertEqual(main(["docs", "--no-open"]), 1)
            self.assertIn(error.diagnostic.location, output.getvalue())
            self.assertIn(error.diagnostic.remedy, output.getvalue())
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["docs", "--no-open", "--json"]), 1)
            payload = json.loads(output.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"], error.diagnostic.code)
            self.assertEqual(payload["location"], error.diagnostic.location)


if __name__ == "__main__":
    unittest.main()
