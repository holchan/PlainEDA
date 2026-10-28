"""The OPS queue keeps task lifecycle, evidence, and acceptance state separate."""

import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from execution_state import (  # noqa: E402
    atomic_write_state,
    checkpoint_status,
    evidence_errors,
    impact_plan,
    next_ready_task,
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


if __name__ == "__main__":
    unittest.main()
