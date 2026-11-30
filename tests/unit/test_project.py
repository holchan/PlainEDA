"""Project preferences are explicit, small TOML contexts with no storage paths."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.project import (
    Project,
    load_project,
    preference_snapshot,
    project_at_root,
    resolve_project,
)
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.workspace import initialize_workspace
from tests.support import temporary_directory


class ProjectTests(unittest.TestCase):
    def test_cli_missing_root_preserves_source_diagnostic(self):
        with temporary_directory() as root:
            manifest = root / "study.toml"
            for arguments in (("validate", "--portable"), ("inspect",)):
                with self.subTest(command=arguments):
                    completed = subprocess.run(
                        [
                            sys.executable,
                            str(ROOT / "plaineda.py"),
                            "--_run",
                            "--json",
                            *arguments,
                            str(manifest),
                        ],
                        cwd=ROOT,
                        capture_output=True,
                        check=False,
                        text=True,
                        encoding="utf-8",
                        timeout=30,
                    )
                    self.assertEqual(completed.returncode, 1, completed.stderr)
                    diagnostic = json.loads(completed.stdout)
                    self.assertEqual(diagnostic["error"], "SOURCE_NOT_FOUND")
                    self.assertEqual(diagnostic["location"], str(manifest.resolve()))

    def test_portable_validation_rejects_malformed_toml_and_utf8(self):
        with temporary_directory() as root:
            manifest = root / "study.toml"
            for payload in (b"schema = [", b"\xff\xfe\x00"):
                with self.subTest(payload=payload):
                    manifest.write_bytes(payload)
                    completed = subprocess.run(
                        [
                            sys.executable,
                            str(ROOT / "plaineda.py"),
                            "--_run",
                            "--json",
                            "validate",
                            "--portable",
                            str(manifest),
                        ],
                        cwd=ROOT,
                        capture_output=True,
                        check=False,
                        text=True,
                        encoding="utf-8",
                        timeout=30,
                    )
                    self.assertEqual(completed.returncode, 1, completed.stderr)
                    diagnostic = json.loads(completed.stdout)
                    self.assertEqual(diagnostic["error"], "INVALID_TOML")
                    self.assertEqual(diagnostic["location"], str(manifest.resolve()))

    def test_project_recognition_preserves_changed_input_diagnostic(self):
        with temporary_directory() as root:
            manifest = root / "project.toml"
            manifest.write_text('schema="plaineda/project/1"\nname="Before"\n', encoding="utf-8")
            graph = SourceGraph()
            self.assertEqual(project_at_root(manifest, graph).name, "Before")
            manifest.write_text('schema="plaineda/project/1"\nname="After"\n', encoding="utf-8")

            with self.assertRaises(PlainEDAError) as raised:
                project_at_root(manifest, graph)

            self.assertEqual(raised.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(raised.exception.diagnostic.location, str(manifest.resolve()))

    def test_project_recognition_preserves_acquisition_remedy_and_location(self):
        graph = SourceGraph()
        failure = PlainEDAError(
            "INPUT_CHANGED",
            "The selected alias changed.",
            "selected-project-alias",
            "Restore the original link target or resolve the source again.",
        )
        with (
            patch.object(graph, "read_bytes", side_effect=failure),
            self.assertRaises(PlainEDAError) as raised,
        ):
            project_at_root(Path("project.toml"), graph)

        self.assertIs(raised.exception, failure)
        self.assertEqual(raised.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertEqual(raised.exception.diagnostic.location, "selected-project-alias")
        self.assertEqual(
            raised.exception.diagnostic.remedy,
            "Restore the original link target or resolve the source again.",
        )

    def test_explicit_project_decode_failures_keep_loader_diagnostic(self):
        with temporary_directory() as root:
            manifest = root / "project.toml"
            for payload in (b"schema = [", b"\xff\xfe\x00"):
                with self.subTest(payload=payload):
                    manifest.write_bytes(payload)
                    with self.assertRaises(PlainEDAError) as raised:
                        load_project(manifest)
                    self.assertEqual(raised.exception.diagnostic.code, "PROJECT_READ_FAILED")
                    self.assertEqual(raised.exception.diagnostic.location, str(manifest.resolve()))

    def test_project_readers_capture_only_the_project_selection(self):
        fixture = ROOT / "tests/fixtures/analysis/occurrence-contact"
        with temporary_directory() as root:
            occurrence = root / "occurrence-contact"
            shutil.copytree(fixture, occurrence)
            assembly = occurrence / "assembly"
            manifest = assembly / "project.toml"
            direct = load_project(manifest)
            validated = registry().validate(manifest, Context(Resolver(()))).project

            for project in (direct, validated):
                self.assertIsNotNone(project.snapshot)
                self.assertIn(
                    manifest.resolve(), {item.path for item in project.snapshot.inputs}
                )

            schematic = assembly / "schematic.toml"
            schematic.write_text(schematic.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            direct.snapshot.verify()
            validated.snapshot.verify()

            manifest.write_text(
                manifest.read_text(encoding="utf-8") + '\naccuracy = 3\n', encoding="utf-8"
            )
            for project in (direct, validated):
                with self.assertRaises(PlainEDAError) as raised:
                    project.snapshot.verify()
                self.assertEqual(raised.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertEqual(raised.exception.diagnostic.location, str(manifest.resolve()))

    def test_workspace_project_listing_failure_has_a_project_diagnostic(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            directory = workspace.root / workspace.paths.project
            failure = PermissionError("Project directory access denied")

            with (
                patch.object(Path, "iterdir", side_effect=failure),
                self.assertRaises(PlainEDAError) as raised,
            ):
                resolve_project(None, workspace)

            self.assertEqual(raised.exception.diagnostic.code, "PROJECT_READ_FAILED")
            self.assertEqual(raised.exception.diagnostic.location, str(directory))
            self.assertIs(raised.exception.__cause__, failure)

    def test_workspace_project_listing_failure_does_not_accept_partial_candidates(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            directory = workspace.root / workspace.paths.project
            selected = directory / "valid.toml"
            selected.write_text('schema="plaineda/project/1"\nname="Valid"\n', encoding="utf-8")
            failure = OSError("Project directory listing interrupted")

            def interrupted_listing() -> Iterator[Path]:
                yield selected
                raise failure

            with patch.object(Path, "iterdir", side_effect=interrupted_listing):
                with self.assertRaises(PlainEDAError) as raised:
                    resolve_project(None, workspace)
                self.assertEqual(resolve_project(selected, workspace), load_project(selected))

            self.assertEqual(raised.exception.diagnostic.code, "PROJECT_READ_FAILED")
            self.assertEqual(raised.exception.diagnostic.location, str(directory))
            self.assertIs(raised.exception.__cause__, failure)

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
        self.assertIs(
            preference_snapshot(project, unit="mm", accuracy=None), project.snapshot
        )
        self.assertIs(
            preference_snapshot(project, unit=None, accuracy=4), project.snapshot
        )
        self.assertIsNone(preference_snapshot(project, unit="mm", accuracy=4))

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

    def test_rejects_empty_and_whitespace_units(self):
        for units in ("", "   "):
            with self.subTest(units=units), temporary_directory() as root:
                manifest = root / "project.toml"
                manifest.write_text(
                    f'schema = "plaineda/project/1"\nname = "Board"\nunits = "{units}"\n',
                    encoding="utf-8",
                )

                with self.assertRaises(PlainEDAError) as raised:
                    load_project(manifest)

                self.assertEqual(raised.exception.diagnostic.code, "PROJECT_UNITS_INVALID")

    def test_rejects_control_characters_in_source_paths(self):
        for field_name in ("schematic", "board"):
            for escape in ("\\u0000", "\\u0001", "\\n", "\\u007f"):
                with self.subTest(field=field_name, escape=escape), temporary_directory() as root:
                    manifest = root / "project.toml"
                    manifest.write_text(
                        'schema = "plaineda/project/1"\n'
                        'name = "Board"\n'
                        f'{field_name} = "bad{escape}.toml"\n',
                        encoding="utf-8",
                    )

                    with self.assertRaises(PlainEDAError) as raised:
                        load_project(manifest)

                    self.assertEqual(
                        raised.exception.diagnostic.code, "PROJECT_SOURCE_PATH_INVALID"
                    )

    def test_source_paths_preserve_significant_whitespace(self):
        with temporary_directory() as root:
            spaced = root / " design.toml"
            spaced.write_text("spaced\n", encoding="utf-8")
            manifest = root / "project.toml"
            manifest.write_text(
                'schema = "plaineda/project/1"\nname = "Board"\n'
                'schematic = " design.toml"\nboard = "board.toml "\n',
                encoding="utf-8",
            )

            project = load_project(manifest)

            self.assertEqual(project.schematic, " design.toml")
            self.assertEqual(project.resolve_path(project.schematic), spaced.resolve())
            self.assertEqual(project.resolve_path(project.schematic).read_text(), "spaced\n")
            self.assertEqual(project.board, "board.toml ")

    @unittest.skipUnless(sys.platform == "win32", "Windows path anchors")
    def test_rejects_source_paths_with_incomplete_windows_anchors(self):
        for field_name in ("schematic", "board"):
            for locator in ("/design.toml", "\\design.toml", "C:design.toml", "C:"):
                with self.subTest(field=field_name, locator=locator), temporary_directory() as root:
                    manifest = root / "project.toml"
                    manifest.write_text(
                        'schema = "plaineda/project/1"\nname = "Board"\n'
                        f"{field_name} = '{locator}'\n",
                        encoding="utf-8",
                    )

                    with self.assertRaises(PlainEDAError) as raised:
                        load_project(manifest)

                    self.assertEqual(
                        raised.exception.diagnostic.code, "PROJECT_SOURCE_PATH_INVALID"
                    )
                    self.assertEqual(raised.exception.diagnostic.location, str(manifest))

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

    def test_project_invalid_utf8_and_extreme_integer_raise_typed_error(self):
        with temporary_directory() as root:
            p_utf8 = root / "bad_utf8.toml"
            p_utf8.write_bytes(b"\xff\xfe\x00")
            with self.assertRaises(PlainEDAError) as caught:
                load_project(p_utf8)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_READ_FAILED")

            p_int = root / "bad_int.toml"
            payload = b'schema="plaineda/project/1"\nname="Test"\nacc=' + b"9" * 4500 + b"\n"
            p_int.write_bytes(payload)
            with self.assertRaises(PlainEDAError) as caught:
                load_project(p_int)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_READ_FAILED")

    def test_symlinked_project_directory_and_file_are_rejected(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            p_dir = workspace.root / workspace.paths.project
            (p_dir / "chosen.toml").write_text(
                'schema="plaineda/project/1"\nname="Valid"\n', encoding="utf-8"
            )

            # Test directory symlink rejection
            def symlink_dir(path_obj: Path) -> bool:
                return path_obj == p_dir

            with patch.object(Path, "is_symlink", symlink_dir):
                with self.assertRaises(PlainEDAError) as caught:
                    resolve_project(None, workspace)
                self.assertEqual(caught.exception.diagnostic.code, "PROJECT_DIRECTORY_INVALID")

            # Test file symlink rejection
            chosen = p_dir / "chosen.toml"

            def symlink_file(path_obj: Path) -> bool:
                return path_obj == chosen

            with patch.object(Path, "is_symlink", symlink_file):
                with self.assertRaises(PlainEDAError) as caught:
                    resolve_project(None, workspace)
                self.assertEqual(caught.exception.diagnostic.code, "PROJECT_FILE_INVALID")


if __name__ == "__main__":
    unittest.main()
