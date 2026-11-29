"""Adversarial controls for deterministic unit shards and their parent receipts."""

import copy
import hashlib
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
from run_unit_tests import ProcessResult, _aggregate_mode, _validate_shards, run_process


class ParallelUnitRunnerTests(unittest.TestCase):
    def prepare(self, root, source):
        (root / "tools").mkdir()
        (root / "tests/unit").mkdir(parents=True)
        for name in ("run_unit_tests.py", "unit_test_worker.py", "requirement_witnesses.py"):
            shutil.copyfile(ROOT / "tools" / name, root / "tools" / name)
        (root / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\naddopts = ["--import-mode=importlib"]\n'
            'markers = ["slow: stress sweep"]\n',
            encoding="utf-8",
        )
        (root / "tests/unit/test_control.py").write_text(source, encoding="utf-8")

    def invoke(self, root, *arguments, expected=0, stable=True, extra_env=None):
        env = os.environ.copy()
        env.update(
            PYTHONOPTIMIZE="2", PYTEST_ADDOPTS="--maxfail=1", PYTEST_PLUGINS="missing_plugin"
        )
        env.update(extra_env or {})
        completed = subprocess.run(
            [sys.executable, str(root / "tools/run_unit_tests.py"), *arguments],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, expected, completed.stdout + completed.stderr)
        receipt = json.loads(completed.stdout.splitlines()[-1])
        self.assertEqual(receipt["revision_stable"], stable)
        self.assertEqual(receipt["acceptance_status"], "UNCHANGED")
        evidence = root / receipt["evidence_root"]
        for mode in receipt["modes"]:
            for record in [mode, *mode["shards"]]:
                for log in record["logs"].values():
                    self.assertEqual(
                        hashlib.sha256((evidence / log["path"]).read_bytes()).hexdigest(),
                        log["sha256"],
                    )
        return receipt

    def test_parallel_modes_overlap_and_execute_each_item_once_with_stable_fingerprints(self):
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
            self.assertEqual(parallel["fingerprints"], serial["fingerprints"])
            self.assertEqual(
                [m["collection_sha256"] for m in parallel["modes"]],
                [m["collection_sha256"] for m in serial["modes"]],
            )
            self.assertEqual([m["mode"] for m in parallel["modes"]], ["normal", "optimized"])

    def test_failed_skipped_subtests_and_setup_errors_preserve_parent_counts(self):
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
                    {"tests": 5, "passed": 2, "failures": 1, "errors": 1, "skipped": 1},
                )
                self.assertEqual(mode["subtests"]["failed"], 1)
                self.assertEqual(mode["subtests"]["skipped"], 1)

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
                "    time.sleep(10)\n",
            )
            result = self.invoke(root, "--timeout", "1", "--jobs", "2", expected=1)
            self.assertEqual(result["runner_status"], "TIMED_OUT")
            self.assertEqual(len(result["modes"]), 2)
            self.assertTrue(all(mode["runner_status"] == "TIMED_OUT" for mode in result["modes"]))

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

    def test_single_worker_modes_keep_fingerprints_and_source_mutation_invalidates(self):
        with temporary_directory() as root:
            self.prepare(root, "def test_one(): pass\n")
            serial = self.invoke(root, "--jobs", "2")
            parallel = self.invoke(root, "--jobs", "4")
            self.assertEqual(serial["fingerprints"], parallel["fingerprints"])
            self.assertEqual(serial["counts"], parallel["counts"])
            source = root / "src/control.py"
            source.parent.mkdir()
            source.write_text("initial", encoding="utf-8")
            (root / "tests/unit/test_control.py").write_text(
                "from pathlib import Path\ndef test_mutation():\n"
                '    Path("src/control.py").write_text("changed")\n',
                encoding="utf-8",
            )
            result = self.invoke(root, "--jobs", "2", expected=1, stable=False)
            self.assertEqual(result["runner_status"], "INVALIDATED")
            self.assertNotEqual(
                result["fingerprints"]["source"], result["revision_after_run"]["source"]
            )
            self.assertEqual(result["fingerprints"]["tests"], result["revision_after_run"]["tests"])

    @patch("run_unit_tests.definitions", return_value=[])
    def test_parent_rejects_incomplete_mismatched_or_forged_shards(self, _definitions):
        nodes = ["tests/unit/test_control.py::test_a", "tests/unit/test_control.py::test_b"]
        digest = hashlib.sha256("".join(node + "\n" for node in nodes).encode()).hexdigest()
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
                    inventory_sha256=digest,
                    slow_sha256=hashlib.sha256(b"").hexdigest(),
                    collection_node_ids=nodes,
                    assigned_node_ids=nodes[index::2],
                    completed_node_ids=nodes[index::2],
                    collection_sha256=digest,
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
                results.append(ProcessResult("PASSED", 0, 0.1, summary, stdout, stderr, "", ""))
            for result in results:
                result.summary.update(
                    witness_schema="plaineda/requirement-witnesses/1",
                    requirement_inventory=[],
                    requirement_inventory_sha256=hashlib.sha256(b"[]").hexdigest(),
                    requirement_outcomes=[],
                    requirement_observations=[],
                )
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
                ("inventory_sha256", "a" * 64),
                ("slow_sha256", "a" * 64),
                ("skipped", 1),
            ):
                with self.subTest(key=key):
                    changed = copy.deepcopy(results[1].summary)
                    changed[key] = value
                    bad = [results[0], replace(results[1], summary=changed)]
                    with self.assertRaises((ValueError, TypeError)):
                        _validate_shards("normal", bad)
                    # Aggregation must still retain an error receipt for malformed counts.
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
            self.assertEqual(full["fingerprints"]["source"], fast["fingerprints"]["source"])
            self.assertEqual(full["fingerprints"]["tests"], fast["fingerprints"]["tests"])
            self.assertNotEqual(full["revision_id"], fast["revision_id"])
            self.assertNotEqual(
                full["fingerprints"]["selection"], fast["fingerprints"]["selection"]
            )
            for full_mode, fast_mode in zip(full["modes"], fast["modes"], strict=True):
                self.assertEqual(full_mode["inventory_sha256"], fast_mode["inventory_sha256"])
                self.assertEqual(full_mode["slow_sha256"], fast_mode["slow_sha256"])
                self.assertNotEqual(full_mode["collection_sha256"], fast_mode["collection_sha256"])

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
                result["modes"][0]["collection_sha256"], result["modes"][1]["collection_sha256"]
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

    @patch("run_unit_tests.definitions", return_value=[])
    def test_parent_rejects_self_consistent_inexact_fast_selections(self, _definitions):
        nodes = [f"tests/unit/test_control.py::test_{name}" for name in ("a", "b", "slow")]

        def digest(values):
            return hashlib.sha256("".join(n + "\n" for n in values).encode()).hexdigest()

        with temporary_directory() as root:
            stdout, stderr = root / "out", root / "err"
            stdout.touch()
            stderr.touch()
            summary = dict(
                profile="fast",
                selection="not slow",
                inventory_node_ids=nodes,
                inventory_sha256=digest(nodes),
                slow_node_ids=nodes[2:],
                slow_sha256=digest(nodes[2:]),
                collection_node_ids=nodes[:2],
                collection_sha256=digest(nodes[:2]),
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
            summary.update(
                witness_schema="plaineda/requirement-witnesses/1",
                requirement_inventory=[],
                requirement_inventory_sha256=hashlib.sha256(b"[]").hexdigest(),
                requirement_outcomes=[],
                requirement_observations=[],
            )
            result = ProcessResult("PASSED", 0, 0.1, summary, stdout, stderr, "", "")
            _validate_shards("normal", [result], "fast")
            with self.assertRaises(ValueError):
                _validate_shards("normal", [result])
            for selected in (nodes[:1], nodes, nodes[1:]):
                forged = dict(
                    summary,
                    collection_node_ids=selected,
                    collection_sha256=digest(selected),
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
