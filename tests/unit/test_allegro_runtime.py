"""Native batch jobs isolate IPC as well as files, and never ignore native errors."""

import json
import sys
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import Context
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.resolution import Resolver
from plaineda.core.transactions import content_digest
from plaineda.core.workspace import Workspace, WorkspacePaths
from plaineda.native.allegro import runtime
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.profile import BASE_FUNCTIONS, release
from plaineda.native.allegro.skill import literal
from tests.support import temporary_directory


class CompletedProcess:
    def wait(self, timeout):
        return 0


class RuntimeIsolationTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.launches = []

    def launcher(
        self,
        error="",
        *,
        required: tuple[str, ...] = BASE_FUNCTIONS,
        unavailable: tuple[str, ...] = (),
    ):
        def launch(command, **options):
            self.launches.append((command, options["env"]))
            directory = options["cwd"]
            attestation = literal(
                (
                    "plaineda/allegro-runtime/1",
                    release(),
                    tuple((name, name not in unavailable) for name in required),
                )
            ).replace("(list ", "(")
            (directory / "runtime.sexp").write_text(attestation, encoding="utf-8")
            if not unavailable:
                (directory / "operation.complete").write_text(
                    "plaineda/operation-complete/1\n", encoding="utf-8"
                )
            options["stdout"].write(error.encode("utf-8"))
            return CompletedProcess()

        return launch

    def test_missing_cset_function_fails_capability_gate_before_payload(self):
        cset_function = "axlCNSEcsetCreate"
        required = (*BASE_FUNCTIONS, cset_function)
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        evidence = self.root / "cset-capability-failure"

        with (
            patch.object(
                runtime.subprocess,
                "Popen",
                side_effect=self.launcher(required=required, unavailable=(cset_function,)),
            ),
            self.assertRaises(PlainEDAError) as caught,
        ):
            native._run(  # pyright: ignore[reportPrivateUsage]
                evidence,
                "(setq pedaCsetFallbackReached t)",
                required=required,
            )

        self.assertEqual(caught.exception.diagnostic.code, "CAPABILITY_PROFILE_MISMATCH")
        wrapper = (evidence / "operation.il").read_text(encoding="utf-8")
        missing_check = wrapper.index("CAPABILITY_PROFILE_MISMATCH: missing function")
        payload_load = wrapper.index('(unless (load "payload.il")')
        self.assertIn(cset_function, wrapper)
        self.assertLess(missing_check, payload_load)
        self.assertFalse((evidence / "operation.complete").exists())

    def test_batch_jobs_have_separate_ipc_and_filesystem_namespaces(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        with patch.object(runtime.subprocess, "Popen", side_effect=self.launcher()):
            for index in range(2):
                result = native._run(self.root / f"case-{index}", "t")
                self.assertFalse(result.errors)
                record = json.loads((result.directory / "execution.json").read_text())
                command, environment = self.launches[index]
                self.assertEqual(record["mps_session"], command[command.index("-mpssession") + 1])
                self.assertEqual(environment["TEMP"], environment["TMP"])
        commands, environments = zip(*self.launches, strict=True)
        sessions = [command[command.index("-mpssession") + 1] for command in commands]
        self.assertEqual(len(set(sessions)), 2)
        for name in ("HOME", "ALLEGRO_PCBENV", "TEMP", "PADPATH", "PSMPATH", "STEPPATH"):
            self.assertNotEqual(environments[0][name], environments[1][name], name)

    def test_run_scratch_inherits_temp_permissions_and_retains_evidence(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        destination = self.root / "retained"
        observed = {}

        def run_once(_native, directory, *_args, **_kwargs):
            observed["scratch"] = directory.parent
            directory.mkdir()
            (directory / "result.log").write_text("complete", encoding="utf-8")
            return runtime.RunResult(0, 0.0, (), directory)

        with (
            patch.object(runtime.tempfile, "gettempdir", return_value=str(self.root)),
            patch.object(
                runtime.tempfile,
                "TemporaryDirectory",
                side_effect=AssertionError("restricted scratch ACL"),
            ),
            patch.object(runtime.Runtime, "_run", autospec=True, side_effect=run_once),
        ):
            result = native.run(destination, "program")

        self.assertEqual(result.directory, destination)
        self.assertEqual((destination / "result.log").read_text(encoding="utf-8"), "complete")
        self.assertFalse(observed["scratch"].exists())

    def test_state_roots_and_caller_temp_directories_survive_runtime_run(self):
        workspace_root = self.root / "workspace"
        workspace_root.mkdir()
        workspace = Workspace(
            workspace_root,
            None,
            "Path regression",
            WorkspacePaths(),
            (),
        )
        workspace_context = Context(Resolver.workspace(workspace), workspace)
        workspace_destination = workspace_root / "design" / "compiled.dra"
        workspace_state = workspace_context.state(workspace_destination)

        standalone_root = self.root / "standalone-output"
        standalone_destination = standalone_root / "native-run"
        standalone_context = Context(Resolver.workspace(None))
        standalone_state = standalone_context.state(standalone_destination)
        self.assertEqual(workspace_state, workspace_root / ".plaineda")
        self.assertEqual(standalone_state, standalone_root / ".plaineda")
        self.assertNotEqual(workspace_state, standalone_state)

        workspace_state.mkdir(parents=True)
        standalone_state.mkdir(parents=True)
        workspace_marker = workspace_state / "workspace-state.bin"
        standalone_marker = standalone_state / "standalone-state.bin"
        workspace_marker.write_bytes(b"workspace state stays")
        standalone_marker.write_bytes(b"standalone state stays")
        state_before = (workspace_marker.read_bytes(), standalone_marker.read_bytes())

        original_temp = self.root / "caller-temp"
        original_tmp = self.root / "caller-tmp"
        original_temp.mkdir()
        original_tmp.mkdir()
        temp_marker = original_temp / "caller-temp.bin"
        tmp_marker = original_tmp / "caller-tmp.bin"
        temp_marker.write_bytes(b"caller TEMP stays")
        tmp_marker.write_bytes(b"caller TMP stays")
        temp_before = (temp_marker.read_bytes(), tmp_marker.read_bytes())

        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        with (
            patch.dict(
                runtime.os.environ,
                {"TEMP": str(original_temp), "TMP": str(original_tmp)},
            ),
            patch.object(runtime.tempfile, "gettempdir", return_value=str(original_tmp)),
            patch.object(runtime.subprocess, "Popen", side_effect=self.launcher()),
        ):
            result = native.run(standalone_destination, "program")
            self.assertEqual(runtime.os.environ["TEMP"], str(original_temp))
            self.assertEqual(runtime.os.environ["TMP"], str(original_tmp))

        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.errors)
        self.assertEqual(
            (workspace_marker.read_bytes(), standalone_marker.read_bytes()), state_before
        )
        self.assertEqual((temp_marker.read_bytes(), tmp_marker.read_bytes()), temp_before)
        self.assertEqual({path.name for path in original_tmp.iterdir()}, {tmp_marker.name})
        self.assertEqual(len(self.launches), 1)
        _, child_environment = self.launches[0]
        self.assertEqual(child_environment["TEMP"], child_environment["TMP"])
        self.assertNotEqual(child_environment["TEMP"], str(original_temp))
        self.assertNotEqual(child_environment["TMP"], str(original_tmp))

    def test_lean_runtime_copy_omits_native_inputs_but_hands_off_only_the_build_output(self):
        source = self.root / "input.dra"
        source.write_bytes(b"native input")

        def run_once(_native, directory, *_args, **_kwargs):
            directory.mkdir()
            for name in (
                "input.dra",
                "result.dra",
                "other.brd",
                "other.mcm",
                "other.sip",
                "compiled.psm",
                "compiled.pad",
                "compiled.ssm",
                "compiled.fsm",
                "observation.sexp",
                "payload.il",
                "stdout.log",
            ):
                (directory / name).write_bytes(name.encode("ascii"))
            return runtime.RunResult(0, 0.0, (), directory)

        for tier in ("minimal", "diagnostics"):
            with self.subTest(tier=tier):
                native = runtime.Runtime(self.root / "cadence", "Allegro_Test", artifact_tier=tier)
                destination = self.root / f"{tier}-run"
                with (
                    patch.object(runtime.tempfile, "gettempdir", return_value=str(self.root)),
                    patch.object(runtime.Runtime, "_run", autospec=True, side_effect=run_once),
                ):
                    native.run(destination, "program", source=source, new_name="fixture")
                self.assertEqual(
                    {path.name for path in destination.iterdir()},
                    {"result.dra", "observation.sexp", "payload.il", "stdout.log"},
                )

    def test_full_runtime_copy_keeps_every_generated_and_input_artifact(self):
        source = self.root / "input.brd"
        source.write_bytes(b"native input")

        def run_once(_native, directory, *_args, **_kwargs):
            directory.mkdir()
            for name in ("input.brd", "result.dra", "compiled.psm", "observation.sexp"):
                (directory / name).write_bytes(name.encode("ascii"))
            return runtime.RunResult(0, 0.0, (), directory)

        native = runtime.Runtime(self.root / "cadence", "Allegro_Test", artifact_tier="full")
        destination = self.root / "full-run"
        with (
            patch.object(runtime.tempfile, "gettempdir", return_value=str(self.root)),
            patch.object(runtime.Runtime, "_run", autospec=True, side_effect=run_once),
        ):
            native.run(destination, "program", source=source, new_name="fixture")
        self.assertEqual(
            {path.name for path in destination.iterdir()},
            {"input.brd", "result.dra", "compiled.psm", "observation.sexp"},
        )

    def test_lean_runtime_observation_does_not_retain_native_databases(self):
        def run_once(_native, directory, *_args, **_kwargs):
            directory.mkdir()
            for name in (
                "input.dra",
                "result.dra",
                "result.psm",
                "result.pad",
                "result.ssm",
                "result.fsm",
                "observation.sexp",
                "stdout.log",
            ):
                (directory / name).write_bytes(name.encode("ascii"))
            return runtime.RunResult(0, 0.0, (), directory)

        native = runtime.Runtime(self.root / "cadence", "Allegro_Test", artifact_tier="minimal")
        destination = self.root / "observation-run"
        with (
            patch.object(runtime.tempfile, "gettempdir", return_value=str(self.root)),
            patch.object(runtime.Runtime, "_run", autospec=True, side_effect=run_once),
        ):
            native.run(destination, "program")
        self.assertEqual(
            {path.name for path in destination.iterdir()},
            {"observation.sexp", "stdout.log"},
        )

    def test_lean_runtime_hands_named_master_outputs_to_the_compiler(self):
        def run_once(_native, directory, *_args, **_kwargs):
            directory.mkdir()
            for name in (
                "0R-S22X29-D1_SHP.ssm",
                "0R-S22X29-D1_FLH.fsm",
                "compiled.psm",
                "compiled.pad",
                "input.ssm",
                "plain-output.txt",
            ):
                (directory / name).write_bytes(name.encode("ascii"))
            return runtime.RunResult(0, 0.0, (), directory)

        for tier in ("minimal", "diagnostics"):
            with self.subTest(tier=tier):
                native = runtime.Runtime(self.root / "cadence", "Allegro_Test", artifact_tier=tier)
                destination = self.root / f"{tier}-master"
                with (
                    patch.object(runtime.tempfile, "gettempdir", return_value=str(self.root)),
                    patch.object(runtime.Runtime, "_run", autospec=True, side_effect=run_once),
                ):
                    native.run(
                        destination,
                        "program",
                        outputs=(
                            "0R-S22X29-D1_SHP.ssm",
                            "0R-S22X29-D1_FLH.fsm",
                            "compiled.psm",
                            "compiled.pad",
                        ),
                    )
                self.assertEqual(
                    Resource.read(destination / "0R-S22X29-D1_SHP.ssm").name.value,
                    "0R-S22X29-D1_SHP.ssm",
                )
                self.assertEqual(
                    Resource.read(destination / "0R-S22X29-D1_FLH.fsm").name.value,
                    "0R-S22X29-D1_FLH.fsm",
                )
                self.assertTrue((destination / "compiled.psm").is_file())
                self.assertTrue((destination / "compiled.pad").is_file())
                self.assertEqual(
                    (destination / "plain-output.txt").read_bytes(),
                    b"plain-output.txt",
                )
                self.assertFalse((destination / "input.ssm").exists())

    def test_runtime_output_contract_accepts_only_unique_native_leaf_names(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        for outputs in (
            ("folder/master.ssm",),
            ("./master.ssm",),
            ("folder\\master.ssm",),
            ("diagnostic.txt",),
            ("Master.ssm", "master.SSM"),
        ):
            with self.subTest(outputs=outputs), self.assertRaises(PlainEDAError) as caught:
                native.run(self.root / "invalid-output", "program", outputs=outputs)
            self.assertIn(
                caught.exception.diagnostic.code,
                {"INVALID_NATIVE_OUTPUT", "NATIVE_OUTPUT_COLLISION"},
            )
        self.assertFalse((self.root / "invalid-output").exists())

    def test_output_names_reject_windows_drive_and_stream_names_on_posix(self):
        for output in ("C:master.ssm", "C:/master.ssm", "master:stream.ssm"):
            with (
                self.subTest(output=output),
                patch.object(runtime, "Path", PurePosixPath),
                self.assertRaises(PlainEDAError) as caught,
            ):
                runtime._output_names((output,))
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_NATIVE_OUTPUT")

    def test_mps_error_fails_even_with_zero_exit_attestation_and_completion(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        message = "MPS ERROR: MPSC mpsCall: failed to initiate remote function call (psGetProducts)"
        evidence = self.root / "failed"
        with (
            patch.object(runtime.subprocess, "Popen", side_effect=self.launcher(message)),
            self.assertRaises(PlainEDAError) as caught,
        ):
            native._run(evidence, "t")
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_EXECUTION_FAILED")
        self.assertTrue((evidence / "operation.complete").is_file())
        record = json.loads((evidence / "execution.json").read_text())
        self.assertEqual(record["returncode"], 0)
        self.assertEqual(record["errors"], [message])
        self.assertIn(str(evidence), caught.exception.diagnostic.location)

    def test_large_generated_program_is_loaded_as_guarded_top_level_forms(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        code = "(setq generated 1)\n" * 70_000
        with patch.object(runtime.subprocess, "Popen", side_effect=self.launcher()):
            result = native._run(self.root / "large", code)
        self.assertEqual((result.directory / "payload.il").read_text(), code + "\n")
        wrapper = (result.directory / "operation.il").read_text()
        self.assertNotIn("(setq generated", wrapper)
        self.assertIn('(unless (load "payload.il") (error "OPERATION_LOAD_FAILED"))', wrapper)
        self.assertLess(wrapper.index("pedaRuntimeVersion"), wrapper.index('load "payload.il"'))

    def test_board_and_symbol_sources_keep_their_native_type_in_isolated_copies(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        for suffix in (".dra", ".BRD"):
            with self.subTest(suffix=suffix):
                source = self.root / ("authored" + suffix)
                source.write_bytes(b"native authored bytes")
                guard = content_digest(source)
                with patch.object(runtime.subprocess, "Popen", side_effect=self.launcher()):
                    result = native._run(self.root / suffix[1:], "t", source=source)
                isolated = "input" + suffix.lower()
                self.assertIn(isolated, self.launches[-1][0])
                self.assertEqual((result.directory / isolated).read_bytes(), source.read_bytes())
                self.assertEqual(content_digest(source), guard)
                record = json.loads((result.directory / "execution.json").read_text())
                self.assertEqual(record["source_digest"], guard)

    def test_board_source_mutation_still_fails_the_post_execution_hash_guard(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        source = self.root / "authored.brd"
        source.write_bytes(b"before")
        launcher = self.launcher()

        def mutate(command, **options):
            source.write_bytes(b"changed during execution")
            return launcher(command, **options)

        with (
            patch.object(runtime.subprocess, "Popen", side_effect=mutate),
            self.assertRaises(PlainEDAError) as caught,
        ):
            native._run(self.root / "changed", "t", source=source)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_unrecognized_native_suffix_is_refused_without_launching(self):
        native = runtime.Runtime(self.root / "cadence", "Allegro_Test")
        source = self.root / "authored.xml"
        source.write_bytes(b"not an Allegro design")
        with (
            patch.object(runtime.subprocess, "Popen") as launch,
            self.assertRaises(PlainEDAError) as caught,
        ):
            native._run(self.root / "unsupported", "t", source=source)
        launch.assert_not_called()
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SOURCE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
