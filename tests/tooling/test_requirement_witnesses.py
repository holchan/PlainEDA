"""Real subprocess controls for the bounded requirement witness receipt contract."""

import copy
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.tooling import test_parallel_unit_test_runner as runner_tests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from requirement_witnesses import SCHEMA, definitions, digest, observations, static_errors
from run_unit_tests import ProcessResult, _validate_shards, revision_fingerprints
from unit_test_worker import UnitTestReportPlugin

KEYS = [["TEST", "owned-unit"], ["TEST", "shared-unit"]]
SOURCE = """import pytest
@pytest.mark.parametrize("value", [
    pytest.param(1, marks=pytest.mark.requirement("TEST", "owned-unit")),
    pytest.param(2, marks=pytest.mark.requirement("TEST", "shared-unit")),
])
def test_relationship(value):
    assert value in (1, 2)
"""


def prepare(root, source=SOURCE):
    runner = runner_tests.ParallelUnitRunnerTests()
    runner.prepare(root, source)
    contracts = root / "tests/contracts"
    contracts.mkdir()
    (contracts / "requirements.toml").write_text(
        '[[requirements]]\nid="TEST"\nwitnesses=["owned-unit", "shared-unit"]\n',
        encoding="utf-8",
    )
    return runner


def test_real_shards_bind_keys_and_modes_to_actual_execution(tmp_path):
    runner = prepare(tmp_path)
    receipt = runner.invoke(tmp_path, "--jobs", "4")
    assert receipt["witness_schema"] == SCHEMA
    for mode in receipt["modes"]:
        assert [r["observation"] for r in mode["requirement_observations"]] == ["passed"] * 2
        assert len(mode["assigned_node_ids"]) == 2
        assert len(mode["requirement_outcomes"]) == 2
        assert all(len(row["reports"]) == 3 for row in mode["requirement_outcomes"])
    mode = receipt["modes"][0]
    evidence = tmp_path / receipt["evidence_root"]
    results = []
    for shard in mode["shards"]:
        stdout = evidence / shard["logs"]["stdout"]["path"]
        stderr = evidence / shard["logs"]["stderr"]["path"]
        summary = json.loads(stdout.read_text().splitlines()[-1])
        results.append(ProcessResult("PASSED", 0, 0.1, summary, stdout, stderr, "", ""))
    with patch("run_unit_tests.definitions", return_value=KEYS):
        _validate_shards("normal", results)
        forged = copy.deepcopy(results[1].summary)
        rows = forged["requirement_inventory"]
        rows[0]["node_id"], rows[1]["node_id"] = rows[1]["node_id"], rows[0]["node_id"]
        forged["requirement_inventory_sha256"] = digest(rows)
        forged["requirement_observations"] = observations(
            rows, forged["assigned_node_ids"], forged["requirement_outcomes"]
        )
        with pytest.raises(ValueError, match="binding inventories differ"):
            _validate_shards("normal", [results[0], replace(results[1], summary=forged)])
    previous = receipt["modes"][0]["requirement_inventory_sha256"]
    path = tmp_path / "tests/unit/test_control.py"
    path.rename(path.with_name("test_renamed.py"))
    path = path.with_name("test_renamed.py")
    path.write_text(SOURCE.replace("test_relationship", "test_renamed"), encoding="utf-8")
    renamed = runner.invoke(tmp_path, "--jobs", "4")
    assert renamed["modes"][0]["requirement_inventory_sha256"] != previous
    assert [r["case"] for r in renamed["modes"][0]["requirement_observations"]] == [
        "owned-unit",
        "shared-unit",
    ]


@pytest.mark.parametrize("marker", ["skip(reason='control')", "xfail(reason='control')"])
def test_skip_xfail_and_xpass_are_not_passing_observations(tmp_path, marker):
    source = SOURCE.replace(
        'marks=pytest.mark.requirement("TEST", "shared-unit")',
        'marks=[pytest.mark.requirement("TEST", "shared-unit"), pytest.mark.' + marker + "]",
    )
    runner = prepare(tmp_path, source)
    receipt = runner.invoke(tmp_path, "--jobs", "4")
    for mode in receipt["modes"]:
        assert [r["observation"] for r in mode["requirement_observations"]] == [
            "passed",
            "not-passed",
        ]
    if marker.startswith("xfail"):
        (tmp_path / "tests/unit/test_control.py").write_text(
            source.replace("assert value in (1, 2)", "assert value == 1"), encoding="utf-8"
        )
        receipt = runner.invoke(tmp_path, "--jobs", "4")
        assert receipt["modes"][0]["requirement_observations"][1]["observation"] == "not-passed"


def test_fast_exclusion_retains_binding_without_an_observation(tmp_path):
    source = SOURCE.replace(
        'marks=pytest.mark.requirement("TEST", "shared-unit")',
        'marks=[pytest.mark.requirement("TEST", "shared-unit"), pytest.mark.slow]',
    )
    runner = prepare(tmp_path, source)
    receipt = runner.invoke(tmp_path, "--profile", "fast", "--jobs", "4")
    for mode in receipt["modes"]:
        assert len(mode["requirement_inventory"]) == 2
        assert [row["case"] for row in mode["requirement_observations"]] == ["owned-unit"]


@pytest.mark.parametrize("edit", ["missing", "duplicate", "unknown", "ambiguous"])
def test_invalid_marker_inventory_cannot_pass_a_real_runner(tmp_path, edit):
    source = SOURCE
    if edit == "missing":
        source = source.replace('marks=pytest.mark.requirement("TEST", "shared-unit")', "marks=[]")
    elif edit == "duplicate":
        source = source.replace('"shared-unit"', '"owned-unit"')
    elif edit == "unknown":
        source = source.replace('"shared-unit"', '"unknown-unit"')
    else:
        source = source.replace(
            'marks=pytest.mark.requirement("TEST", "shared-unit")',
            'marks=[pytest.mark.requirement("TEST", "shared-unit"), '
            'pytest.mark.requirement("TEST", "owned-unit")]',
        )
    runner = prepare(tmp_path, source)
    assert static_errors(tmp_path)
    receipt = runner.invoke(tmp_path, "--jobs", "4", expected=1)
    assert receipt["runner_status"] == "ERRORED"
    assert all(not mode["requirement_observations"] for mode in receipt["modes"])


def complete_summary(root):
    node = "tests/unit/test_control.py::test_relationship"
    plugin = UnitTestReportPlugin(root)
    plugin.collection_complete = True
    plugin.inventory_node_ids = plugin.collection_node_ids = plugin.node_ids = [node]
    plugin.requirement_inventory = [{"requirement": "TEST", "case": "owned-unit", "node_id": node}]
    for phase in ("setup", "call", "teardown"):
        plugin.pytest_runtest_logreport(SimpleNamespace(nodeid=node, when=phase, outcome="passed"))
    plugin.pytest_sessionfinish(None, 0)
    return plugin


def test_parent_rejects_forged_missing_duplicate_and_incomplete_evidence(tmp_path):
    mode = "optimized" if sys.flags.optimize else "normal"
    plugin = complete_summary(tmp_path)
    summary = plugin.summary(0)
    log = tmp_path / "log"
    log.touch()
    result = ProcessResult("PASSED", 0, 0.1, summary, log, log, "", "")
    with patch("run_unit_tests.definitions", return_value=KEYS[:1]):
        _validate_shards(mode, [result])
        mutations = []
        for key in ("requirement_inventory", "requirement_outcomes", "requirement_observations"):
            for value in (None, [], summary[key] * 2):
                mutations.append((key, value))
        for reports in (
            [],
            summary["requirement_outcomes"][0]["reports"][:2],
            summary["requirement_outcomes"][0]["reports"] * 2,
        ):
            mutations.append(
                ("requirement_outcomes", [{"node_id": plugin.node_ids[0], "reports": reports}])
            )
        mutations.append(("requirement_inventory_sha256", "0" * 64))
        for key, value in mutations:
            forged = copy.deepcopy(summary)
            forged[key] = value
            with pytest.raises((ValueError, TypeError)):
                _validate_shards(mode, [replace(result, summary=forged)])
        forged = copy.deepcopy(summary)
        forged["requirement_inventory"][0]["node_id"] = "tests/unit/forged.py::test_wrong"
        forged["requirement_inventory_sha256"] = digest(forged["requirement_inventory"])
        with pytest.raises(ValueError):
            _validate_shards(mode, [replace(result, summary=forged)])


@pytest.mark.parametrize("phase", ["setup", "call", "teardown"])
def test_missing_actual_phase_and_duplicate_phase_never_pass(tmp_path, phase):
    plugin = complete_summary(tmp_path)
    node = plugin.node_ids[0]
    original = list(plugin.reports[node])
    plugin.reports[node] = [report for report in original if report.when != phase]
    assert plugin.summary(0)["requirement_observations"][0]["observation"] == "not-passed"
    plugin.reports[node] = original + [original[0]]
    assert plugin.summary(0)["requirement_observations"][0]["observation"] == "not-passed"


def test_binding_changes_selection_and_helper_changes_harness(tmp_path):
    prepare(tmp_path)
    with patch("run_unit_tests.ROOT", tmp_path):
        before = revision_fingerprints(None)
        registry = tmp_path / "tests/contracts/requirements.toml"
        registry.write_text(registry.read_text().replace("shared-unit", "renamed-unit"))
        after = revision_fingerprints(None)
        assert before["selection"] != after["selection"]
        helper = tmp_path / "tools/requirement_witnesses.py"
        helper.write_text(helper.read_text() + "\n")
        assert revision_fingerprints(None)["harness"] != after["harness"]


@pytest.mark.parametrize("value", ['"a"', "{ a = true }", "true", "1"])
def test_witness_keys_require_an_array_in_the_registry(tmp_path, value):
    prepare(tmp_path)
    registry = tmp_path / "tests/contracts/requirements.toml"
    registry.write_text(f'[[requirements]]\nid="TEST"\nwitnesses={value}\n')
    with pytest.raises(ValueError, match="must be a list"):
        definitions(tmp_path)


def test_distinct_case_keys_do_not_disambiguate_duplicate_requirement_ids(tmp_path):
    prepare(tmp_path)
    registry = tmp_path / "tests/contracts/requirements.toml"
    registry.write_text(
        '[[requirements]]\nid="TEST"\nwitnesses=["owned-unit"]\n'
        '[[requirements]]\nid="TEST"\nwitnesses=["shared-unit"]\n'
    )
    with pytest.raises(ValueError, match="Duplicate requirement"):
        definitions(tmp_path)


def test_requirement_declaration_changes_invalidate_receipts_with_unchanged_keys(tmp_path):
    prepare(tmp_path)
    registry = tmp_path / "tests/contracts/requirements.toml"
    registry.write_text(registry.read_text() + 'implementation_test="partial"\n')
    with patch("run_unit_tests.ROOT", tmp_path):
        before = revision_fingerprints(None)
        registry.write_text(registry.read_text().replace('"partial"', '"planned"'))
        after = revision_fingerprints(None)
    assert before["selection"] == after["selection"]
    assert before["source"] == after["source"] and before["tests"] == after["tests"]
    assert before["harness"] != after["harness"]
    assert before["revision"] != after["revision"]
