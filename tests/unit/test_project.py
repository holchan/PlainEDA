"""Project preferences are explicit, small TOML contexts with no storage paths."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.project import Project, load_project, resolve_project
from plaineda.core.workspace import initialize_workspace
from tests.support import temporary_directory


class ProjectTests(unittest.TestCase):
    def test_workspace_discovers_its_sole_top_level_project_and_explicit_wins(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            directory = workspace.root / workspace.paths.project
            automatic = directory / "automatic.toml"
            automatic.write_text(
                'schema = "plaineda/project/1"\nname = "Automatic"\nunits = "mm"\n',
                encoding="utf-8",
            )
            explicit = root / "explicit.toml"
            explicit.write_text(
                'schema = "plaineda/project/1"\nname = "Explicit"\nunits = "mil"\n',
                encoding="utf-8",
            )

            self.assertEqual(resolve_project(None, workspace), load_project(automatic))
            self.assertEqual(resolve_project(explicit, workspace), load_project(explicit))

    def test_workspace_without_project_uses_standalone_context(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")

            self.assertIsNone(resolve_project(None, workspace))
            self.assertIsNone(resolve_project(None, None))

    def test_multiple_workspace_projects_fail_closed(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            directory = workspace.root / workspace.paths.project
            for name in ("one.toml", "two.toml"):
                (directory / name).write_text(
                    'schema = "plaineda/project/1"\nname = "Project"\n',
                    encoding="utf-8",
                )

            with self.assertRaises(PlainEDAError) as raised:
                resolve_project(None, workspace)

        self.assertEqual(raised.exception.diagnostic.code, "PROJECT_SELECTION_AMBIGUOUS")

    def test_invalid_sole_workspace_project_does_not_fall_back(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            invalid = workspace.root / workspace.paths.project / "invalid.toml"
            invalid.write_text('schema = "wrong"\nname = "Invalid"\n', encoding="utf-8")

            with self.assertRaises(PlainEDAError) as raised:
                resolve_project(None, workspace)

        self.assertEqual(raised.exception.diagnostic.code, "PROJECT_SCHEMA_UNSUPPORTED")

    def test_loads_optional_unit_preferences_without_paths_or_design_membership(self):
        with temporary_directory() as root:
            manifest = root / "xeon.toml"
            manifest.write_text(
                'schema = "plaineda/project/1"\nname = "Xeon Board"\nunits = "mm"\naccuracy = 4\n',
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
                'schema = "plaineda/project/1"\nname = "Board"\n[paths]\ndesign = "design"\n',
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
