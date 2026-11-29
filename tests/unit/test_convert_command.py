"""The public unit converter preserves complete source packages transactionally."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import model as board_model
from plaineda.board.source import load as load_board
from plaineda.board.source import write_source
from plaineda.cli import main
from plaineda.commands import convert as convert_command
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load, table
from plaineda.core.geometry import Circle, Point
from plaineda.core.resolution import Resolver
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.core.workspace import initialize_workspace
from plaineda.footprint.package import read as read_footprint
from plaineda.native.allegro.observation import Observation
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

    def board_with_copper_void(self, workspace, center: str) -> Path:
        package = workspace.root / workspace.paths.design / "copper-board"
        package.mkdir(exist_ok=True)
        value = board_model.Board(
            EntityId("board:copper-conversion-test"),
            "Copper conversion test",
            Units("mm", 2),
            technology=board_model.BoardTechnology(
                layers=(board_model.Layer("TOP"),),
            ),
            logical=board_model.BoardLogical(nets=(board_model.Net("TOP_NET"),)),
            copper=board_model.BoardCopper(
                shapes=(
                    board_model.CopperShape(
                        "TOP_NET",
                        "TOP",
                        Circle(Point(Decimal(0), Decimal(0)), Decimal(5)),
                        voids=(Circle(Point(Decimal(center), Decimal(0)), Decimal(2)),),
                    ),
                )
            ),
        )
        write_source(value, package / "board.toml")
        return package

    def invoke(self, arguments: list[str]) -> tuple[int, str]:
        output = StringIO()
        with redirect_stdout(output):
            result = main(arguments, checkout=ROOT)
        return result, output.getvalue()

    def shared_board(self, workspace) -> tuple[Path, Path]:
        package = workspace.root / workspace.paths.design / "consumer"
        package.mkdir()
        shared = package.parent / "library@rev/design.toml"
        shared.parent.mkdir()
        shared.write_text(
            'schema = "plaineda/board-design/1"\ndescription = "Original"\norigin = [1.25, 0]\n',
            encoding="utf-8",
        )
        (package / "board.toml").write_text(
            'schema = "plaineda/board/1"\nid = "board:consumer"\nname = "Consumer"\n'
            'units = "mm"\naccuracy = 2\n[design]\nref = "../library@rev/design.toml"\n',
            encoding="utf-8",
        )
        return package, shared

    def test_board_shared_ref_follows_original_after_copy_and_in_place_conversion(self):
        for in_place in (False, True):
            with self.subTest(in_place=in_place), temporary_directory() as root:
                workspace = self.workspace(root)
                package, shared = self.shared_board(workspace)
                destination = package if in_place else root / "copies/deeper/board"
                before = content_digest(package)
                shared_before = shared.read_bytes()
                options = [] if in_place else ["--output", str(destination)]
                if not in_place:
                    decoy = destination.parent / "library@rev/design.toml"
                    decoy.parent.mkdir(parents=True)
                    decoy.write_bytes(shared_before.replace(b"Original", b"Wrong target"))
                code, output = self.invoke(
                    [
                        "convert",
                        str(package / "board.toml"),
                        "--accuracy",
                        "3",
                        *options,
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )
                self.assertEqual(code, 0, output)
                converted = load_board(destination / "board.toml", Resolver(()).source_graph())
                self.assertEqual(converted.value.units, Units("mm", 3))
                self.assertEqual(converted.value.design.description, "Original")
                ref = table(load(destination / "board.toml").require("design")).require("ref")
                self.assertFalse(Path(str(ref)).is_absolute())
                self.assertEqual((destination / str(ref)).resolve(), shared.resolve())
                self.assertEqual(shared.read_bytes(), shared_before)
                if not in_place:
                    self.assertEqual(content_digest(package), before)
                shared.write_bytes(shared_before.replace(b"Original", b"Updated"))
                self.assertEqual(
                    load_board(destination / "board.toml").value.design.description, "Updated"
                )

    def test_shared_origin_rounding_refuses_without_package_or_report_changes(self):
        for in_place in (False, True):
            with self.subTest(in_place=in_place), temporary_directory() as root:
                workspace = self.workspace(root)
                package, shared = self.shared_board(workspace)
                before, shared_before = content_digest(package), shared.read_bytes()
                destination = root / "copies/deeper/board"
                options = [] if in_place else ["--output", str(destination)]
                code, output = self.invoke(
                    [
                        "convert",
                        str(package / "board.toml"),
                        "--accuracy",
                        "1",
                        *options,
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )
                self.assertEqual(code, 1, output)
                self.assertIn("BOARD_SHARED_SOURCE_CHANGED", output)
                self.assertIn("design", output)
                self.assertEqual(content_digest(package), before)
                self.assertEqual(shared.read_bytes(), shared_before)
                self.assertFalse(destination.exists())
                reports = workspace.root / workspace.paths.analysis / "unit-conversions"
                self.assertFalse(list(reports.glob("*.toml")))

    def test_concurrent_shared_input_change_aborts_output_and_report(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package, shared = self.shared_board(workspace)
            before = content_digest(package)
            destination = root / "converted"
            preserve = convert_command._preserve_unrelated_files

            def concurrent_edit(*args):
                preserve(*args)
                shared.write_bytes(shared.read_bytes().replace(b"Original", b"Concurrent"))

            with patch.object(convert_command, "_preserve_unrelated_files", concurrent_edit):
                code, output = self.invoke(
                    [
                        "convert",
                        str(package / "board.toml"),
                        "--accuracy",
                        "3",
                        "--output",
                        str(destination),
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )
            self.assertEqual(code, 1, output)
            self.assertIn("INPUT_CHANGED", output)
            self.assertEqual(content_digest(package), before)
            self.assertIn(b"Concurrent", shared.read_bytes())
            self.assertFalse(destination.exists())
            reports = workspace.root / workspace.paths.analysis / "unit-conversions"
            self.assertFalse(list(reports.glob("*.toml")))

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

    def test_board_copper_void_conversion_refuses_tangency_and_preserves_source(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package = self.board_with_copper_void(workspace, "2.96")
            before = content_digest(package)
            board_bytes = (package / "board.toml").read_bytes()

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "board.toml"),
                    "--accuracy",
                    "1",
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 1)
            self.assertIn("BOARD_INVALID_COPPER_VOID", output)
            self.assertEqual(content_digest(package), before)
            self.assertEqual((package / "board.toml").read_bytes(), board_bytes)

    def test_board_copper_void_cli_conversion_keeps_one_grid_clearance(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            package = self.board_with_copper_void(workspace, "2.94")

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "board.toml"),
                    "--accuracy",
                    "1",
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 0, output)
            converted = load(package / "board.toml")
            self.assertEqual(converted.require("accuracy"), 1)
            copper_ref = table(converted.require("copper")).require("file")
            copper_document = load(package / str(copper_ref))
            void_center = table(copper_document).require("shapes")
            self.assertEqual(
                table(void_center[0]).require("voids")[0].require("center")[0],
                Decimal("2.9"),
            )

    def test_explicit_project_overrides_the_automatically_discovered_project(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            self.project(workspace, units="mm", accuracy=2)
            explicit = root / "explicit-project.toml"
            explicit.write_text(
                'schema = "plaineda/project/1"\nname = "Explicit"\nunits = "in"\naccuracy = 3\n',
                encoding="utf-8",
            )
            package = self.board(workspace, root)

            code, output = self.invoke(
                [
                    "convert",
                    str(package / "board.toml"),
                    "--project",
                    str(explicit),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ]
            )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            converted = load(package / "board.toml")
            self.assertEqual(converted.require("units"), "in")
            self.assertEqual(converted.require("accuracy"), 3)
            self.assertEqual(result["target_units"], "in")
            self.assertEqual(result["target_accuracy"], 3)

    def test_convert_auto_discovers_workspace_project_and_accuracy_flag_overrides(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            self.project(workspace, units="mil", accuracy=2)
            package = self.board(workspace, root)
            destination = root / "converted-board"

            with patch("plaineda.cli.Path.cwd", return_value=workspace.root):
                code, output = self.invoke(
                    [
                        "convert",
                        str(package / "board.toml"),
                        "--accuracy",
                        "3",
                        "--output",
                        str(destination),
                        "--json",
                    ]
                )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            converted = load(destination / "board.toml")
            self.assertEqual(converted.require("units"), "mil")
            self.assertEqual(converted.require("accuracy"), 3)
            self.assertEqual(result["target_units"], "mil")
            self.assertEqual(result["target_accuracy"], 3)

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

    def test_native_output_requires_the_same_extension_before_publication(self):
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
            self.assertIn("NATIVE_OUTPUT_EXTENSION_MISMATCH", output)
            self.assertFalse(destination.exists())
            self.assertEqual(native.read_bytes(), b"opaque fixture")

    def test_native_no_change_preparation_reports_owner_comparison_not_run(self):
        units = Units("mm", 4)
        args = argparse.Namespace(unit=None, accuracy=None)

        with temporary_directory() as root:
            observed = SimpleNamespace(board=SimpleNamespace(units=units))
            with (
                patch("plaineda.native.allegro.runtime.Runtime.discover", return_value=object()),
                patch("plaineda.native.allegro.board.port.AllegroBoardPort") as port_type,
                patch("plaineda.board.engine.audit") as audit,
                patch.object(convert_command, "convert_board_units") as convert_units,
            ):
                port_type.return_value.inspect_native.return_value = observed

                prepared = convert_command._prepare_native_board(
                    root / "source.brd",
                    root / "work",
                    args,
                    resolver=cast(Resolver, None),
                    project=None,
                )

            self.assertEqual(prepared.method, "native-copy-no-change")
            self.assertEqual(prepared.typed_owner_comparison, "NOT_RUN")
            port_type.return_value.inspect_native.assert_called_once()
            audit.assert_not_called()
            convert_units.assert_not_called()

    def test_footprint_native_no_change_preparation_skips_typed_conversion(self):
        from plaineda.native.allegro import observation, source_reader

        units = Units("mm", 4)
        args = argparse.Namespace(unit=None, accuracy=None)
        before = cast(Observation, object())

        with temporary_directory() as root:
            with (
                patch("plaineda.native.allegro.runtime.Runtime.discover", return_value=object()),
                patch.object(observation, "observe", return_value=before),
                patch.object(source_reader, "read_units", return_value=units) as read_units,
                patch.object(source_reader, "read") as read_sources,
                patch.object(convert_command, "convert_sources_units") as convert_units,
            ):
                prepared = convert_command._prepare_native_footprint(
                    root / "source.dra", root / "work", args, project=None
                )

            self.assertEqual(prepared.method, "native-copy-no-change")
            self.assertEqual(prepared.typed_owner_comparison, "NOT_RUN")
            read_units.assert_called_once_with(before)
            read_sources.assert_not_called()
            convert_units.assert_not_called()

    def test_native_no_change_reports_not_run_and_preserves_bytes_for_brd_and_dra(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            units = Units("mm", 4)
            for suffix, prepare_name in (
                (".brd", "_prepare_native_board"),
                (".dra", "_prepare_native_footprint"),
            ):
                with self.subTest(suffix=suffix):
                    native = root / f"source{suffix}"
                    original = b"unchanged native design"
                    native.write_bytes(original)
                    prepared = convert_command._NativeConversion(
                        native,
                        units,
                        units,
                        convert_command._empty_conversion_report(units, units),
                        "native-copy-no-change",
                        "NOT_RUN",
                    )

                    with patch.object(convert_command, prepare_name, return_value=prepared):
                        code, output = self.invoke(
                            [
                                "convert",
                                str(native),
                                "--workspace",
                                str(workspace.root),
                                "--json",
                            ]
                        )

                    self.assertEqual(code, 0, output)
                    result = json.loads(output)
                    self.assertEqual(native.read_bytes(), original)
                    self.assertEqual(Path(result["output"]).read_bytes(), original)
                    report = load(Path(result["report"]))
                    self.assertEqual(report.require("method"), "native-copy-no-change")
                    self.assertEqual(report.require("typed_owner_comparison"), "NOT_RUN")

    def test_native_in_place_replaces_only_after_verified_candidate_is_staged(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            native = root / "source.brd"
            native.write_bytes(b"original board")
            candidate = root / "verified-candidate.brd"
            candidate.write_bytes(b"verified converted board")
            prepared = convert_command._NativeConversion(
                candidate,
                Units("mm", 4),
                Units("mil", 4),
                convert_command._empty_conversion_report(Units("mm", 4), Units("mil", 4)),
                "test-independent-reopen",
                "PASSED",
            )

            with patch.object(convert_command, "_prepare_native_board", return_value=prepared):
                code, output = self.invoke(
                    [
                        "convert",
                        str(native),
                        "--unit",
                        "mil",
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )

            self.assertEqual(code, 0, output)
            result = json.loads(output)
            self.assertTrue(result["in_place"])
            self.assertEqual(native.read_bytes(), b"verified converted board")
            self.assertTrue(Path(result["report"]).is_file())
            report = load(Path(result["report"]))
            self.assertEqual(report.require("typed_owner_comparison"), "PASSED")

    def test_native_in_place_race_preserves_concurrent_source_and_publishes_no_report(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            native = root / "source.brd"
            native.write_bytes(b"original board")
            candidate = root / "verified-candidate.brd"
            candidate.write_bytes(b"verified converted board")
            prepared = convert_command._NativeConversion(
                candidate,
                Units("mm", 4),
                Units("mil", 4),
                convert_command._empty_conversion_report(Units("mm", 4), Units("mil", 4)),
                "test-independent-reopen",
                "PASSED",
            )

            def concurrent_edit(source: Path, *_args, **_kwargs):
                source.write_bytes(b"concurrent operator edit")
                return prepared

            with patch.object(
                convert_command, "_prepare_native_board", side_effect=concurrent_edit
            ):
                code, output = self.invoke(
                    [
                        "convert",
                        str(native),
                        "--unit",
                        "mil",
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )

            self.assertEqual(code, 1)
            self.assertIn("INPUT_CHANGED", output)
            self.assertEqual(native.read_bytes(), b"concurrent operator edit")
            report_directory = workspace.root / workspace.paths.analysis / "unit-conversions"
            reports = list(report_directory.glob("*.toml")) if report_directory.exists() else []
            self.assertFalse(reports)

    def test_explicit_mil5_refuses_before_allegro_and_output_publication(self):
        with temporary_directory() as root:
            workspace = self.workspace(root)
            native = root / "source.brd"
            native.write_bytes(b"opaque fixture")
            destination = root / "converted.brd"

            with patch("plaineda.native.allegro.runtime.Runtime.discover") as discover:
                code, output = self.invoke(
                    [
                        "convert",
                        str(native),
                        "--unit",
                        "mil",
                        "--accuracy",
                        "5",
                        "--output",
                        str(destination),
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )

            self.assertEqual(code, 1)
            self.assertIn("BOARD_ACCURACY_NOT_CERTIFIED", output)
            discover.assert_not_called()
            self.assertFalse(destination.exists())
            self.assertEqual(native.read_bytes(), b"opaque fixture")

    def test_original_mil5_profile_is_preserved_and_refused_for_conversion(self):
        with self.assertRaises(PlainEDAError) as raised:
            convert_command._require_native_source_profile(Units("mil", 5), Units("mm", 4), ".dra")

        self.assertEqual(raised.exception.diagnostic.code, "NATIVE_SOURCE_ACCURACY_UNCERTIFIED")


if __name__ == "__main__":
    unittest.main()
