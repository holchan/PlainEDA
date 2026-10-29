"""The public unit converter preserves complete source packages transactionally."""

from __future__ import annotations

import json
import shutil
import sys
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import model as board_model
from plaineda.board.source import write_source
from plaineda.cli import main
from plaineda.commands import convert as convert_command
from plaineda.core.document import load, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.core.workspace import initialize_workspace
from plaineda.footprint.package import read as read_footprint
from tests.support import temporary_directory


class ConvertCommandTests(unittest.TestCase):
    def workspace(self, root: Path):
        workspace, _ = initialize_workspace(root / "workspace")
        return workspace

    def project(self, workspace, *, units: str, accuracy: int) -> Path:
        path = workspace.root / workspace.paths.project / "xeon.toml"
        path.write_text(
            'schema = "plaineda/project/1"\n'
            'name = "Xeon"\n'
            f'units = "{units}"\n'
            f"accuracy = {accuracy}\n",
            encoding="utf-8",
        )
        return path

    def footprint(self, workspace, root: Path) -> Path:
        package = workspace.root / workspace.paths.design / "footprint"
        shutil.copytree(ROOT / "docs/examples/footprint/blank", package)
        (package / "author-note.txt").write_text("keep this note\n", encoding="utf-8")
        return package

    def board(self, workspace, root: Path) -> Path:
        package = workspace.root / workspace.paths.design / "board"
        package.mkdir(exist_ok=True)
        value = board_model.Board(
            EntityId("board:conversion-test"),
            "Conversion test",
            Units("mm", 4),
            design=board_model.BoardDesign(
                origin=board_model.Point(Decimal("1.2345"), Decimal("-0.0055"))
            ),
        )
        write_source(value, package / "board.toml")
        (package / "author-note.txt").write_text("keep this board note\n", encoding="utf-8")
        return package

    def invoke(self, arguments: list[str]) -> tuple[int, str]:
        output = StringIO()
        with redirect_stdout(output):
            result = main(arguments, checkout=ROOT)
        return result, output.getvalue()

    def test_footprint_output_uses_project_accuracy_and_keeps_package_relationships(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            self.project(workspace, units="mm", accuracy=2)
            package = self.footprint(workspace, root)
            original_digest = content_digest(package)
            original_manifest = load(package / "footprint.toml")
            destination = root / "converted-footprint"

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "footprint.toml"),
                    "--unit",
                    "mil",
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            converted = read_footprint(destination)
            self.assertEqual(converted.units, Units("mil", 2))
            self.assertEqual(content_digest(package), original_digest)
            self.assertEqual(
                load(destination / "footprint.toml").require("domains"),
                original_manifest.require("domains"),
            )
            self.assertEqual(
                (destination / "author-note.txt").read_text(encoding="utf-8"),
                "keep this note\n",
            )
            report = load(Path(result["report"]))
            conversion = table(report.require("report"))
            self.assertGreater(conversion.require("quantized_fields"), 0)
            self.assertEqual(result["in_place"], False)

    def test_footprint_default_is_in_place_and_keeps_unrelated_files(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package = self.footprint(workspace, root)

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "footprint.toml"),
                    "--unit",
                    "in",
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            converted = read_footprint(package)
            self.assertEqual(converted.units, Units("in", 4))
            self.assertEqual(
                (package / "author-note.txt").read_text(encoding="utf-8"),
                "keep this note\n",
            )
            self.assertTrue(Path(result["report"]).is_file())
            self.assertTrue(result["in_place"])

    def test_board_output_copy_converts_board_and_preserves_unrelated_input(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package = self.board(workspace, root)
            original_digest = content_digest(package)
            destination = root / "converted-board"

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "board.toml"),
                    "--unit",
                    "in",
                    "--accuracy",
                    "3",
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            converted = load(destination / "board.toml")
            self.assertEqual(converted.require("units"), "in")
            self.assertEqual(converted.require("accuracy"), 3)
            self.assertEqual(content_digest(package), original_digest)
            self.assertEqual(
                (destination / "author-note.txt").read_text(encoding="utf-8"),
                "keep this board note\n",
            )
            self.assertTrue(Path(result["report"]).is_file())
            self.assertFalse(result["in_place"])

    def test_board_output_converts_owned_footprints_without_losing_file_relationships(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package = workspace.root / workspace.paths.design / "routed-board"
            shutil.copytree(ROOT / "docs/examples/board/two-components-routed", package)
            original_digest = content_digest(package)
            destination = root / "converted-routed-board"

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "board.toml"),
                    "--unit",
                    "mil",
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            converted = load(destination / "board.toml")
            self.assertEqual(converted.require("units"), "mil")
            footprints = tuple(table(row) for row in converted.require("footprints"))
            self.assertEqual(len(footprints), 2)
            self.assertTrue(all(row.get("file") for row in footprints))
            for row in footprints:
                manifest = destination / str(row.require("file"))
                self.assertEqual(load(manifest).require("schema"), "plaineda/footprint/1")
                units = load(manifest.parent / "footprint.sources" / "design.toml")
                self.assertEqual(units.require("units"), "mil")
            self.assertEqual(content_digest(package), original_digest)
            self.assertTrue(Path(result["report"]).is_file())
            self.assertGreater(result["converted_fields"], 0)

    def test_board_default_is_in_place_and_reports_the_selected_accuracy(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            self.project(workspace, units="mil", accuracy=2)
            package = self.board(workspace, root)

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "board.toml"),
                    "--unit",
                    "in",
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            converted = load(package / "board.toml")
            self.assertEqual(converted.require("units"), "in")
            self.assertEqual(converted.require("accuracy"), 2)
            self.assertEqual(
                (package / "author-note.txt").read_text(encoding="utf-8"),
                "keep this board note\n",
            )
            self.assertTrue(Path(result["report"]).is_file())
            self.assertTrue(result["in_place"])

    def test_existing_output_failure_preserves_both_packages(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package = self.footprint(workspace, root)
            before = content_digest(package)
            destination = root / "existing-output"
            destination.mkdir()
            marker = destination / "keep.txt"
            marker.write_text("existing\n", encoding="utf-8")

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "footprint.toml"),
                    "--unit",
                    "mil",
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 1)
            self.assertIn("DESTINATION_EXISTS", output)
            self.assertEqual(content_digest(package), before)
            self.assertEqual(marker.read_text(encoding="utf-8"), "existing\n")

    def test_invalid_automatic_project_fails_before_any_publication(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            invalid = workspace.root / workspace.paths.project / "invalid.toml"
            invalid.write_text('schema = "unknown"\nname = "Invalid"\n', encoding="utf-8")
            package = self.footprint(workspace, root)
            before = content_digest(package)
            destination = root / "converted-footprint"

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "footprint.toml"),
                    "--unit",
                    "mil",
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 1)
            self.assertIn("PROJECT_SCHEMA_UNSUPPORTED", output)
            self.assertEqual(content_digest(package), before)
            self.assertFalse(destination.exists())

    def test_concurrent_source_change_aborts_the_grouped_publication(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package = self.footprint(workspace, root)
            note = package / "author-note.txt"
            destination = root / "converted-footprint"
            preserve = convert_command._preserve_unrelated_files

            def concurrent_edit(source_root, candidate_root, snapshot, manifest):
                note.write_text("concurrent author edit\n", encoding="utf-8")
                preserve(source_root, candidate_root, snapshot, manifest)

            with patch.object(
                convert_command,
                "_preserve_unrelated_files",
                side_effect=concurrent_edit,
            ):
                code, output = self.invoke(
                    [
                        "convert",
                        str(package / "footprint.toml"),
                        "--unit",
                        "mil",
                        "--output",
                        str(destination),
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )

            self.assertEqual(code, 1)
            self.assertIn("INPUT_CHANGED", output)
            self.assertFalse(destination.exists())
            self.assertEqual(note.read_text(encoding="utf-8"), "concurrent author edit\n")

    def test_native_binary_input_is_refused_before_output_publication(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            native = root / "source.brd"
            native.write_bytes(b"opaque fixture")
            destination = root / "converted-native"

            code, output = self.invoke(
                [
                    "convert",
                    str(native),
                    "--unit",
                    "mm",
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 1)
            self.assertIn("NATIVE_CONVERSION_UNAVAILABLE", output)
            self.assertFalse(destination.exists())
            self.assertEqual(native.read_bytes(), b"opaque fixture")


if __name__ == "__main__":
    unittest.main()
