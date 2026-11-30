"""Adversarial controls for deterministic unit shards and their parent results."""

import copy
import json
import os
import shutil
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from run_unit_tests import (
    ProcessResult,
    _aggregate_mode,
    _validate_shards,
    _write_json,
    run_process,
)


class ParallelUnitRunnerTests(unittest.TestCase):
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
            path.write_text(json.dumps({"old": True}), encoding="utf-8")
            previous = path.read_bytes()
            expected = {"new": True}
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
                patch("run_unit_tests.os.replace", side_effect=replace_staged),
                patch("run_unit_tests.time.sleep") as sleep,
            ):
                if succeeds:
                    _write_json(path, {"new": True})
                else:
                    with self.assertRaises(type(error)) as caught:
                        _write_json(path, {"new": True})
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

    def prepare(self, root, source):
        (root / "tools").mkdir()
        (root / "tests/unit").mkdir(parents=True)
        for name in ("run_unit_tests.py", "unit_test_worker.py"):
            shutil.copyfile(ROOT / "tools" / name, root / "tools" / name)
        (root / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\naddopts = ["--import-mode=importlib"]\n'
            'markers = ["slow: stress sweep"]\n',
            encoding="utf-8",
        )
        (root / "tests/unit/test_control.py").write_text(source, encoding="utf-8")

    def invoke(self, root, *arguments, expected=0):
        env = os.environ.copy()
        env.update(
            PYTHONOPTIMIZE="2", PYTEST_ADDOPTS="--maxfail=1", PYTEST_PLUGINS="missing_plugin"
        )
        completed = subprocess.run(
            [sys.executable, str(root / "tools/run_unit_tests.py"), *arguments],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, expected, completed.stdout + completed.stderr)
        result = json.loads(completed.stdout.splitlines()[-1])
        evidence = root / result["evidence_root"]
        for mode in result["modes"]:
            for record in [mode, *mode["shards"]]:
                for log in record["logs"].values():
                    self.assertTrue((evidence / log["path"]).is_file())
        return result

    def test_parallel_modes_overlap_and_execute_each_item_once(self):
        source = """import sys, time
from pathlib import Path
import pytest
@pytest.mark.parametrize("case", range(4))
def test_visit(case):
    mode = int(sys.flags.optimize > 0)
    directory = Path("visits")
    directory.mkdir(exist_ok=True)
    target = directory / f"{mode}-{case}"
    with target.open("x") as stream:
        stream.write(str(sys.flags.optimize))
    deadline = time.monotonic() + 5
    while not (directory / f"{1-mode}-{case}").exists():
        if time.monotonic() > deadline:
            pytest.fail("normal and optimized modes did not overlap")
        time.sleep(0.01)
"""
        with temporary_directory() as root:
            self.prepare(root, source)
            parallel = self.invoke(root, "--jobs", "4")
            self.assertEqual(parallel["runner_status"], "PASSED")
            self.assertEqual(parallel["counts"]["tests"], 8)
            self.assertEqual(len(list((root / "visits").iterdir())), 8)
            shutil.rmtree(root / "visits")
            # Two processes provide concurrent modes without intra-mode shards.
            serial = self.invoke(root, "--jobs", "2")
            self.assertEqual(parallel["counts"], serial["counts"])
            self.assertEqual(
                [m["collection_node_ids"] for m in parallel["modes"]],
                [m["collection_node_ids"] for m in serial["modes"]],
            )
            self.assertEqual([m["mode"] for m in parallel["modes"]], ["normal", "optimized"])

    def test_failed_skipped_subtests_and_fixture_errors_preserve_parent_counts(self):
        source = """import unittest
import pytest
class TestMixed(unittest.TestCase):
    def test_failed_subtest(self):
        with self.subTest(value="wrong"):
            self.assertEqual(1, 2)
    def test_skipped_subtest(self):
        with self.subTest(value="skip"):
            self.skipTest("subtest skip")
    @unittest.skip("parent skip")
    def test_skip(self): pass
@pytest.fixture
def broken(): raise ValueError("setup control")
def test_error(broken): pass
@pytest.fixture
def broken_teardown():
    yield
    raise RuntimeError("teardown control")
def test_teardown_error(broken_teardown): pass
def test_pass(): pass
"""
        with temporary_directory() as root:
            self.prepare(root, source)
            result = self.invoke(root, "--jobs", "4", expected=1)
            self.assertEqual(result["runner_status"], "FAILED")
            self.assertEqual(len(result["modes"]), 2)
            for mode in result["modes"]:
                self.assertEqual(
                    mode["counts"],
                    {"tests": 6, "passed": 2, "failures": 1, "errors": 2, "skipped": 1},
                )
                self.assertEqual(mode["subtests"]["failed"], 1)
                self.assertEqual(mode["subtests"]["skipped"], 1)
                self.assertTrue(mode["complete"])
                errors = {
                    row["node_id"]: row
                    for row in mode["item_diagnostics"]
                    if row["outcome"] == "error"
                }
                self.assertEqual(len(errors), 2)
                for case, phase, exception in (
                    ("test_error", "setup", "ValueError: setup control"),
                    ("test_teardown_error", "teardown", "RuntimeError: teardown control"),
                ):
                    row = errors[f"tests/unit/test_control.py::{case}"]
                    log = (root / result["evidence_root"] / row["log"]).read_text()
                    self.assertIn(f"ERROR at {phase} of {case}", log)
                    self.assertIn(exception, log)

    def test_optimized_crash_preserves_sibling_failed_parent_and_subtest(self):
        source = """import os, sys, unittest
class TestModes(unittest.TestCase):
    def test_a_subtest(self):
        if sys.flags.optimize:
            with self.subTest(value="optimized-control"):
                self.assertEqual(1, 2, "subtest assertion control")
    def test_b_exit(self):
        if sys.flags.optimize:
            print("before exit 23", flush=True)
            os._exit(23)
"""
        with temporary_directory() as root:
            self.prepare(root, source)
            result = self.invoke(root, "--mode", "both", "--jobs", "4", expected=1)
            self.assertEqual(result["runner_status"], "ERRORED")
            normal, optimized = result["modes"]
            self.assertEqual(normal["runner_status"], "PASSED")
            self.assertTrue(normal["complete"])
            self.assertEqual(normal["counts"]["passed"], 2)
            self.assertFalse(optimized["complete"])
            self.assertEqual(
                optimized["counts"],
                {"tests": 1, "passed": 0, "failures": 1, "errors": 0, "skipped": 0},
            )
            self.assertEqual(optimized["subtests"]["failed"], 1)
            self.assertEqual(
                optimized["failure_cases"],
                ["tests/unit/test_control.py::TestModes::test_a_subtest"],
            )
            (failure,) = optimized["process_failures"]
            self.assertEqual(failure["mode"], "optimized")
            self.assertEqual(failure["shard_index"], 1)
            self.assertEqual(failure["returncode"], 23)
            evidence = root / result["evidence_root"]
            log = (evidence / optimized["item_diagnostics"][0]["log"]).read_text()
            self.assertIn("optimized-control", log)
            self.assertIn("subtest assertion control", log)
            crash_log = (evidence / failure["logs"]["stdout"]["path"]).read_text()
            self.assertIn("before exit 23", crash_log)

    def test_interrupted_worker_retains_completed_subtest_and_identifies_next_item(self):
        source = """import os, unittest
class TestRecovery(unittest.TestCase):
    def test_a_pass(self): pass
    def test_b_named_subtest(self):
        with self.subTest(case="named-subtest"):
            self.assertEqual(1, 2, "subtest assertion control")
    def test_c_exit(self): os._exit(23)
"""
        with temporary_directory() as root:
            self.prepare(root, source)
            result = self.invoke(root, "--mode", "optimized", "--jobs", "1", expected=1)
            mode = result["modes"][0]
            self.assertEqual(mode["runner_status"], "ERRORED")
            self.assertFalse(mode["complete"])
            self.assertEqual(
                mode["counts"],
                {"tests": 2, "passed": 1, "failures": 1, "errors": 0, "skipped": 0},
            )
            self.assertEqual(mode["subtests"]["failed"], 1)
            self.assertEqual(
                mode["completed_node_ids"],
                [
                    "tests/unit/test_control.py::TestRecovery::test_a_pass",
                    "tests/unit/test_control.py::TestRecovery::test_b_named_subtest",
                ],
            )
            failure = next(row for row in mode["item_diagnostics"] if row["outcome"] == "failed")
            self.assertTrue(failure["failed_subtest"])
            self.assertEqual(failure["failed_phase"], "call")
            self.assertIn("named-subtest", failure["failure_detail"])
            self.assertIn("subtest assertion control", failure["failure_detail"])
            self.assertEqual(
                mode["interrupted_node_ids"],
                ["tests/unit/test_control.py::TestRecovery::test_c_exit"],
            )
            interruption = next(
                row for row in mode["item_diagnostics"] if row["outcome"] == "interrupted"
            )
            self.assertIn("code 23", interruption["detail"])
            (process_failure,) = mode["process_failures"]
            self.assertEqual(process_failure["returncode"], 23)
            partial = root / result["evidence_root"] / mode["shards"][0]["logs"]["partial"]["path"]
            self.assertTrue(partial.is_file())

    def test_timed_out_item_keeps_prior_outcomes_and_deadline(self):
        source = """import time, unittest
class TestRecovery(unittest.TestCase):
    def test_a_pass(self): pass
    def test_b_named_subtest(self):
        with self.subTest(case="named-subtest"):
            self.assertEqual(1, 2, "subtest assertion control")
    def test_c_wait(self): time.sleep(30)
"""
        with temporary_directory() as root:
            self.prepare(root, source)
            result = self.invoke(
                root, "--mode", "optimized", "--timeout", "5", "--jobs", "1", expected=1
            )
            mode = result["modes"][0]
            self.assertEqual(mode["runner_status"], "TIMED_OUT")
            self.assertFalse(mode["complete"])
            self.assertEqual(
                mode["counts"],
                {"tests": 2, "passed": 1, "failures": 1, "errors": 0, "skipped": 0},
            )
            self.assertEqual(mode["subtests"]["failed"], 1)
            self.assertEqual(
                mode["interrupted_node_ids"],
                ["tests/unit/test_control.py::TestRecovery::test_c_wait"],
            )
            (process_failure,) = mode["process_failures"]
            self.assertIn("5s process-exit deadline", process_failure["error"])
            self.assertEqual(process_failure["runner_status"], "TIMED_OUT")

    def test_collection_interruption_reports_zero_completed_and_exit_code(self):
        with temporary_directory() as root:
            self.prepare(root, "import os\nos._exit(24)\ndef test_never_collected(): pass\n")
            result = self.invoke(root, "--mode", "optimized", "--jobs", "1", expected=1)
            mode = result["modes"][0]
            self.assertEqual(mode["runner_status"], "ERRORED")
            self.assertEqual(mode["counts"]["tests"], 0)
            self.assertEqual(mode["completed_node_ids"], [])
            self.assertFalse(mode["complete"])
            (process_failure,) = mode["process_failures"]
            self.assertEqual(process_failure["returncode"], 24)
            self.assertIn("code 24", process_failure["error"])

    def test_complete_both_modes_match_ordinary_pytest_counts(self):
        source = """import pytest
def test_a_pass(): pass
def test_b_pass(): pass
@pytest.mark.skip(reason="ordinary skip")
def test_c_skip(): pass
def test_d_failure(): pytest.fail("complete assertion control")
"""
        with temporary_directory() as root:
            self.prepare(root, source)
            expected_counts = []
            for optimized in (False, True):
                command = (
                    [sys.executable]
                    + (["-O"] if optimized else [])
                    + [
                        "-m",
                        "pytest",
                        "-q",
                    ]
                )
                command.append("tests/unit/test_control.py")
                ordinary = subprocess.run(
                    command,
                    cwd=root,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(ordinary.returncode, 1, ordinary.stdout + ordinary.stderr)
                self.assertIn("1 failed", ordinary.stdout)
                self.assertIn("2 passed", ordinary.stdout)
                self.assertIn("1 skipped", ordinary.stdout)
                expected_counts.append((4, 2, 1, 0, 1))
            result = self.invoke(root, "--mode", "both", "--jobs", "2", expected=1)
            self.assertEqual(
                [
                    (
                        mode["counts"]["tests"],
                        mode["counts"]["passed"],
                        mode["counts"]["failures"],
                        mode["counts"]["errors"],
                        mode["counts"]["skipped"],
                    )
                    for mode in result["modes"]
                ],
                expected_counts,
            )

    def test_empty_shards_are_valid_but_empty_collection_and_import_errors_are_not(self):
        with temporary_directory() as root:
            self.prepare(root, "def test_one(): pass\n")
            result = self.invoke(root, "--mode", "normal", "--jobs", "4")
            self.assertEqual(result["counts"]["tests"], 1)
            path = root / "tests/unit/test_control.py"
            for source in ("", 'raise ValueError("import control")\n'):
                path.write_text(source, encoding="utf-8")
                result = self.invoke(root, "--jobs", "4", expected=1)
                self.assertEqual(result["runner_status"], "ERRORED")

    def test_process_deadline_retains_both_modes_and_partial_logs(self):
        with temporary_directory() as root:
            self.prepare(
                root,
                'import time\ndef test_wait():\n    print("partial", flush=True)\n'
                "    time.sleep(30)\n",
            )
            # Allow interpreter and pytest startup before testing retained output.
            result = self.invoke(root, "--timeout", "5", "--jobs", "2", expected=1)
            self.assertEqual(result["runner_status"], "TIMED_OUT")
            self.assertEqual(len(result["modes"]), 2)
            self.assertTrue(all(mode["runner_status"] == "TIMED_OUT" for mode in result["modes"]))
            for mode in result["modes"]:
                self.assertFalse(mode["complete"])
                (failure,) = mode["process_failures"]
                self.assertEqual(failure["mode"], mode["mode"])
                self.assertEqual(failure["shard_index"], 0)
                self.assertIn("5s process-exit deadline", failure["error"])
                log = root / result["evidence_root"] / failure["logs"]["stdout"]["path"]
                self.assertIn("partial", log.read_text())

    def test_mode_collection_mismatch_and_abrupt_worker_exit_prevent_success(self):
        with temporary_directory() as root:
            self.prepare(
                root,
                "import sys, pytest\n"
                '@pytest.mark.parametrize("v", [0], ids=[str(sys.flags.optimize)])\n'
                "def test_mode(v): pass\n",
            )
            result = self.invoke(root, "--jobs", "4", expected=1)
            self.assertEqual(result["runner_status"], "ERRORED")
            self.assertIn("collections differ", result["validation_error"])
            (root / "tests/unit/test_control.py").write_text(
                "import os\ndef test_exit(): os._exit(23)\n", encoding="utf-8"
            )
            result = self.invoke(root, "--jobs", "2", expected=1)
            self.assertEqual(result["runner_status"], "ERRORED")
            self.assertTrue(all(mode["shards"][0]["returncode"] == 23 for mode in result["modes"]))

    def test_parent_rejects_incomplete_mismatched_or_forged_shards(self):
        nodes = ["tests/unit/test_control.py::test_a", "tests/unit/test_control.py::test_b"]
        with temporary_directory() as root:
            results = []
            for index in range(2):
                stdout, stderr = root / f"{index}.out", root / f"{index}.err"
                stdout.write_text("output", encoding="utf-8")
                stderr.write_text("", encoding="utf-8")
                summary = dict(
                    profile="full",
                    selection="all",
                    inventory_node_ids=nodes,
                    slow_node_ids=[],
                    collection_node_ids=nodes,
                    assigned_node_ids=nodes[index::2],
                    completed_node_ids=nodes[index::2],
                    collection_complete=True,
                    shard_index=index,
                    shard_count=2,
                    optimized=False,
                    tests=1,
                    failures=0,
                    errors=0,
                    skipped=0,
                    failure_cases=[],
                    error_cases=[],
                    skipped_cases=[],
                    subtests={},
                    infrastructure_error=False,
                    successful=True,
                )
                results.append(ProcessResult("PASSED", 0, 0.1, summary, stdout, stderr))
            _validate_shards("normal", results)
            for key, value in (
                ("completed_node_ids", []),
                ("optimized", True),
                ("collection_node_ids", nodes[:1]),
                ("shard_index", 0),
                ("tests", "invalid"),
                ("subtests", {"failed": -1}),
                ("profile", "fast"),
                ("selection", "not slow"),
                ("inventory_node_ids", nodes[:1]),
                ("slow_node_ids", ["tests/unit/test_control.py::test_unknown"]),
                ("skipped", 1),
            ):
                with self.subTest(key=key):
                    changed = copy.deepcopy(results[1].summary)
                    changed[key] = value
                    bad = [results[0], replace(results[1], summary=changed)]
                    with self.assertRaises((ValueError, TypeError)):
                        _validate_shards("normal", bad)
                    # Invalid shard data must not suppress a valid sibling outcome.
                    record = _aggregate_mode("normal", bad, root)
                    self.assertEqual(record["runner_status"], "ERRORED")
                    (root / "normal.stdout.log").unlink()
                    (root / "normal.stderr.log").unlink()
            with self.assertRaises(ValueError):
                _validate_shards("normal", results[:1])

    def test_combined_mode_refuses_a_serial_process_budget(self):
        with temporary_directory() as root:
            self.prepare(root, "def test_one(): pass\n")
            completed = subprocess.run(
                [sys.executable, str(root / "tools/run_unit_tests.py"), "--jobs", "1"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(completed.returncode, 2)
            self.assertIn("requires at least two jobs", completed.stderr)
            self.assertFalse((root / ".plaineda/unit-tests").exists())

    def test_fast_profile_is_exact_and_default_full_executes_the_inventory(self):
        source = """import sys, unittest
from pathlib import Path
import pytest
def visit(name):
    directory = Path("visits")
    directory.mkdir(exist_ok=True)
    with (directory / f"{int(sys.flags.optimize > 0)}-{name}").open("x") as stream:
        stream.write(name)
def test_fast(): visit("fast")
@pytest.mark.slow
@pytest.mark.parametrize("v", range(2))
def test_slow(v): visit(f"slow-{v}")
@pytest.mark.slow
class TestSlowClass:
    def test_class(self): visit("class")
class TestUnit(unittest.TestCase):
    @pytest.mark.slow
    def test_slow_method(self): visit("method")
    def test_fast_method(self): visit("method-fast")
"""
        with temporary_directory() as root:
            self.prepare(root, source)
            (root / "tests/unit/test_slow_module.py").write_text(
                "import pytest\npytestmark = pytest.mark.slow\ndef test_module(): pass\n",
                encoding="utf-8",
            )
            fast = self.invoke(root, "--profile", "fast", "--jobs", "4")
            self.assertEqual(fast["profile"], "python-unit-fast")
            self.assertEqual(fast["selection"], "not slow")
            self.assertFalse(fast["full_inventory"])
            self.assertEqual(fast["counts"]["tests"], 4)
            self.assertEqual(
                {p.name for p in (root / "visits").iterdir()},
                {f"{m}-{name}" for m in (0, 1) for name in ("fast", "method-fast")},
            )
            evidence = root / fast["evidence_root"]
            for mode in fast["modes"]:
                summary = json.loads(
                    (evidence / mode["shards"][0]["logs"]["stdout"]["path"])
                    .read_text()
                    .splitlines()[-1]
                )
                self.assertEqual(len(summary["inventory_node_ids"]), 7)
                self.assertEqual(len(summary["slow_node_ids"]), 5)
                self.assertEqual(len(summary["collection_node_ids"]), 2)
            shutil.rmtree(root / "visits")
            full = self.invoke(root, "--jobs", "4")
            self.assertEqual(full["profile"], "python-unit")
            self.assertEqual(full["selection"], "all")
            self.assertTrue(full["full_inventory"])
            self.assertEqual(full["counts"]["tests"], 14)
            self.assertEqual(len(list((root / "visits").iterdir())), 12)
            for full_mode, fast_mode in zip(full["modes"], fast["modes"], strict=True):
                self.assertEqual(full_mode["inventory_node_ids"], fast_mode["inventory_node_ids"])
                self.assertEqual(full_mode["slow_node_ids"], fast_mode["slow_node_ids"])
                self.assertNotEqual(
                    full_mode["collection_node_ids"], fast_mode["collection_node_ids"]
                )

    def test_fast_refuses_empty_selection_and_mode_dependent_slow_membership(self):
        with temporary_directory() as root:
            self.prepare(root, "import pytest\n@pytest.mark.slow\ndef test_slow(): pass\n")
            result = self.invoke(root, "--profile", "fast", "--jobs", "4", expected=1)
            self.assertEqual(result["runner_status"], "ERRORED")
            (root / "tests/unit/test_control.py").write_text(
                "import sys, pytest\ndef test_fast(): pass\n"
                "@pytest.mark.slow\ndef test_always_slow(): pass\n"
                "if sys.flags.optimize:\n"
                "    @pytest.mark.slow\n    def test_extra_slow(): pass\n",
                encoding="utf-8",
            )
            result = self.invoke(root, "--profile", "fast", "--jobs", "4", expected=1)
            self.assertEqual(result["runner_status"], "ERRORED")
            self.assertEqual(
                result["modes"][0]["collection_node_ids"], result["modes"][1]["collection_node_ids"]
            )
            self.assertIn("collections differ", result["validation_error"])
            (root / "tests/unit/test_control.py").write_text(
                "import sys, pytest\ndef test_fast(): pass\n"
                "@pytest.mark.slow\ndef test_always_slow(): pass\n"
                "@pytest.mark.slow if sys.flags.optimize else "
                "pytest.mark.skipif(False, reason='control')\n"
                "def test_conditional(): pass\n",
                encoding="utf-8",
            )
            result = self.invoke(root, "--profile", "fast", "--jobs", "4", expected=1)
            self.assertEqual(result["runner_status"], "ERRORED")

    def test_fast_does_not_hide_unmarked_failure_and_full_retains_slow_failure(self):
        with temporary_directory() as root:
            self.prepare(
                root,
                "import pytest\ndef test_fast(): pass\n"
                "@pytest.mark.slow\ndef test_slow(): pytest.fail('slow control')\n",
            )
            fast = self.invoke(root, "--profile", "fast", "--jobs", "4")
            self.assertEqual(fast["runner_status"], "PASSED")
            path = root / "tests/unit/test_control.py"
            path.write_text(path.read_text().replace("test_fast", "test_renamed"), encoding="utf-8")
            renamed = self.invoke(root, "--profile", "fast", "--jobs", "4")
            for mode in renamed["modes"]:
                self.assertEqual(
                    mode["completed_node_ids"], ["tests/unit/test_control.py::test_renamed"]
                )
            full = self.invoke(root, "--jobs", "4", expected=1)
            self.assertEqual(full["runner_status"], "FAILED")
            self.assertEqual(full["counts"]["failures"], 2)
            (root / "tests/unit/test_control.py").write_text(
                "import pytest\ndef test_fast(): pytest.fail('fast control')\n"
                "@pytest.mark.slow\ndef test_slow(): pass\n",
                encoding="utf-8",
            )
            fast = self.invoke(root, "--profile", "fast", "--jobs", "4", expected=1)
            self.assertEqual(fast["runner_status"], "FAILED")
            self.assertEqual(fast["counts"]["failures"], 2)
            full = self.invoke(root, "--jobs", "4", expected=1)
            self.assertEqual(full["counts"]["failures"], 2)
            for mode in full["modes"]:
                self.assertEqual(mode["failure_cases"], ["tests/unit/test_control.py::test_fast"])

    def test_parent_rejects_self_consistent_inexact_fast_selections(self):
        nodes = [f"tests/unit/test_control.py::test_{name}" for name in ("a", "b", "slow")]

        with temporary_directory() as root:
            stdout, stderr = root / "out", root / "err"
            stdout.touch()
            stderr.touch()
            summary = dict(
                profile="fast",
                selection="not slow",
                inventory_node_ids=nodes,
                slow_node_ids=nodes[2:],
                collection_node_ids=nodes[:2],
                assigned_node_ids=nodes[:2],
                completed_node_ids=nodes[:2],
                collection_complete=True,
                shard_index=0,
                shard_count=1,
                optimized=False,
                tests=2,
                failures=0,
                errors=0,
                skipped=0,
                failure_cases=[],
                error_cases=[],
                skipped_cases=[],
                subtests={},
                infrastructure_error=False,
                successful=True,
            )
            result = ProcessResult("PASSED", 0, 0.1, summary, stdout, stderr)
            _validate_shards("normal", [result], "fast")
            with self.assertRaises(ValueError):
                _validate_shards("normal", [result])
            for selected in (nodes[:1], nodes, nodes[1:]):
                forged = dict(
                    summary,
                    collection_node_ids=selected,
                    assigned_node_ids=selected,
                    completed_node_ids=selected,
                    tests=len(selected),
                )
                with self.subTest(selected=selected), self.assertRaises(ValueError):
                    _validate_shards("normal", [replace(result, summary=forged)], "fast")

    def test_cancellation_event_terminates_worker_without_accepting_summary(self):
        with temporary_directory() as root:
            cancellation = Event()
            cancellation.set()
            result = run_process(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                timeout=5,
                stdout_path=root / "out",
                stderr_path=root / "err",
                environment=os.environ.copy(),
                cancellation=cancellation,
            )
            self.assertEqual(result.status, "CANCELLED")
