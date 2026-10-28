"""The unit runner preserves raw process output and classifies worker states."""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from run_unit_tests import ProcessResult, _mode_record, run_process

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
            }
            result = ProcessResult(
                "FAILED", 1, 1.25, summary, stdout, stderr, "a" * 64, "b" * 64
            )
            record = _mode_record("normal", result, root)
            self.assertEqual(
                record["counts"],
                {"tests": 12, "passed": 9, "failures": 1, "errors": 0, "skipped": 2},
            )
            self.assertEqual(record["failure_cases"], ["suite.Test.test_failed"])
            self.assertEqual(record["logs"]["stdout"]["sha256"], "a" * 64)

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


if __name__ == "__main__":
    unittest.main()
