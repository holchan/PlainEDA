"""Public-CLI proof that a supported Board source package relocates by itself."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import source as board_source
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board_regions import _region_board

CLI_TIMEOUT = 180


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _file_hashes(root: Path) -> dict[str, str]:
    """Hash an ordinary source package and refuse links from the fixture."""
    hashes: dict[str, str] = {}
    for directory, names, files in os.walk(root, followlinks=False):
        parent = Path(directory)
        for name in tuple(names):
            candidate = parent / name
            if candidate.is_symlink() or candidate.is_junction():
                raise AssertionError(f"Source package contains a link: {candidate}")
        for name in files:
            candidate = parent / name
            if candidate.is_symlink() or candidate.is_junction():
                raise AssertionError(f"Source package contains a link: {candidate}")
            hashes[candidate.relative_to(root).as_posix()] = _sha256(candidate)
    return hashes


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardRelocationTests(unittest.TestCase):
    def setUp(self) -> None:
        configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        base = (
            Path(configured) if configured else Path(os.environ["TEMP"]) / "plaineda-native-tests"
        )
        base.mkdir(parents=True, exist_ok=True)
        self.root = base / f"task138-board-relocation-{uuid4()}"
        self.root.mkdir()
        self.logs = self.root / "cli-logs"
        self.logs.mkdir()
        self.commands: list[dict[str, object]] = []

    def _run_cli(self, name: str, arguments: list[str]) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, "-m", "plaineda", *arguments]
        environment = os.environ.copy()
        source_paths = [str(ROOT / "src"), str(ROOT)]
        current_pythonpath = environment.get("PYTHONPATH")
        if current_pythonpath:
            source_paths.append(current_pythonpath)
        environment["PYTHONPATH"] = os.pathsep.join(source_paths)
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CLI_TIMEOUT * 2,
            check=False,
        )
        stdout = result.stdout.encode("utf-8")
        stderr = result.stderr.encode("utf-8")
        stdout_path = self.logs / f"{name}.stdout.txt"
        stderr_path = self.logs / f"{name}.stderr.txt"
        stdout_path.write_bytes(stdout)
        stderr_path.write_bytes(stderr)
        record = {
            "name": name,
            "argv": command,
            "cwd": str(ROOT),
            "returncode": result.returncode,
            "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
            "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
            "stdout_path": stdout_path.relative_to(self.root).as_posix(),
            "stderr_path": stderr_path.relative_to(self.root).as_posix(),
        }
        self.commands.append(record)
        return result

    def _assert_cli_ok(self, name: str, arguments: list[str]) -> str:
        result = self._run_cli(name, arguments)
        self.assertEqual(
            result.returncode,
            0,
            f"CLI command failed: {arguments}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        return result.stdout

    def _init_workspace(self, name: str, path: Path) -> None:
        self._assert_cli_ok(f"{name}-workspace-init", ["init", str(path), "--json"])
        self.assertTrue((path / "plaineda.toml").is_file())

    def _assert_source_commands(self, prefix: str, manifest: Path, workspace: Path) -> None:
        validate = self._assert_cli_ok(
            f"{prefix}-validate-portable",
            ["validate", str(manifest), "--portable", "--json", "--workspace", str(workspace)],
        )
        validation = json.loads(validate)
        self.assertTrue(validation.get("valid"))
        graph = self._assert_cli_ok(
            f"{prefix}-graph",
            ["graph", str(manifest), "--json", "--workspace", str(workspace)],
        )
        refs = self._assert_cli_ok(
            f"{prefix}-refs",
            ["refs", str(manifest), "--json", "--workspace", str(workspace)],
        )
        forbidden = str(self.root / "phase-one-origin").casefold()
        self.assertNotIn(forbidden, graph.casefold())
        self.assertNotIn(forbidden, refs.casefold())

    def _save_evidence(self, payload: dict[str, object]) -> None:
        evidence = {
            "schema": "plaineda/task138-board-relocation-evidence/1",
            "product_head": subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            ).stdout.strip(),
            "root": str(self.root),
            "commands": self.commands,
            **payload,
        }
        path = self.root / "task138-evidence.json"
        path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def test_public_cli_board_source_relocates_without_generation_one_files(self) -> None:
        origin = self.root / "phase-one-origin"
        authored_root = origin / "authored-source"
        authored_root.mkdir(parents=True)
        authored_manifest = board_source.write_source(_region_board(), authored_root / "board.toml")
        authored_hashes = _file_hashes(authored_root)

        first_workspace = origin / "workspace-build-first"
        first_native = origin / "native-generation-one" / "xeon-minimal.brd"
        first_native.parent.mkdir(parents=True)
        self._init_workspace("first-build", first_workspace)
        self._assert_cli_ok(
            "first-build",
            [
                "build",
                str(authored_manifest),
                "--output",
                str(first_native),
                "--workspace",
                str(first_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        self.assertTrue(first_native.is_file())
        first_native_hash = _sha256(first_native)
        self.assertEqual(_file_hashes(authored_root), authored_hashes)

        first_extract_workspace = origin / "workspace-extract-first"
        first_extraction = origin / "extracted-generation-one"
        self._init_workspace("first-extract", first_extract_workspace)
        self._assert_cli_ok(
            "first-extract",
            [
                "extract",
                str(first_native),
                "--output",
                str(first_extraction),
                "--workspace",
                str(first_extract_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        extracted_manifest = first_extraction / "board.toml"
        self.assertTrue(extracted_manifest.is_file())
        extracted_hashes = _file_hashes(first_extraction)
        self.assertTrue(extracted_hashes)
        self.assertTrue(all(Path(name).suffix.lower() == ".toml" for name in extracted_hashes))
        self.assertEqual(_sha256(first_native), first_native_hash)
        for name in extracted_hashes:
            text = (first_extraction / name).read_text(encoding="utf-8")
            self.assertNotIn("DBID", text.upper())
            self.assertNotIn(str(origin).casefold(), text.casefold())

        self._assert_source_commands("generation-one", extracted_manifest, first_extract_workspace)
        first_diff = json.loads(
            self._assert_cli_ok(
                "authored-vs-extracted-diff",
                [
                    "diff",
                    str(authored_manifest),
                    str(extracted_manifest),
                    "--json",
                    "--workspace",
                    str(first_extract_workspace),
                ],
            )
        )
        self.assertTrue(first_diff.get("equivalent"), first_diff)

        relocated_root = self.root / "phase-two-relocated"
        relocated_source = relocated_root / "source-package"
        shutil.copytree(first_extraction, relocated_source)
        relocated_manifest = relocated_source / "board.toml"
        self.assertEqual(_file_hashes(relocated_source), extracted_hashes)
        self.assertNotEqual(relocated_source.resolve(), first_extraction.resolve())

        # The first native, authored source, extracted package, and their Workspace
        # state are task-owned scratch. Removing this entire root makes accidental
        # generation-one reads impossible before the second CLI build starts.
        self.assertTrue(origin.resolve().is_relative_to(self.root.resolve()))
        shutil.rmtree(origin)
        self.assertFalse(origin.exists())
        self.assertFalse(first_native.exists())
        self.assertFalse(authored_manifest.exists())
        self.assertFalse(extracted_manifest.exists())

        second_build_workspace = relocated_root / "workspace-build-second"
        second_native = relocated_root / "native-generation-two" / "xeon-relocated.brd"
        second_native.parent.mkdir(parents=True)
        self._init_workspace("second-build", second_build_workspace)
        self._assert_source_commands("relocated-source", relocated_manifest, second_build_workspace)
        before_second_build = _file_hashes(relocated_source)
        self._assert_cli_ok(
            "second-build-from-relocated-source",
            [
                "build",
                str(relocated_manifest),
                "--output",
                str(second_native),
                "--workspace",
                str(second_build_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        self.assertTrue(second_native.is_file())
        second_native_hash = _sha256(second_native)
        self.assertEqual(_file_hashes(relocated_source), before_second_build)
        self.assertFalse(origin.exists())

        reopen_workspace = relocated_root / "workspace-independent-reopen"
        reopened_extraction = relocated_root / "reopened-generation-two"
        self._init_workspace("independent-reopen", reopen_workspace)
        self._assert_cli_ok(
            "independent-reopen-extract",
            [
                "extract",
                str(second_native),
                "--output",
                str(reopened_extraction),
                "--workspace",
                str(reopen_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        reopened_manifest = reopened_extraction / "board.toml"
        self.assertTrue(reopened_manifest.is_file())
        self._assert_source_commands("generation-two-reopen", reopened_manifest, reopen_workspace)
        second_diff = json.loads(
            self._assert_cli_ok(
                "relocated-vs-reopened-diff",
                [
                    "diff",
                    str(relocated_manifest),
                    str(reopened_manifest),
                    "--json",
                    "--workspace",
                    str(reopen_workspace),
                ],
            )
        )
        self.assertTrue(second_diff.get("equivalent"), second_diff)
        self.assertEqual(_file_hashes(relocated_source), before_second_build)
        self.assertNotEqual(first_native_hash, "")
        self.assertNotEqual(second_native_hash, "")
        self.assertFalse(origin.exists())

        self._save_evidence(
            {
                "profile": (
                    "single rectangular Region / Region-Class Physical rule / Allegro 25.1 S010"
                ),
                "source_only_relocation": True,
                "phase_one_root_absent_before_generation_two": True,
                "workspaces": [
                    str(first_workspace),
                    str(first_extract_workspace),
                    str(second_build_workspace),
                    str(reopen_workspace),
                ],
                "phase_one_authored_source_hashes": authored_hashes,
                "phase_one_extracted_source_hashes": extracted_hashes,
                "relocated_source_hashes_unchanged": before_second_build,
                "generation_one_native_sha256": first_native_hash,
                "generation_two_native_sha256": second_native_hash,
                "authored_vs_generation_one_extract": first_diff,
                "relocated_source_vs_generation_two_reopen": second_diff,
                "region_owners_and_references": (
                    "Validated by public CLI portable validation, graph, refs and semantic diff; "
                    "scope is the existing Task136 fixture."
                ),
            }
        )

    def test_public_cli_rejects_characterized_unknown_persistent_property_without_publication(
        self,
    ) -> None:
        root = self.root / "unknown-property"
        source_root = root / "source"
        source_root.mkdir(parents=True)
        manifest = board_source.write_source(
            board_source.from_data(board_source.blank()), source_root / "board.toml"
        )
        workspace = root / "workspace-build"
        self._init_workspace("negative-build", workspace)
        native = root / "native" / "base.brd"
        native.parent.mkdir()
        self._assert_cli_ok(
            "negative-base-build",
            [
                "build",
                str(manifest),
                "--output",
                str(native),
                "--workspace",
                str(workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )

        runtime = Runtime.discover(timeout=CLI_TIMEOUT)
        injection = runtime.run(
            root / "native-property-injection",
            '(unless (axlDBCreatePropDictEntry "BOARD_AUTHOR_TAG" "STRING" '
            '(list "designs" "layouts") nil "" nil) (error "PROPERTY_DEFINITION_FAILED"))\n'
            '(axlDBAddProp (list nil) (list (list "BOARD_AUTHOR_TAG" "must preserve")))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
            source=native,
            required=(*BASE_FUNCTIONS, "axlDBCreatePropDictEntry", "axlDBAddProp"),
        )
        self.assertEqual(injection.errors, ())
        unsupported_native = injection.directory / "result.brd"
        self.assertTrue(unsupported_native.is_file())
        native_hash = _sha256(unsupported_native)
        existing_destination = root / "must-not-publish"
        result = self._run_cli(
            "unknown-property-extraction-refusal",
            [
                "extract",
                str(unsupported_native),
                "--output",
                str(existing_destination),
                "--workspace",
                str(workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        self.assertNotEqual(result.returncode, 0)
        diagnostic = result.stdout + result.stderr
        self.assertIn("BOARD_UNKNOWN_PERSISTENT_PROPERTY", diagnostic)
        self.assertIn("BOARD_AUTHOR_TAG", diagnostic)
        self.assertFalse(existing_destination.exists())
        self.assertEqual(_sha256(unsupported_native), native_hash)

        self._save_evidence(
            {
                "negative_case": (
                    "Task21 characterized BOARD_AUTHOR_TAG unknown persistent Board property"
                ),
                "native_property_injection_errors": list(injection.errors),
                "native_input_sha256_before_after": [native_hash, _sha256(unsupported_native)],
                "public_cli_returncode": result.returncode,
                "diagnostic": diagnostic,
                "destination_published": existing_destination.exists(),
                "negative_case_scope": (
                    "Supplemental fail-closed behavior only; not an added INT1-002 acceptance "
                    "requirement and not the blocked Task91 fixture."
                ),
            }
        )
