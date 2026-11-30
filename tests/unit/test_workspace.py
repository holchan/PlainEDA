"""Protect portable identities, discovery precedence, and existing user files."""

import contextlib
import io
import json
import shutil
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.workspace import (
    Mount,
    WorkspaceError,
    discover_workspace,
    initialize_workspace,
    load_workspace,
    portable_path,
)
from plaineda.documentation import manual_path
from tests.support import temporary_directory


class WorkspaceTests(unittest.TestCase):
    """Exercise behavior that could lose work or bind source to one installation."""

    def setUp(self):
        self.temporary = temporary_directory()
        self.base = self.temporary.__enter__()
        self.addCleanup(self.temporary.__exit__, None, None, None)
        self.root = self.base / "Workspace com espaços 日本語"

    def initialize(self):
        return initialize_workspace(self.root, "Example workspace")[0]

    def change(self, old, new):
        path = self.root / "plaineda.toml"
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    def add_mount(self, name, path, read_only):
        manifest = self.root / "plaineda.toml"
        with manifest.open("a", encoding="utf-8") as stream:
            stream.write(
                f'\n[[mounts]]\nname = "{name}"\npath = "{path}"\n'
                f"read_only = {str(read_only).lower()}\n"
            )

    def test_initialization_is_stable_and_does_not_fabricate_a_lock(self):
        first = self.initialize()
        manifest = (self.root / "plaineda.toml").read_bytes()
        second, created = initialize_workspace(self.root, "Different name")
        self.assertFalse(created)
        self.assertEqual(first, second)
        self.assertEqual(manifest, (self.root / "plaineda.toml").read_bytes())
        self.assertNotIn(b"id =", manifest)
        self.assertNotIn(b"[[mounts]]", manifest)
        self.assertEqual(first.mounts[0].name, "local")
        self.assertFalse((self.root / "plaineda.lock.toml").exists())

    def test_relocation_preserves_configuration_without_workspace_identity(self):
        first = self.initialize()
        destination = self.base / "Other checkout" / "workspace"
        shutil.copytree(self.root, destination)
        second = load_workspace(destination)
        self.assertIsNone(first.id)
        self.assertIsNone(second.id)
        self.assertEqual(first.paths, second.paths)
        self.assertEqual(first.mounts, second.mounts)
        self.assertNotEqual(first.root, second.root)

    def test_legacy_manifest_with_id_and_local_mount_remains_readable(self):
        self.root.mkdir()
        manifest = self.root / "plaineda.toml"
        manifest.write_text(
            'schema = "plaineda/workspace/1"\n'
            'id = "workspace:ae5481d7-14f4-47f5-8ab2-ea724d037c50"\n'
            'name = "Legacy workspace"\n\n'
            '[paths]\nlibrary = "library"\ndesign = "design"\nproject = "project"\n'
            'analysis = "analysis"\nnative = "native"\nstate = ".plaineda"\n\n'
            '[[mounts]]\nname = "local"\npath = "library"\nread_only = false\n',
            encoding="utf-8",
        )
        workspace = load_workspace(self.root)
        self.assertEqual(workspace.id, "workspace:ae5481d7-14f4-47f5-8ab2-ea724d037c50")
        self.assertEqual(workspace.mounts, (Mount("local", "library", False),))
        before = manifest.read_bytes()
        same, created = initialize_workspace(self.root, "Do not rewrite")
        self.assertFalse(created)
        self.assertEqual(same, workspace)
        self.assertEqual(manifest.read_bytes(), before)

    def snapshot(self, root):
        if not root.exists():
            return None
        return {
            path.relative_to(root).as_posix(): (
                "directory" if path.is_dir() else "file",
                None if path.is_dir() else path.read_bytes(),
            )
            for path in root.rglob("*")
        }

    def assert_authoring_directories(self, root):
        for relative in (
            "library/symbol",
            "library/footprint",
            "design/schematic",
            "design/board",
            "project",
            "analysis",
        ):
            self.assertTrue((root / relative).is_dir(), relative)

    def test_cli_initialization_refuses_obstructions_without_changing_tree(self):
        for obstruction in ("design", "analysis", "library/symbol"):
            with self.subTest(obstruction=obstruction):
                target = self.base / obstruction.replace("/", "-")
                target.mkdir()
                if obstruction == "analysis":
                    (target / "library").mkdir()
                    (target / "design").mkdir()
                blocked = target / obstruction
                blocked.parent.mkdir(parents=True, exist_ok=True)
                blocked.write_bytes(b"preserve this file\r\n\x00")
                before = self.snapshot(target)
                with (
                    contextlib.redirect_stdout(io.StringIO()) as output,
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(main(["init", str(target), "--json"]), 1)
                message = json.loads(output.getvalue())["message"]
                self.assertIn(obstruction, message.replace("\\", "/"))
                self.assertEqual(self.snapshot(target), before)
                blocked.rename(self.base / (target.name + "-obstruction"))
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["init", str(target), "--json"]), 0)
                self.assertTrue(json.loads(output.getvalue())["created"])
                self.assert_authoring_directories(target)
                load_workspace(target)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["init", str(target), "--json"]), 0)
                self.assertFalse(json.loads(output.getvalue())["created"])

    def test_initialization_failure_does_not_leave_manifest_and_retry_repairs(self):
        original_mkdir = Path.mkdir
        custom_ignore = b"# custom policy\r\nlocal-data/\r\n"
        for existing in (False, True):
            with self.subTest(existing=existing):
                parent = self.base / str(existing)
                target = parent / "failing_ws"
                if existing:
                    (target / "library").mkdir(parents=True)
                    (target / ".gitignore").write_bytes(custom_ignore)
                before = self.snapshot(target)

                def injection(path, *args, target_root=target, **kwargs):
                    if path == target_root / "project":
                        raise OSError("simulated directory creation failure")
                    return original_mkdir(path, *args, **kwargs)

                with patch.object(Path, "mkdir", injection), self.assertRaisesRegex(
                    OSError, "simulated directory creation failure"
                ):
                    initialize_workspace(target, "fail_test")
                self.assertEqual(self.snapshot(target), before)
                self.assertEqual(parent.exists(), existing)
                _, created = initialize_workspace(target, "fail_test")
                self.assertTrue(created)
                self.assert_authoring_directories(target)
                load_workspace(target)
                if existing:
                    self.assertEqual((target / ".gitignore").read_bytes(), custom_ignore)

    def test_initialization_io_failure_removes_opened_output_and_created_directories(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                parent = self.base / str(existing)
                target = parent / "workspace"
                custom_ignore = b"# keep bytes\r\nprivate/\r\n"
                if existing:
                    (target / "library").mkdir(parents=True)
                    (target / ".gitignore").write_bytes(custom_ignore)
                before = self.snapshot(target)

                def fail_sync(descriptor, target_root=target):
                    self.assertTrue((target_root / "plaineda.toml").is_file())
                    self.assertTrue((target_root / ".gitignore").is_file())
                    self.assert_authoring_directories(target_root)
                    raise OSError("simulated output failure")

                with (
                    patch("plaineda.core.workspace.os.fsync", side_effect=fail_sync),
                    self.assertRaisesRegex(OSError, "simulated output failure"),
                ):
                    initialize_workspace(target)
                self.assertEqual(self.snapshot(target), before)
                self.assertEqual(parent.exists(), existing)
                _, created = initialize_workspace(target)
                self.assertTrue(created)
                self.assert_authoring_directories(target)
                if existing:
                    self.assertEqual((target / ".gitignore").read_bytes(), custom_ignore)

    def test_final_manifest_load_failure_rolls_back_initialization(self):
        target = self.base / "missing-parent" / "workspace"
        with patch(
            "plaineda.core.workspace.load_workspace",
            side_effect=WorkspaceError("simulated load failure"),
        ), self.assertRaisesRegex(WorkspaceError, "simulated load failure"):
            initialize_workspace(target)
        self.assertFalse(target.parent.exists())
        self.assertTrue(initialize_workspace(target)[1])

    def test_directory_created_by_competing_caller_is_not_owned(self):
        self.root.mkdir()
        original_mkdir = Path.mkdir
        library = self.root / "library"

        def injection(path, *args, **kwargs):
            if path == library:
                original_mkdir(path)
                raise FileExistsError("created by another caller")
            if path == self.root / "project":
                raise OSError("simulated directory creation failure")
            return original_mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", injection), self.assertRaisesRegex(
            OSError, "simulated directory creation failure"
        ):
            self.initialize()
        self.assertEqual(self.snapshot(self.root), {"library": ("directory", None)})

    def test_initialization_preserves_current_and_legacy_manifest_only_workspaces(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                target = self.base / str(legacy)
                initialize_workspace(target)
                manifest = target / "plaineda.toml"
                if legacy:
                    manifest.write_text(
                        'id = "workspace:ae5481d7-14f4-47f5-8ab2-ea724d037c50"\n'
                        + manifest.read_text(encoding="utf-8")
                        + '\n[[mounts]]\nname = "local"\npath = "library"\nread_only = false\n',
                        encoding="utf-8",
                    )
                for path in sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                    if path.is_dir():
                        path.rmdir()
                    elif path != manifest:
                        path.unlink()
                before = self.snapshot(target)
                workspace, created = initialize_workspace(target, "Do not rewrite")
                self.assertFalse(created)
                self.assertEqual(workspace, load_workspace(target))
                self.assertEqual(self.snapshot(target), before)
                self.assertEqual(list(target.iterdir()), [manifest])

    def test_malformed_legacy_identity_is_rejected_without_rewriting_source(self):
        self.root.mkdir()
        manifest = self.root / "plaineda.toml"
        valid_paths = (
            '[paths]\nlibrary = "library"\ndesign = "design"\nproject = "project"\n'
            'analysis = "analysis"\nnative = "native"\nstate = ".plaineda"\n'
        )
        malformed_identities = (
            ("workspace:not-a-uuid", "id must be workspace:<UUID>"),
            (
                "workspace:AE5481D7-14F4-47F5-8AB2-EA724D037C50",
                "canonical workspace:<UUID> spelling",
            ),
        )
        for identifier, diagnostic in malformed_identities:
            with self.subTest(identifier=identifier):
                manifest.write_text(
                    'schema = "plaineda/workspace/1"\n'
                    f'id = "{identifier}"\n'
                    'name = "Legacy workspace"\n\n'
                    f"{valid_paths}",
                    encoding="utf-8",
                )
                before = manifest.read_bytes()
                with self.assertRaisesRegex(WorkspaceError, diagnostic):
                    load_workspace(self.root)
                self.assertEqual(manifest.read_bytes(), before)
                self.assertEqual(list(self.root.iterdir()), [manifest])

    def test_implicit_local_provider_coexists_with_named_mounts(self):
        self.initialize()
        self.add_mount("parts", "library/parts", True)
        loaded = load_workspace(self.root)
        self.assertEqual(
            loaded.mounts,
            (Mount("local", "library", False), Mount("parts", "library/parts", True)),
        )

    def test_legacy_manifest_with_local_mount_without_id_remains_readable(self):
        self.initialize()
        self.add_mount("local", "library", False)
        self.add_mount("parts", "library/parts", True)
        manifest = self.root / "plaineda.toml"
        before = manifest.read_bytes()
        workspace = load_workspace(self.root)
        self.assertIsNone(workspace.id)
        self.assertEqual(
            workspace.mounts,
            (Mount("local", "library", False), Mount("parts", "library/parts", True)),
        )
        self.assertEqual(manifest.read_bytes(), before)

    def test_manifest_validation_error_preserves_value_error_and_diagnostic_contracts(self):
        self.initialize()
        self.change('schema = "plaineda/workspace/1"', 'schema = "unsupported"')
        manifest = self.root / "plaineda.toml"
        before = manifest.read_bytes()
        with self.assertRaises(ValueError) as caught:
            load_workspace(self.root)
        error = caught.exception
        self.assertIsInstance(error, WorkspaceError)
        self.assertIsInstance(error, PlainEDAError)
        self.assertEqual(error.diagnostic.code, "WORKSPACE_CONFIGURATION_INVALID")
        self.assertEqual(error.diagnostic.message, "Unsupported workspace schema: 'unsupported'")
        self.assertEqual(str(error), error.diagnostic.message)
        self.assertEqual(error.diagnostic.location, f"{manifest}:schema")
        self.assertEqual(error.diagnostic.remedy, "Set schema to 'plaineda/workspace/1'.")
        self.assertEqual(manifest.read_bytes(), before)

    def test_existing_files_are_preserved(self):
        self.root.mkdir()
        source = self.root / "work.brd"
        source.write_bytes(b"unextracted work")
        with self.assertRaises(WorkspaceError):
            initialize_workspace(self.root)
        self.assertEqual(source.read_bytes(), b"unextracted work")
        self.assertEqual(list(self.root.iterdir()), [source])

    def test_noop_initialization_preserves_native_edits(self):
        first = self.initialize()
        native = self.root / "native" / "work.brd"
        native.parent.mkdir()
        native.write_bytes(b"unextracted work")
        self.assertEqual(initialize_workspace(self.root)[0], first)
        self.assertEqual(native.read_bytes(), b"unextracted work")

    def test_unknown_schema_is_rejected_without_rewriting(self):
        self.initialize()
        self.change("plaineda/workspace/1", "plaineda/workspace/99")
        before = (self.root / "plaineda.toml").read_bytes()
        with self.assertRaises(WorkspaceError):
            initialize_workspace(self.root)
        self.assertEqual(before, (self.root / "plaineda.toml").read_bytes())

    def test_unknown_fields_are_rejected(self):
        self.initialize()
        self.change("[paths]", "unexpected = true\n\n[paths]")
        with self.assertRaises(WorkspaceError):
            load_workspace(self.root)

    def test_nonportable_paths_are_rejected(self):
        for value in (
            "",
            "../outside",
            "/absolute",
            "C:/outside",
            "a\\b",
            "a//b",
            "a/./b",
            "NUL",
            "COM1.txt",
            "CONIN$",
            "CONOUT$.txt",
            "COM¹",
            "library/LPT²",
            "path\ud800",
            "path\udc80",
            "folder.",
            "folder ",
            "a:stream",
            "a\x00b",
        ):
            with self.subTest(value=value), self.assertRaises(WorkspaceError):
                portable_path(self.base, value)

    def test_role_overlap_is_rejected_case_insensitively(self):
        for value in ("LIBRARY", "library/private"):
            with self.subTest(value=value):
                self.initialize()
                self.change('design = "design"', f'design = "{value}"')
                with self.assertRaises(WorkspaceError):
                    load_workspace(self.root)
                self.change(f'design = "{value}"', 'design = "design"')

    def test_mounts_cannot_escape_the_declared_library(self):
        self.initialize()
        self.add_mount("parts", "native", True)
        with self.assertRaises(WorkspaceError):
            load_workspace(self.root)

    def test_malformed_mount_boolean_is_rejected(self):
        self.initialize()
        self.add_mount("parts", "library/parts", True)
        self.change("read_only = true", 'read_only = "false"')
        with self.assertRaises(WorkspaceError):
            load_workspace(self.root)

    def test_explicit_selection_takes_precedence(self):
        self.initialize()
        other, _ = initialize_workspace(self.base / "Other")
        self.assertEqual(discover_workspace(self.root, other.root), other)

    def test_invalid_explicit_selection_does_not_fall_back(self):
        self.initialize()
        with self.assertRaises(WorkspaceError):
            discover_workspace(self.root, self.base / "Missing")

    def test_nearest_manifest_takes_precedence_over_checkout_default(self):
        self.initialize()
        checkout = self.base / "Tool"
        initialize_workspace(checkout / "workspace")
        self.assertEqual(
            discover_workspace(self.root / "design/board", checkout=checkout),
            load_workspace(self.root),
        )

    def test_checkout_default_is_independent_of_current_directory(self):
        self.initialize()
        checkout = self.base / "Tool"
        default, _ = initialize_workspace(checkout / "workspace")
        self.assertEqual(discover_workspace(self.base, checkout=checkout), default)

    def test_manifest_inspection_does_not_recreate_empty_directories(self):
        self.initialize()
        for path in sorted(self.root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
            if path.is_dir():
                path.rmdir()
        before = list(self.root.iterdir())
        load_workspace(self.root)
        self.assertEqual(before, list(self.root.iterdir()))

    def test_valid_symlink_cannot_escape_workspace(self):
        self.initialize()
        outside = self.base / "outside"
        outside.mkdir()
        link = self.root / "escape"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Creating symlinks requires a platform permission.")
        with self.assertRaises(WorkspaceError):
            portable_path(self.root, "escape")

    def test_cli_reports_manifest_errors_with_nonzero_exit(self):
        self.initialize()
        self.change('schema = "plaineda/workspace/1"', 'schema = "unsupported"')
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(["--workspace", str(self.root), "status"]), 1)
        self.assertIn("Unsupported workspace schema", error.getvalue())

    def test_status_reports_malformed_selected_manifest_without_rewriting(self):
        self.initialize()
        manifest = self.root / "plaineda.toml"
        manifest.write_bytes(b"[paths\r\n")
        before = manifest.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(["--workspace", str(self.root), "status"]), 1)
        self.assertIn("Invalid TOML in workspace manifest:", error.getvalue())
        self.assertIn("line 1", error.getvalue())
        self.assertIn(f"At: {manifest}", error.getvalue())
        self.assertIn("Repair the manifest TOML syntax and try again.", error.getvalue())
        self.assertEqual(manifest.read_bytes(), before)

    def test_status_json_diagnoses_workspace_selection_and_manifest_reading(self):
        self.initialize()
        before = (self.root / "plaineda.toml").read_bytes()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(
                main(["--workspace", str(self.base / "Missing"), "--json", "status"]), 1
            )
        missing = json.loads(output.getvalue())
        self.assertEqual(missing["error"], "SOURCE_NOT_FOUND")
        self.assertEqual(Path(missing["location"]), self.base / "Missing" / "plaineda.toml")
        self.assertEqual(missing["remedy"], "Select the directory containing the manifest.")
        self.assertEqual(before, (self.root / "plaineda.toml").read_bytes())

        with patch(
            "plaineda.cli.discover_workspace", return_value=None
        ), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--json", "status"]), 1)
        required = json.loads(output.getvalue())
        self.assertEqual(required["error"], "WORKSPACE_REQUIRED")
        self.assertEqual(required["remedy"], "Select a workspace or initialize a new one.")

        manifest = self.root / "plaineda.toml"
        manifest.unlink()
        manifest.mkdir()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--workspace", str(self.root), "--json", "status"]), 1)
        unreadable = json.loads(output.getvalue())
        self.assertEqual(unreadable["error"], "WORKSPACE_READ_FAILED")
        self.assertEqual(unreadable["location"], str(manifest))

    def test_status_json_preserves_toml_parser_detail_and_field_locations(self):
        self.initialize()
        manifest = self.root / "plaineda.toml"
        original = manifest.read_text(encoding="utf-8")
        manifest.write_text("[paths\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--workspace", str(self.root), "--json", "status"]), 1)
        invalid_toml = json.loads(output.getvalue())
        self.assertEqual(invalid_toml["error"], "INVALID_TOML")
        self.assertIn("line 1", invalid_toml["message"])
        self.assertEqual(invalid_toml["location"], str(manifest))

        manifest.write_text(
            original.replace('design = "design"', 'design = "library/private"'),
            encoding="utf-8",
        )
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--workspace", str(self.root), "--json", "status"]), 1)
        overlap = json.loads(output.getvalue())
        self.assertEqual(overlap["error"], "WORKSPACE_CONFIGURATION_INVALID")
        self.assertTrue(overlap["location"].endswith(":paths.design"))
        self.assertIn("paths.library", overlap["message"])

        manifest.write_text(
            original
            + '\n[[mounts]]\nname = "parts"\npath = "library/parts"\nread_only = true\n'
            + '\n[[mounts]]\nname = "parts"\npath = "library/other"\nread_only = true\n',
            encoding="utf-8",
        )
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--workspace", str(self.root), "--json", "status"]), 1)
        duplicate = json.loads(output.getvalue())
        self.assertEqual(duplicate["error"], "WORKSPACE_CONFIGURATION_INVALID")
        self.assertTrue(duplicate["location"].endswith(":mounts[1].name"))
        self.assertIn("Rename", duplicate["remedy"])

        manifest.write_text(
            original
            + '\n[[mounts]]\nname = "parts"\npath = "library/parts"\nread_only = true\n',
            encoding="utf-8",
        )
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--workspace", str(self.root), "--json", "status"]), 0)
        valid = json.loads(output.getvalue())
        self.assertEqual([mount["name"] for mount in valid["mounts"]], ["local", "parts"])

    def test_cli_home_does_not_wait_for_piped_input(self):
        self.initialize()
        with patch("sys.stdin", io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--workspace", str(self.root)]), 0)
        self.assertIn("Example workspace", out.getvalue())

    def test_machine_workspace_status_omits_workspace_uuid(self):
        self.initialize()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--workspace", str(self.root), "--json", "status"]), 0)
        document = json.loads(out.getvalue())
        self.assertNotIn("id", document)
        self.assertNotIn("identity", document)

    def test_terminal_menu_can_inspect_workspace_and_exit(self):
        self.initialize()
        with (
            contextlib.redirect_stdout(io.StringIO()) as out,
            patch("sys.stdin.isatty", return_value=True),
            patch.object(out, "isatty", return_value=True),
            patch("builtins.input", side_effect=["1", "0"]),
        ):
            self.assertEqual(main(["--workspace", str(self.root)]), 0)
        self.assertIn("Manifest:  valid", out.getvalue())

    def test_terminal_menu_creates_each_source_without_requiring_a_workspace(self):
        for choice, name in (("4", "footprint"), ("5", "symbol"), ("6", "schematic")):
            destination = self.base / (name if name == "footprint" else name + ".toml")
            with (
                self.subTest(domain=name),
                contextlib.redirect_stdout(io.StringIO()) as out,
                patch("plaineda.cli.discover_workspace", return_value=None),
                patch("sys.stdin.isatty", return_value=True),
                patch.object(out, "isatty", return_value=True),
                patch("builtins.input", side_effect=[choice, "Example", str(destination), "0"]),
            ):
                self.assertEqual(main([]), 0)
            self.assertTrue(
                (destination / "footprint.toml").is_file()
                if name == "footprint"
                else destination.is_file()
            )

    def test_documentation_path_does_not_depend_on_cwd(self):
        checkout = self.base / "Tool"
        site = checkout / "docs/site"
        site.mkdir(parents=True)
        (site / "index.html").write_text("<h1>PlainEDA</h1>", encoding="utf-8")
        self.assertEqual(manual_path(checkout), site)

    def test_concurrent_cli_initialization_creates_one_valid_workspace(self):
        barrier = threading.Barrier(2)
        local = threading.local()
        target = self.root.resolve()
        original_exists = Path.exists
        results = []
        failures = []
        result_lock = threading.Lock()

        def synchronized_exists(path, *args, **kwargs):
            result = original_exists(path, *args, **kwargs)
            if path == target and not getattr(local, "checked_target", False):
                local.checked_target = True
                barrier.wait(timeout=5)
            return result

        def initialize():
            try:
                result = main(["--workspace", str(target), "init"])
            except BaseException as exc:
                with result_lock:
                    failures.append(exc)
            else:
                with result_lock:
                    results.append(result)

        workers = [threading.Thread(target=initialize) for _ in range(2)]
        output = io.StringIO()
        error = io.StringIO()
        with (
            patch.object(Path, "exists", synchronized_exists),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(error),
        ):
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=10)

        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(failures, [])
        self.assertEqual(len(results), 2)
        self.assertIn(sorted(results), ([0, 0], [0, 1]))
        if 1 in results:
            self.assertRegex(error.getvalue(), r"(?i)(file exists|already exists)")
        self.assertNotIn("Traceback", output.getvalue() + error.getvalue())

        workspace = load_workspace(target)
        self.assertEqual(workspace.root, target)
        self.assertEqual(
            {path.name for path in target.iterdir()},
            {".gitignore", "plaineda.toml", "library", "design", "project", "analysis"},
        )
        self.assertEqual(
            (target / ".gitignore").read_text(encoding="utf-8"),
            "/native/\n/.plaineda/\n",
        )
        for relative in (
            "library/symbol",
            "library/footprint",
            "design/schematic",
            "design/board",
            "project",
            "analysis",
        ):
            self.assertTrue((target / relative).is_dir(), relative)


if __name__ == "__main__":
    unittest.main()
