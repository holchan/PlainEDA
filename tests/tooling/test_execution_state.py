"""The OPS queue keeps task lifecycle, evidence, and acceptance state separate."""

import contextlib
import csv
import io
import json
import os
import sys
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import execution_state  # noqa: E402
from execution_state import (  # noqa: E402
    atomic_write_state,
    checkpoint_status,
    evidence_errors,
    impact_plan,
    next_ready_task,
    resolve_state_path,
    sha256_file,
    validate_state,
)

from tests.support import temporary_directory


def state_fixture() -> dict:
    return {
        "schema": "plaineda/ops-execution-state/1",
        "acceptance_statuses_changed": False,
        "authority_refs": ["Product Master §10", "OPS-V1.0 §§2, 6, 7, 10"],
        "evidence": {
            "evidence-a": {
                "path": "C:/evidence.json",
                "sha256": "a" * 64,
                "revision_id": "revision-a",
                "kind": "focused-test",
                "supports_work_ids": ["OPS-TASK-0001"],
                "task_completion": "PASS",
            }
        },
        "tasks": [
            {
                "work_id": "OPS-TASK-0001",
                "state": "DONE",
                "kind": "DEFECT",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["identity"],
                "work_packages": ["V1/WP-08"],
                "acceptance_ids": ["ID1-001"],
                "evidence_ids": ["evidence-a"],
                "owner_oracle": "independent owner matcher",
                "exit_condition": "focused tests pass",
                "next_action": "run native oracle",
            },
            {
                "work_id": "OPS-TASK-0002",
                "state": "ACTIVE",
                "kind": "HARNESS",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["execution-state"],
                "work_packages": ["V1/WP-16"],
                "acceptance_ids": ["OPS-A-007"],
                "evidence_ids": [],
                "owner_oracle": "queue validator",
                "exit_condition": "queue and checkpoint validate",
                "next_action": "finish queue tests",
            },
        ],
        "checkpoint": {
            "active_work_id": "OPS-TASK-0002",
            "revision_id": "revision-a",
            "next_command": "run",
            "next_step_reason": "finish the active task",
            "fingerprints": {
                "source": "a",
                "tests": "b",
                "harness": "c",
                "product_spec": "d",
                "operations_spec": "e",
                "environment": "f",
                "revision": "revision-a",
            },
        },
    }


def runnable_state_fixture(root: Path) -> dict:
    product_archive = root / "product-spec.zip"
    operations_archive = root / "operations-spec.zip"
    product_archive.write_bytes(b"product authority")
    operations_archive.write_bytes(b"operations authority")
    operations_matrix = root / "operations.csv"
    with operations_matrix.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["id"])
        writer.writeheader()
        writer.writerow({"id": "OPS-A-007"})
    index_path = root / "index.json"
    index = {
        "product_acceptance": [
            {"id": "ID1-001", "execution_work_packages": ["WP-08"]}
        ],
        "operations_acceptance": [{"id": "OPS-A-007"}],
        "specifications": {
            "product": {
                "archive": str(product_archive),
                "sha256": sha256_file(product_archive),
            },
            "operations": {
                "archive": str(operations_archive),
                "sha256": sha256_file(operations_archive),
            },
        },
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    active_id = "OPS-TASK-ACTIVE"
    return {
        "schema": "plaineda/ops-execution-state/1",
        "acceptance_statuses_changed": False,
        "authority_refs": ["isolated test authority"],
        "authority": {
            "spec_index_path": str(index_path),
            "spec_index_sha256": sha256_file(index_path),
            "operations_matrix_path": str(operations_matrix),
            "operations_matrix_sha256": sha256_file(operations_matrix),
            "product_spec_sha256": index["specifications"]["product"]["sha256"],
            "operations_spec_sha256": index["specifications"]["operations"]["sha256"],
        },
        "evidence": {},
        "tasks": [
            {
                "work_id": active_id,
                "state": "ACTIVE",
                "kind": "HARNESS",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["runner"],
                "work_packages": ["WP-08"],
                "acceptance_ids": ["ID1-001"],
                "evidence_ids": [],
                "owner_oracle": "isolated runner fixture",
                "exit_condition": "runner resolves one selected state path",
                "next_action": "finish fixture verification",
            },
            {
                "work_id": "OPS-TASK-READY",
                "state": "READY",
                "kind": "HARNESS",
                "priority": "P1",
                "lane": "independent_pure",
                "owner_groups": ["isolated"],
                "work_packages": ["WP-08"],
                "acceptance_ids": ["OPS-A-007"],
                "evidence_ids": [],
                "owner_oracle": "isolated runner fixture",
                "exit_condition": "ready task is selected",
                "next_action": "finish fixture verification",
            },
        ],
        "checkpoint": {
            "active_work_id": active_id,
            "revision_id": "stale-fixture-revision",
            "next_command": "fixture",
            "next_step_reason": "exercise the state resolver",
            "fingerprints": {
                "source": "a",
                "tests": "b",
                "harness": "c",
                "product_spec": index["specifications"]["product"]["sha256"],
                "operations_spec": index["specifications"]["operations"]["sha256"],
                "environment": "d",
                "revision": "stale-fixture-revision",
            },
        },
    }


def run_state_command(
    arguments: list[str], environment: dict[str, str] | None = None
) -> tuple[int, dict]:
    output = io.StringIO()
    with patch.dict(os.environ, environment or {}, clear=True), contextlib.redirect_stdout(output):
        code = execution_state.main(arguments)
    return code, json.loads(output.getvalue())


class ExecutionStateTests(unittest.TestCase):
    def validate(self, state: dict) -> list[str]:
        return validate_state(
            state,
            product_ids={"ID1-001", "CS1-028"},
            operations_ids={"OPS-A-007", "OPS-A-011"},
            valid_wps={"V1/WP-08", "V1/WP-16", "V1/WP-17"},
        )

    def test_valid_state_separates_task_done_from_product_acceptance(self):
        self.assertEqual(self.validate(state_fixture()), [])

    def test_rejects_unknown_acceptance_and_work_package(self):
        state = state_fixture()
        state["tasks"][0]["acceptance_ids"] = ["ID1-999"]
        state["tasks"][0]["work_packages"] = ["WP-08"]
        errors = self.validate(state)
        self.assertTrue(any("unknown acceptance IDs" in error for error in errors))
        self.assertTrue(any("unknown work packages" in error for error in errors))

    def test_done_requires_evidence_and_blocked_requires_reopen_condition(self):
        done = state_fixture()
        done["tasks"][0]["evidence_ids"] = []
        self.assertTrue(any("DONE requires" in error for error in self.validate(done)))
        blocked = state_fixture()
        blocked["tasks"][0].update(state="BLOCKED", blocker={"cause": "license unavailable"})
        self.assertTrue(any("BLOCKED requires" in error for error in self.validate(blocked)))

    def test_done_requires_evidence_qualified_for_that_task(self):
        state = state_fixture()
        state["evidence"]["evidence-a"]["task_completion"] = "SUPPORT_ONLY"
        self.assertTrue(
            any("qualified for its exit oracle" in error for error in self.validate(state))
        )

    def test_execution_state_cannot_promote_product_acceptance(self):
        state = state_fixture()
        state["acceptance_statuses_changed"] = True
        self.assertTrue(
            any("must not promote product" in error for error in self.validate(state))
        )

    def test_serializes_shared_mutation_and_allows_one_disjoint_pure_lane(self):
        state = state_fixture()
        base = dict(state["tasks"][0])
        state["tasks"] = [
            {**base, "work_id": "OPS-TASK-0001", "state": "ACTIVE"},
            {
                **base,
                "work_id": "OPS-TASK-0002",
                "state": "ACTIVE",
                "owner_groups": ["board-writer"],
            },
        ]
        self.assertTrue(
            any("More than one shared-contract" in error for error in self.validate(state))
        )
        state["tasks"][1].update(lane="independent_pure", owner_groups=["docs-only"])
        self.assertEqual(self.validate(state), [])
        state["tasks"][1]["owner_groups"] = ["identity"]
        self.assertTrue(
            any("overlaps the mutation owner" in error for error in self.validate(state))
        )

    def test_p0_identity_task_precedes_ready_feature(self):
        tasks = [
            {
                "work_id": "OPS-TASK-0008",
                "state": "READY",
                "priority": "P2",
                "lane": "mutation",
                "owner_groups": ["new-feature"],
            },
            {
                "work_id": "OPS-TASK-0005",
                "state": "READY",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["identity"],
            },
        ]
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0005")

    def test_dependency_keeps_shared_cset_after_identity_closure(self):
        tasks = [
            {
                "work_id": "OPS-TASK-0005",
                "state": "READY",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["identity"],
            },
            {
                "work_id": "OPS-TASK-0006",
                "state": "READY",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["shared-cset"],
                "depends_on": ["OPS-TASK-0005"],
            },
        ]
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0005")
        tasks[0]["state"] = "DONE"
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0006")

    def test_waiting_native_task_releases_lane_but_independent_owner_must_be_disjoint(self):
        tasks = [
            {
                "work_id": "OPS-TASK-0001",
                "state": "WAIT_NATIVE",
                "lane": "mutation",
                "owner_groups": ["identity"],
            },
            {
                "work_id": "OPS-TASK-0002",
                "state": "READY",
                "priority": "P1",
                "lane": "independent_pure",
                "owner_groups": ["docs"],
            },
        ]
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0002")
        tasks[1]["owner_groups"] = ["identity"]
        self.assertIsNone(next_ready_task(tasks))

    def test_identity_impact_requires_adversarial_l0_l1_l2_and_release_l3(self):
        plan = impact_plan("identity-ownership-comparator", release_candidate=True)
        self.assertTrue(any("adversarial" in item for item in plan["required_before_close"]["L0"]))
        self.assertTrue(plan["required_before_close"]["L1"])
        self.assertTrue(plan["required_before_close"]["L2"])
        self.assertTrue(plan["additional_release_gates"])

    def test_units_accuracy_impact_selects_catalog_regression_units(self):
        catalog = tomllib.loads(
            (ROOT / "tools/catalog/implementation.toml").read_text(encoding="utf-8")
        )
        expected = catalog["execution"]["allegro"]["native_regression_units"]
        plan = impact_plan("units-accuracy", release_candidate=True)
        self.assertEqual(plan["native_regression_units"], expected)
        self.assertEqual(len(plan["native_regression_units"]), 4)
        self.assertEqual(len(set(plan["native_regression_units"])), 4)
        self.assertTrue(plan["required_before_close"]["L1"])
        self.assertTrue(plan["required_before_close"]["L2"])
        self.assertEqual(impact_plan("documentation")["native_regression_units"], [])

    def test_docs_impact_does_not_launch_native_gate_and_unknown_fails_closed(self):
        plan = impact_plan("documentation", release_candidate=True)
        self.assertFalse(plan["required_before_close"]["L1"])
        self.assertFalse(plan["required_before_close"]["L2"])
        with self.assertRaises(ValueError):
            impact_plan("unclassified-change")

    def test_every_impact_category_has_l0_and_release_selection(self):
        expected = {
            "documentation",
            "parser-schema",
            "native-reader-writer",
            "identity-ownership-comparator",
            "units-accuracy",
            "max-extension",
            "capture",
            "harness",
        }
        from execution_state import IMPACT_GATES

        self.assertEqual(set(IMPACT_GATES), expected)
        for category in expected:
            plan = impact_plan(category, release_candidate=True)
            self.assertTrue(plan["required_before_close"]["L0"], category)
            self.assertTrue(plan["additional_release_gates"], category)

    def test_checkpoint_is_invalidated_by_revision_change(self):
        checkpoint = {"revision_id": "revision-a"}
        self.assertEqual(checkpoint_status(checkpoint, "revision-a"), "CURRENT")
        self.assertEqual(checkpoint_status(checkpoint, "revision-b"), "STALE")

    def test_evidence_hash_mismatch_is_reported_without_modifying_the_file(self):
        with temporary_directory() as root:
            path = root / "evidence.json"
            path.write_text("original evidence", encoding="utf-8")
            state = state_fixture()
            state["evidence"]["evidence-a"]["path"] = str(path)
            errors = evidence_errors(state)
            self.assertTrue(any("hash mismatch" in error for error in errors))
            self.assertEqual(path.read_text(encoding="utf-8"), "original evidence")

    def test_checkpoint_state_publication_is_atomic_and_roundtrips(self):
        with temporary_directory() as root:
            path = root / "state.json"
            state = state_fixture()
            atomic_write_state(path, state)
            self.assertEqual(__import__("json").loads(path.read_text(encoding="utf-8")), state)
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_state_resolution_precedence_and_legacy_fallback(self):
        explicit = Path("explicit-state.json")
        control = Path.cwd() / "control-state.json"
        legacy = Path("legacy-state.json")
        self.assertEqual(
            resolve_state_path(
                explicit,
                environ={"PLAINEDA_OPS_STATE": str(control)},
                legacy_path=legacy,
            ),
            (explicit.absolute(), "explicit"),
        )
        self.assertEqual(
            resolve_state_path(
                None,
                environ={"PLAINEDA_OPS_STATE": str(control)},
                legacy_path=legacy,
            ),
            (control.absolute(), "control"),
        )
        self.assertEqual(
            resolve_state_path(None, environ={}, legacy_path=legacy),
            (legacy.absolute(), "legacy"),
        )
        with self.assertRaisesRegex(ValueError, "configured but empty"):
            resolve_state_path(None, environ={"PLAINEDA_OPS_STATE": " "}, legacy_path=legacy)
        with self.assertRaisesRegex(ValueError, "must be an absolute path"):
            resolve_state_path(
                None, environ={"PLAINEDA_OPS_STATE": "control/state.json"}, legacy_path=legacy
            )

    def test_all_state_commands_use_configured_control_and_explicit_override(self):
        with temporary_directory() as root:
            control_dir = root / "control"
            legacy_dir = root / "legacy"
            control_dir.mkdir()
            legacy_dir.mkdir()
            control = control_dir / "state.json"
            legacy = legacy_dir / "state.json"
            atomic_write_state(control, runnable_state_fixture(control_dir))
            atomic_write_state(legacy, runnable_state_fixture(legacy_dir))

            code, control_report = run_state_command(
                ["validate"], {"PLAINEDA_OPS_STATE": str(control)}
            )
            self.assertEqual(code, 2, control_report)
            self.assertEqual(control_report["queue"], "VALID")
            self.assertEqual(control_report["state_path"], str(control.absolute()))
            self.assertEqual(control_report["state_source"], "control")

            code, next_report = run_state_command(
                ["next"], {"PLAINEDA_OPS_STATE": str(control)}
            )
            self.assertEqual(code, 0, next_report)
            self.assertEqual(next_report["state_path"], str(control.absolute()))
            self.assertEqual(next_report["task"]["work_id"], "OPS-TASK-READY")

            code, explicit_report = run_state_command(
                ["validate", "--state", str(legacy)], {"PLAINEDA_OPS_STATE": str(control)}
            )
            self.assertEqual(code, 2, explicit_report)
            self.assertEqual(explicit_report["state_path"], str(legacy.absolute()))
            self.assertEqual(explicit_report["state_source"], "explicit")

            legacy_before = sha256_file(legacy)
            code, write_report = run_state_command(
                [
                    "checkpoint",
                    "--active-work-id",
                    "OPS-TASK-ACTIVE",
                    "--next-command",
                    "fixture next",
                    "--reason",
                    "verify the configured write destination",
                ],
                {"PLAINEDA_OPS_STATE": str(control)},
            )
            self.assertEqual(code, 0, write_report)
            self.assertEqual(write_report["state_path"], str(control.absolute()))
            self.assertEqual(write_report["state_source"], "control")
            self.assertEqual(sha256_file(legacy), legacy_before)
            saved = json.loads(control.read_text(encoding="utf-8"))
            self.assertEqual(saved["checkpoint"]["next_command"], "fixture next")
            self.assertEqual(
                saved["checkpoint"]["next_step_reason"],
                "verify the configured write destination",
            )

    def test_configured_missing_or_invalid_control_fails_without_legacy_fallback(self):
        with temporary_directory() as root:
            legacy_dir = root / "legacy"
            legacy_dir.mkdir()
            legacy = legacy_dir / "state.json"
            atomic_write_state(legacy, runnable_state_fixture(legacy_dir))
            legacy_before = sha256_file(legacy)

            missing = root / "missing-control.json"
            code, missing_report = run_state_command(
                ["validate"], {"PLAINEDA_OPS_STATE": str(missing)}
            )
            self.assertEqual(code, 1)
            self.assertEqual(missing_report["state_path"], str(missing.absolute()))
            self.assertIn("no fallback", missing_report["errors"][0])
            self.assertFalse(missing.exists())

            invalid = root / "invalid-control.json"
            invalid.write_text("{not json", encoding="utf-8")
            code, invalid_report = run_state_command(
                ["next"], {"PLAINEDA_OPS_STATE": str(invalid)}
            )
            self.assertEqual(code, 1)
            self.assertEqual(invalid_report["state_path"], str(invalid.absolute()))
            self.assertIn("cannot be read or parsed", invalid_report["errors"][0])

            invalid_state = root / "invalid-state.json"
            invalid_state.write_text(json.dumps({"schema": "wrong"}), encoding="utf-8")
            code, semantic_report = run_state_command(
                ["validate"], {"PLAINEDA_OPS_STATE": str(invalid_state)}
            )
            self.assertEqual(code, 1)
            self.assertEqual(semantic_report["state_path"], str(invalid_state.absolute()))
            self.assertIn("authority object", semantic_report["errors"][0])
            self.assertEqual(sha256_file(legacy), legacy_before)

    def test_unconfigured_fallback_reads_legacy(self):
        with temporary_directory() as root:
            legacy_dir = root / "legacy"
            legacy_dir.mkdir()
            legacy = legacy_dir / "state.json"
            atomic_write_state(legacy, runnable_state_fixture(legacy_dir))
            with patch.object(execution_state, "LEGACY_STATE_PATH", legacy):
                code, report = run_state_command(["next"])
            self.assertEqual(code, 0, report)
            self.assertEqual(report["state_source"], "legacy")
            self.assertEqual(report["state_path"], str(legacy.absolute()))

    def test_missing_unconfigured_legacy_state_does_not_create_checkout_state(self):
        with temporary_directory() as root:
            absent_legacy = root / "checkout" / ".plaineda" / "ops-execution-state.json"
            with patch.object(execution_state, "LEGACY_STATE_PATH", absent_legacy):
                code, report = run_state_command(["next"])
            self.assertEqual(code, 1)
            self.assertEqual(report["state_source"], "legacy")
            self.assertEqual(report["state_path"], str(absent_legacy.absolute()))
            self.assertFalse(absent_legacy.parent.exists())


if __name__ == "__main__":
    unittest.main()
