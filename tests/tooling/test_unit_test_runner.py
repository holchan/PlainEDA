"""The unit runner preserves raw process output and classifies worker states."""

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from run_unit_tests import (
    ProcessResult,
    _collections_match,
    _mode_record,
    _partial_summary,
    run_process,
)
from unit_test_worker import UnitTestReportPlugin

from tests.support import temporary_directory


class UnitTestRunnerTests(unittest.TestCase):
    def test_progress_append_retries_only_transient_open_failures(self):
        for code, failures in ((5, 2), (32, 4), (33, 2), (32, 5), (87, 1), (None, 1)):
            with self.subTest(code=code, failures=failures):
                self.check_progress_open(code, failures)

    def check_progress_open(self, code, failures):
        with temporary_directory() as root:
            path = root / "partial.jsonl"
            plugin = UnitTestReportPlugin(root, partial_output=path)
            previous = path.read_bytes()
            original_open = Path.open
            attempts = []
            error = PermissionError("progress file is temporarily locked")
            error.winerror = code

            def open_progress(candidate, mode="r", *args, **kwargs):
                if candidate == path and mode == "ab":
                    attempts.append(candidate)
                    if len(attempts) <= failures:
                        raise error
                return original_open(candidate, mode, *args, **kwargs)

            succeeds = code in (5, 32, 33) and failures < 5
            with (
                patch.object(Path, "open", open_progress),
                patch("unit_test_worker.time.sleep") as sleep,
            ):
                if succeeds:
                    plugin.pytest_runtest_logstart("tests/unit/test_example.py::test_one", None)
                else:
                    with self.assertRaises(PermissionError) as caught:
                        plugin.pytest_runtest_logstart("tests/unit/test_example.py::test_one", None)
                    self.assertIs(caught.exception, error)
            self.assertEqual(len(attempts), failures + 1 if succeeds else min(failures, 5))
            self.assertEqual(sleep.call_count, min(failures, 4) if code in (5, 32, 33) else 0)
            appended = path.read_bytes()[len(previous) :]
            if succeeds:
                self.assertEqual(
                    json.loads(appended), {"started": "tests/unit/test_example.py::test_one"}
                )
            else:
                self.assertEqual(appended, b"")

    def test_atomic_publication_retries_transient_windows_errors(self):
        for code in (5, 32, 33):
            for failures in (0, 1, 4):
                with self.subTest(code=code, failures=failures):
                    self.check_atomic_publication(code, failures, succeeds=True)

    def test_atomic_publication_preserves_prior_report_on_failure(self):
        for code in (5, 32, 33):
            with self.subTest(code=code):
                self.check_atomic_publication(code, 5, succeeds=False)
        unrelated = OSError("unrelated IO")
        unrelated.winerror = 32
        for error in (PermissionError("POSIX access denied"), unrelated):
            with self.subTest(error=error):
                self.check_atomic_publication(None, 1, succeeds=False, error=error)
        self.check_atomic_publication(87, 1, succeeds=False)

    def check_atomic_publication(self, code, failures, *, succeeds, error=None):
        with temporary_directory() as root:
            path = root / "report.json"
            plugin = UnitTestReportPlugin(root, partial_output=path)
            plugin.collection_complete = True
            previous = path.read_bytes()
            expected = plugin._inventory_record()
            replacement = os.replace
            attempts = []
            if error is None:
                error = PermissionError("replacement refused")
                error.winerror = code

            def replace_staged(staged, destination):
                self.assertEqual(path.read_bytes(), previous)
                self.assertEqual(destination, path)
                self.assertEqual(json.loads(staged.read_text(encoding="utf-8")), expected)
                attempts.append(staged)
                if len(attempts) <= failures:
                    raise error
                replacement(staged, destination)

            with (
                patch("unit_test_worker.os.replace", side_effect=replace_staged),
                patch("unit_test_worker.time.sleep") as sleep,
            ):
                if succeeds:
                    plugin._write_inventory()
                else:
                    with self.assertRaises(type(error)) as caught:
                        plugin._write_inventory()
                    self.assertIs(caught.exception, error)
                self.assertEqual(len(attempts), failures + int(succeeds))
                self.assertEqual(sleep.call_count, min(failures, 4) if code in (5, 32, 33) else 0)
                for call in sleep.call_args_list:
                    self.assertEqual(call.args, (0.05,))
            self.assertEqual(len(set(attempts)), 1)
            self.assertEqual(list(root.iterdir()), [path])
            if succeeds:
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected)
            else:
                self.assertEqual(path.read_bytes(), previous)

    def test_recovery_ignores_only_an_unfinished_append_and_reads_older_snapshots(self):
        with temporary_directory() as root:
            path = root / "partial.jsonl"
            first = "tests/unit/test_example.py::test_first"
            second = "tests/unit/test_example.py::test_second"
            plugin = UnitTestReportPlugin(root, partial_output=path)
            items = [
                Mock(nodeid=node, get_closest_marker=lambda name: None) for node in (first, second)
            ]
            plugin.pytest_collection_finish(Mock(items=items))
            plugin.pytest_runtest_logstart(first, None)
            for when in ("setup", "call", "teardown"):
                plugin.pytest_runtest_logreport(
                    Mock(nodeid=first, when=when, outcome="passed", context=None)
                )
            plugin.pytest_runtest_logstart(second, None)
            complete = path.read_bytes()
            self.assertEqual(complete.count(b'"inventory_node_ids"'), 1)
            path.write_bytes(complete + b'{"item":{"node_id":"torn')

            def recovered():
                return _partial_summary(path, status="ERRORED", returncode=23, error=None)

            summary = recovered()
            self.assertEqual(summary["completed_node_ids"], [first])
            self.assertEqual(summary["interrupted_node_id"], second)
            path.write_bytes(path.read_bytes() + b"\n")
            self.assertIsNone(recovered())

            legacy = {
                **plugin._inventory_record(),
                "schema": "plaineda/unit-run-partial/1",
                "items": summary["items"],
                "last_started_node_id": second,
                "subtests": summary["subtests"],
            }
            for indent in (None, 2):
                path.write_text(json.dumps(legacy, indent=indent), encoding="utf-8")
                self.assertEqual(recovered(), summary)

    def invoke(self, root: Path, source: str, *, timeout: float = 5) -> object:
        script = root / "worker.py"
        script.write_text(source, encoding="utf-8")
        return run_process(
            [sys.executable, str(script)],
            timeout=timeout,
            stdout_path=root / "stdout.log",
            stderr_path=root / "stderr.log",
            environment=os.environ.copy(),
        )

    def test_success_retains_complete_logs_and_structured_test_counts(self):
        summary = {
            "schema": "plaineda/unit-run/1",
            "tests": 12,
            "failures": 0,
            "errors": 0,
            "skipped": 2,
            "successful": True,
        }
        source = (
            "import sys\n"
            f"print({json.dumps(summary)!r}, flush=True)\n"
            "print('complete stderr', file=sys.stderr, flush=True)\n"
        )
        with temporary_directory() as root:
            result = self.invoke(root, source)
            self.assertEqual(result.status, "PASSED")
            self.assertEqual(result.summary, summary)
            actual_stdout = result.stdout_path.read_text(encoding="utf-8").strip()
            self.assertEqual(actual_stdout, json.dumps(summary))
            actual_stderr = result.stderr_path.read_text(encoding="utf-8").strip()
            self.assertEqual(actual_stderr, "complete stderr")

    def test_test_failure_is_distinct_from_worker_crash(self):
        summary = {
            "schema": "plaineda/unit-run/1",
            "tests": 3,
            "failures": 1,
            "errors": 0,
            "skipped": 0,
            "successful": False,
        }
        source = f"print({json.dumps(summary)!r}, flush=True)\nraise SystemExit(1)\n"
        with temporary_directory() as root:
            result = self.invoke(root, source)
            self.assertEqual(result.status, "FAILED")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.summary, summary)

    def test_mode_record_aggregates_counts_and_keeps_case_ids(self):
        with temporary_directory() as root:
            stdout = root / "normal.stdout.log"
            stderr = root / "normal.stderr.log"
            stdout.write_bytes(b"raw stdout")
            stderr.write_bytes(b"raw stderr")
            summary = {
                "tests": 12,
                "failures": 1,
                "errors": 0,
                "skipped": 2,
                "failure_cases": ["suite.Test.test_failed"],
                "error_cases": [],
                "skipped_cases": ["suite.Test.test_skipped", "suite.Other.test_skip"],
            }
            result = ProcessResult("FAILED", 1, 1.25, summary, stdout, stderr)
            record = _mode_record("normal", result, root)
            self.assertEqual(
                record["counts"],
                {"tests": 12, "passed": 9, "failures": 1, "errors": 0, "skipped": 2},
            )
            self.assertEqual(record["failure_cases"], ["suite.Test.test_failed"])
            self.assertEqual(record["item_diagnostics"][0]["log"], stdout.name)

    def test_normal_and_optimized_collections_must_match(self):
        records = [
            {
                "mode": "normal",
                "collection_node_ids": ["tests/unit/test_a.py::test_a"],
                "inventory_node_ids": ["tests/unit/test_a.py::test_a"],
                "slow_node_ids": [],
                "profile": "full",
                "selection": "all",
            },
            {
                "mode": "optimized",
                "collection_node_ids": ["tests/unit/test_a.py::test_a"],
                "inventory_node_ids": ["tests/unit/test_a.py::test_a"],
                "slow_node_ids": [],
                "profile": "full",
                "selection": "all",
            },
        ]
        self.assertTrue(_collections_match(records))
        records[1]["collection_node_ids"] = ["tests/unit/test_a.py::test_b"]
        self.assertFalse(_collections_match(records))
        records[1]["collection_node_ids"] = None
        self.assertFalse(_collections_match(records))

    def test_collection_failure_is_classified_as_worker_infrastructure_error(self):
        summary = {
            "schema": "plaineda/unit-run/1",
            "tests": 0,
            "failures": 0,
            "errors": 0,
            "skipped": 0,
            "collection_complete": False,
            "infrastructure_error": True,
            "infrastructure_message": "Pytest collected no unit tests.",
            "successful": False,
        }
        source = f"print({json.dumps(summary)!r}, flush=True)\nraise SystemExit(5)\n"
        with temporary_directory() as root:
            result = self.invoke(root, source)
            self.assertEqual(result.status, "ERRORED")
            self.assertIn("collected no unit tests", result.error or "")

    def test_duplicate_node_ids_reject_collection(self):
        plugin = UnitTestReportPlugin(ROOT)
        node_id = "tests/unit/test_fixture.py::test_same"
        item = type(
            "Item", (), {"nodeid": node_id, "get_closest_marker": lambda self, name: None}
        )()
        session = type("Session", (), {"items": [item, item], "shouldfail": None})()

        plugin.pytest_collection_finish(session)
        summary = plugin.summary(2)

        self.assertEqual(summary["tests"], 1)
        self.assertTrue(summary["infrastructure_error"])
        self.assertIsNotNone(session.shouldfail)

    def test_setup_and_teardown_errors_count_once_with_error_precedence(self):
        plugin = UnitTestReportPlugin(ROOT)
        node_id = "tests/unit/test_fixture.py::test_case"
        plugin.node_ids = [node_id]
        plugin.collection_complete = True
        for phase, outcome in (("setup", "passed"), ("call", "failed"), ("teardown", "failed")):
            report = type(
                "Report",
                (),
                {"nodeid": node_id, "when": phase, "outcome": outcome},
            )()
            plugin.pytest_runtest_logreport(report)

        plugin.pytest_sessionfinish(None, 1)
        summary = plugin.summary(1)

        self.assertEqual(summary["failures"], 0)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["error_cases"], [node_id])
        self.assertFalse(summary["infrastructure_error"])

    def test_import_and_empty_collection_fail(self):
        plugin = UnitTestReportPlugin(ROOT)
        report = type(
            "CollectionReport", (), {"failed": True, "nodeid": "tests/unit/test_bad.py"}
        )()
        plugin.pytest_collectreport(report)
        session = type("Session", (), {"items": [], "shouldfail": None})()
        plugin.pytest_collection_finish(session)

        summary = plugin.summary(2)

        self.assertEqual(summary["tests"], 0)
        self.assertTrue(summary["infrastructure_error"])

    def test_worker_crash_without_summary_is_infrastructure_error(self):
        with temporary_directory() as root:
            result = self.invoke(root, "raise SystemExit(23)\n")
            self.assertEqual(result.status, "ERRORED")
            self.assertEqual(result.returncode, 23)
            self.assertIsNone(result.summary)
            self.assertIn("without a structured", result.error or "")

    def test_timeout_keeps_partial_stdout_and_stderr(self):
        for optimized in (False, True):
            for cancel in (False, True):
                with self.subTest(optimized=optimized, cancel=cancel):
                    self.check_ready_worker_termination(optimized=optimized, cancel=cancel)

    def check_ready_worker_termination(self, *, optimized, cancel):
        source = (
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "print('started', flush=True)\n"
            "print('diagnostic', file=sys.stderr, flush=True)\n"
            "Path(sys.argv[1]).write_text(str(os.getpid()) + '\\n')\n"
            "time.sleep(60)\n"
        )
        with temporary_directory() as root:
            script = root / "worker.py"
            script.write_text(source, encoding="utf-8")
            ready = root / "ready"
            cancellation = Event() if cancel else None
            popen = subprocess.Popen
            launched = []

            def launch_ready(*args, **kwargs):
                process = popen(*args, **kwargs)
                launched.append(process)
                try:
                    deadline = time.monotonic() + 30
                    while not ready.exists() or not ready.read_text().endswith("\n"):
                        self.assertIsNone(process.poll(), "worker exited before readiness")
                        if time.monotonic() >= deadline:
                            self.fail("worker did not become ready within 30 seconds")
                        time.sleep(0.01)
                    if cancellation is not None:
                        cancellation.set()
                    return process
                except BaseException:
                    process.kill()
                    process.wait(timeout=15)
                    raise

            # Keep a separate real process alive as a termination ownership control.
            # It uses the base interpreter so even the unfixed runner cannot orphan it.
            with popen(
                [
                    getattr(sys, "_base_executable", sys.executable),
                    "-c",
                    "import time; time.sleep(60)",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as unrelated:
                try:
                    # Synchronize at the launch boundary, after both streams are
                    # flushed. Startup contention cannot turn this into an empty-log
                    # test. run_process still uses its original absolute deadline.
                    with patch("run_unit_tests.subprocess.Popen", side_effect=launch_ready):
                        result = run_process(
                            [
                                sys.executable,
                                *(["-O"] if optimized else []),
                                str(script),
                                str(ready),
                            ],
                            timeout=0.2,
                            stdout_path=root / "stdout.log",
                            stderr_path=root / "stderr.log",
                            environment=os.environ.copy(),
                            cancellation=cancellation,
                        )
                    self.assertIsNone(unrelated.poll())
                finally:
                    unrelated.terminate()
                    unrelated.wait(timeout=15)

            self.assertEqual(result.status, "CANCELLED" if cancel else "TIMED_OUT")
            self.assertEqual(int(ready.read_text()), launched[0].pid)
            self.assertIsNotNone(launched[0].poll())
            self.assertIn("started", result.stdout_path.read_text(encoding="utf-8"))
            self.assertIn("diagnostic", result.stderr_path.read_text(encoding="utf-8"))
            self.assertIn("cancelled" if cancel else "deadline", result.error or "")
            # Immediate removal proves the real child released both inherited handles.
            result.stdout_path.unlink()
            result.stderr_path.unlink()

    def test_python_worker_preserves_interpreter_identity_and_mode(self):
        for optimized in (False, True):
            with self.subTest(optimized=optimized), temporary_directory() as root:
                source = (
                    "import json, sys, pytest\n"
                    "print(json.dumps({'schema': 'plaineda/unit-run/1', 'successful': True,\n"
                    "'executable': sys.executable, 'prefix': sys.prefix,\n"
                    "'optimized': sys.flags.optimize, 'pytest': pytest.__file__}))\n"
                )
                script = root / "worker.py"
                script.write_text(source, encoding="utf-8")
                environment = os.environ.copy()
                result = run_process(
                    [sys.executable, *(["-O"] if optimized else []), str(script)],
                    timeout=30,
                    stdout_path=root / "stdout.log",
                    stderr_path=root / "stderr.log",
                    environment=environment,
                )
                self.assertEqual(result.status, "PASSED")
                self.assertEqual(result.summary["executable"], sys.executable)
                self.assertEqual(result.summary["prefix"], sys.prefix)
                self.assertEqual(result.summary["optimized"], int(optimized))
                self.assertNotIn("__PYVENV_LAUNCHER__", environment)

    def test_launch_time_is_included_in_process_exit_deadline(self):
        process = Mock()
        process.wait.side_effect = [subprocess.TimeoutExpired("worker", 0), 1]
        with temporary_directory() as root:
            with (
                patch("run_unit_tests.subprocess.Popen", return_value=process),
                patch("run_unit_tests.time.monotonic", side_effect=[10, 12, 12]),
            ):
                result = self.invoke(root, "pass\n", timeout=0.2)
            self.assertEqual(result.status, "TIMED_OUT")
            self.assertEqual(process.wait.call_args_list[0].kwargs, {"timeout": 0.0})
            process.kill.assert_called_once_with()

    def test_cancellation_terminates_only_the_owned_worker_and_retains_logs(self):
        process = Mock()
        process.wait.side_effect = [KeyboardInterrupt(), 0]
        with temporary_directory() as root:
            with patch("run_unit_tests.subprocess.Popen", return_value=process):
                result = self.invoke(root, "pass\n")
            self.assertEqual(result.status, "CANCELLED")
            process.terminate.assert_called_once_with()
            process.kill.assert_not_called()
            self.assertTrue(result.stdout_path.is_file())
            self.assertTrue(result.stderr_path.is_file())


class UnitTestReportCompletenessTests(unittest.TestCase):
    def summary(self, phases, exit_code=0):
        plugin = UnitTestReportPlugin(ROOT)
        node_id = "tests/unit/test_fixture.py::test_case"
        plugin.node_ids = [node_id]
        plugin.collection_complete = True
        for phase, outcome, subtest in phases:
            values = {"nodeid": node_id, "when": phase, "outcome": outcome}
            if subtest:
                values["context"] = object()
            plugin.pytest_runtest_logreport(type("Report", (), values)())
        plugin.pytest_sessionfinish(None, exit_code)
        return plugin.summary(exit_code)

    def test_subtest_skip_keeps_parent_pass_but_subtest_failure_fails_parent(self):
        for outcome, exit_code, failures in (("skipped", 0, 0), ("failed", 1, 1)):
            with self.subTest(outcome=outcome):
                summary = self.summary(
                    (
                        ("setup", "passed", False),
                        ("call", outcome, True),
                        ("call", "passed", False),
                        ("teardown", "passed", False),
                    ),
                    exit_code,
                )
                self.assertEqual(summary["tests"], 1)
                self.assertEqual(summary["failures"], failures)
                self.assertEqual(summary["errors"], 0)
                self.assertEqual(summary["skipped"], 0)
                self.assertEqual(summary["successful"], outcome == "skipped")
                self.assertFalse(summary["infrastructure_error"])

    def test_incomplete_main_reports_never_pass(self):
        for phases in (
            (("setup", "passed", False),),
            (("setup", "passed", False), ("call", "passed", False)),
            (("call", "passed", False), ("teardown", "passed", False)),
            (("setup", "passed", False), ("teardown", "passed", False)),
            (("setup", "passed", False), ("call", "passed", True), ("teardown", "passed", False)),
        ):
            with self.subTest(phases=phases):
                summary = self.summary(phases)
                self.assertFalse(summary["successful"])
                self.assertTrue(summary["infrastructure_error"])
                self.assertEqual(summary["errors"], 1)
                self.assertIn("Incomplete pytest item reports", summary["infrastructure_message"])

    def test_setup_skip_and_complete_call_keep_terminal_outcomes(self):
        for phases, skipped in (
            ((("setup", "skipped", False), ("teardown", "passed", False)), 1),
            (
                (
                    ("setup", "passed", False),
                    ("call", "passed", False),
                    ("teardown", "passed", False),
                ),
                0,
            ),
        ):
            with self.subTest(phases=phases):
                summary = self.summary(phases)
                self.assertTrue(summary["successful"])
                self.assertFalse(summary["infrastructure_error"])
                self.assertEqual(summary["skipped"], skipped)


if __name__ == "__main__":
    unittest.main()
