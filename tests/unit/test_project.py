"""Project preferences are explicit, small TOML contexts with no storage paths."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.project import Project, load_project
from tests.support import temporary_directory


class ProjectTests(unittest.TestCase):
    def test_loads_optional_unit_preferences_without_paths_or_design_membership(self):
        with temporary_directory() as root:
            manifest = root / "xeon.toml"
            manifest.write_text(
                'schema = "plaineda/project/1"\n'
                'name = "Xeon Board"\n'
                'units = "mm"\n'
                "accuracy = 4\n",
                encoding="utf-8",
            )

            project = load_project(manifest)

        self.assertEqual(
            project,
            Project(manifest.resolve(), "Xeon Board", units="mm", accuracy=4),
        )

    def test_project_preferences_may_be_sparse(self):
        with temporary_directory() as root:
            manifest = root / "project.toml"
            manifest.write_text(
                'schema = "plaineda/project/1"\nname = "Board"\naccuracy = 3\n',
                encoding="utf-8",
            )

            project = load_project(manifest)

        self.assertIsNone(project.units)
        self.assertEqual(project.accuracy, 3)

    def test_rejects_path_fields_in_project(self):
        with temporary_directory() as root:
            manifest = root / "project.toml"
            manifest.write_text(
                'schema = "plaineda/project/1"\n'
                'name = "Board"\n'
                '[paths]\n'
                'design = "design"\n',
                encoding="utf-8",
            )

            with self.assertRaises(PlainEDAError) as raised:
                load_project(manifest)

        self.assertEqual(raised.exception.diagnostic.code, "PROJECT_FIELDS_INVALID")

    def test_invalid_explicit_project_fails_closed(self):
        with temporary_directory() as root:
            missing = root / "missing.toml"
            with self.assertRaises(PlainEDAError) as raised:
                load_project(missing)

        self.assertEqual(raised.exception.diagnostic.code, "PROJECT_FILE_REQUIRED")

    def test_rejects_noninteger_accuracy_and_unknown_schema(self):
        for content, expected in (
            (
                'schema = "plaineda/project/1"\nname = "Board"\naccuracy = true\n',
                "PROJECT_ACCURACY_INVALID",
            ),
            (
                'schema = "plaineda/project/2"\nname = "Board"\n',
                "PROJECT_SCHEMA_UNSUPPORTED",
            ),
        ):
            with self.subTest(expected=expected), temporary_directory() as root:
                manifest = root / "project.toml"
                manifest.write_text(content, encoding="utf-8")

                with self.assertRaises(PlainEDAError) as raised:
                    load_project(manifest)

                self.assertEqual(raised.exception.diagnostic.code, expected)


if __name__ == "__main__":
    unittest.main()
