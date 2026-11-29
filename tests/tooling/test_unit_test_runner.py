"""The unit runner preserves raw process output and classifies worker states."""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from run_unit_tests import (
    ProcessResult,
    _collections_match,
    _mode_record,
    revision_fingerprints,
    run_process,
)
from unit_test_worker import UnitTestReportPlugin

from tests.support import temporary_directory


class UnitTestRunnerTests(unittest.TestCase):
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
            self.assertEqual(len(result.stdout_sha256), 64)
            self.assertEqual(len(result.stderr_sha256), 64)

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
                "collection_sha256": "c" * 64,
            }
            result = ProcessResult("FAILED", 1, 1.25, summary, stdout, stderr, "a" * 64, "b" * 64)
            record = _mode_record("normal", result, root)
            self.assertEqual(
                record["counts"],
                {"tests": 12, "passed": 9, "failures": 1, "errors": 0, "skipped": 2},
            )
            self.assertEqual(record["failure_cases"], ["suite.Test.test_failed"])
            self.assertEqual(record["logs"]["stdout"]["sha256"], "a" * 64)
            self.assertEqual(record["collection_sha256"], "c" * 64)

    def test_normal_and_optimized_collections_must_match(self):
        records = [
            {
                "mode": "normal",
                "collection_sha256": "a" * 64,
                "inventory_sha256": "b" * 64,
                "slow_sha256": "c" * 64,
                "profile": "full",
                "selection": "all",
            },
            {
                "mode": "optimized",
                "collection_sha256": "a" * 64,
                "inventory_sha256": "b" * 64,
                "slow_sha256": "c" * 64,
                "profile": "full",
                "selection": "all",
            },
        ]
        self.assertTrue(_collections_match(records))
        records[1]["collection_sha256"] = "b" * 64
        self.assertFalse(_collections_match(records))
        records[1]["collection_sha256"] = None
        self.assertFalse(_collections_match(records))

    def test_harness_fingerprint_includes_pytest_worker_config_and_dev_lock(self):
        with temporary_directory() as root:
            for directory in ("src", "tests/unit", "tests/fixtures", "tools"):
                (root / directory).mkdir(parents=True, exist_ok=True)
            fixed_files = (
                "tools/run_unit_tests.py",
                "tools/unit_test_worker.py",
                "tools/requirement_witnesses.py",
                "conftest.py",
                "pyproject.toml",
                "tools/requirements-dev.txt",
                "tests/conftest.py",
            )
            for relative in fixed_files:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("initial", encoding="utf-8")

            with patch("run_unit_tests.ROOT", root):
                previous = revision_fingerprints(None)["harness"]
                for relative in fixed_files:
                    path = root / relative
                    path.write_text("changed", encoding="utf-8")
                    current = revision_fingerprints(None)["harness"]
                    self.assertNotEqual(current, previous, relative)
                    previous = current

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
        self.assertNotIn("collection_sha256", summary)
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

    def test_import_and_empty_collection_fail_without_a_digest(self):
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
        self.assertNotIn("collection_sha256", summary)

    def test_worker_crash_without_summary_is_infrastructure_error(self):
        with temporary_directory() as root:
            result = self.invoke(root, "raise SystemExit(23)\n")
            self.assertEqual(result.status, "ERRORED")
            self.assertEqual(result.returncode, 23)
            self.assertIsNone(result.summary)
            self.assertIn("without a structured", result.error or "")

    def test_timeout_keeps_partial_stdout_and_stderr(self):
        source = (
            "import sys, time\n"
            "print('started', flush=True)\n"
            "print('diagnostic', file=sys.stderr, flush=True)\n"
            "time.sleep(10)\n"
        )
        with temporary_directory() as root:
            result = self.invoke(root, source, timeout=0.2)
            self.assertEqual(result.status, "TIMED_OUT")
            self.assertIn("started", result.stdout_path.read_text(encoding="utf-8"))
            self.assertIn("diagnostic", result.stderr_path.read_text(encoding="utf-8"))
            self.assertIn("deadline", result.error or "")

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
