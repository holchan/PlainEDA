"""A broad capability status cannot replace explicit source and native evidence roles."""

import hashlib
import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from generate_reference import rendered_outputs
from implementation_evidence import DIMENSIONS, PROOF_ROLES, audit, check

from tests.support import temporary_directory


class ImplementationEvidenceTests(unittest.TestCase):
    def _promoted_row(self, root: Path, identity: str = "board-demo") -> dict:
        relative = "tests/native/test_gate_demo.py"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "class GateCases:\n"
            "    def test_positive(self): pass\n"
            "    def test_negative(self): pass\n"
            "    def test_reopen(self): pass\n"
            "    def test_regression(self): pass\n",
            encoding="utf-8",
        )
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        test_ids = {
            role: f"tests.native.test_gate_demo.GateCases.test_{role}"
            for role in ("positive", "negative", "reopen", "regression")
        }
        profile = "Allegro 25.1 S010"
        row = {
            "id": identity,
            "area": "board",
            "scope": "One exact profile and native owner slice",
            "tests": list(test_ids.values()),
            **dict.fromkeys(DIMENSIONS, "verified"),
            "profile": profile,
            "proofs": {
                "capability": identity,
                "area": "board",
                "profile": profile,
                **{
                    role: [
                        {
                            "capability": identity,
                            "area": "board",
                            "profile": profile,
                            "test_id": test_ids[role],
                            "test_file": relative,
                            "sha256": digest,
                        }
                    ]
                    for role in PROOF_ROLES
                },
            },
        }
        return row

    def test_closed_dimensions_reject_missing_unknown_and_duplicate_records(self):
        valid = {
            "id": "fixture",
            "area": "board",
            "scope": "One exact case",
            "tests": ["tests.native.test_gate.GateTests.test_positive"],
            **dict.fromkeys(DIMENSIONS, "verified"),
        }
        self.assertEqual(check([valid], {"board"}), [])
        for change in ("missing", "extra", "state", "area", "tests", "duplicate"):
            with self.subTest(change=change):
                row = deepcopy(valid)
                rows = [row]
                if change == "missing":
                    row.pop("causal_edit")
                elif change == "extra":
                    row["overall_pass"] = True
                elif change == "state":
                    row["native_build"] = "probably"
                elif change == "area":
                    row["area"] = "unknown"
                elif change == "tests":
                    row["tests"] = []
                else:
                    rows.append(row)
                self.assertNotEqual(check(rows, {"board"}), [])

    def test_complete_promoted_evidence_is_bound_to_profile_area_and_test_hashes(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            result = audit([row], {"board"}, root)
            self.assertEqual(result.errors, ())
            self.assertEqual(result.gaps, ())
            self.assertEqual(result.promoted, ("board-demo",))
            self.assertEqual(result.complete, ("board-demo",))

    def test_each_missing_proof_role_is_reported_without_lexical_inference(self):
        with temporary_directory() as root:
            for role in PROOF_ROLES:
                with self.subTest(role=role):
                    row = self._promoted_row(root)
                    row["proofs"].pop(role)
                    if role == "negative":
                        row["tests"].append("tests.native.test_gate_demo.GateCases.test_reject_unknown")
                    result = audit([row], {"board"}, root)
                    self.assertEqual(result.errors, ())
                    self.assertTrue(any(f"missing {role}" in gap for gap in result.gaps))
                    self.assertEqual(result.complete, ())

    def test_missing_profile_native_observation_or_reopen_is_a_gap(self):
        with temporary_directory() as root:
            for field, value in (
                ("profile", None),
                ("native_read", "characterized"),
                ("fresh_reopen", "not-run"),
            ):
                with self.subTest(field=field):
                    row = self._promoted_row(root)
                    if value is None:
                        row.pop(field)
                        row["proofs"]["profile"] = None
                        for role in PROOF_ROLES:
                            for reference in row["proofs"][role]:
                                reference["profile"] = None
                    else:
                        row[field] = value
                    result = audit([row], {"board"}, root)
                    self.assertTrue(result.gaps)
                    self.assertEqual(result.complete, ())

    def test_bad_hash_missing_file_and_dangling_test_reference_fail_closed(self):
        with temporary_directory() as root:
            bad_hash = self._promoted_row(root)
            bad_hash["proofs"]["positive"][0]["sha256"] = "0" * 64
            result = audit([bad_hash], {"board"}, root)
            self.assertTrue(any("hash mismatch" in error for error in result.errors))

            missing_file = self._promoted_row(root)
            missing_file["proofs"]["positive"][0]["test_file"] = (
                "tests/native/missing.py"
            )
            result = audit([missing_file], {"board"}, root)
            self.assertTrue(any("missing or escapes" in error for error in result.errors))

            dangling_test = self._promoted_row(root)
            missing_test_id = "tests.native.test_gate_demo.GateCases.test_absent"
            dangling_test["proofs"]["positive"][0]["test_id"] = missing_test_id
            dangling_test["tests"].append(missing_test_id)
            result = audit([dangling_test], {"board"}, root)
            self.assertTrue(any("does not resolve" in error for error in result.errors))

    def test_wrong_capability_area_or_profile_is_rejected(self):
        with temporary_directory() as root:
            mutations = (
                ("capability", lambda row: row["proofs"].update(capability="other")),
                (
                    "reference capability",
                    lambda row: row["proofs"]["positive"][0].update(capability="other"),
                ),
                (
                    "area",
                    lambda row: row["proofs"]["positive"][0].update(area="footprint"),
                ),
                (
                    "profile",
                    lambda row: row["proofs"]["reopen"][0].update(profile="other profile"),
                ),
            )
            for name, mutate in mutations:
                with self.subTest(binding=name):
                    row = self._promoted_row(root)
                    mutate(row)
                    result = audit([row], {"board"}, root)
                    self.assertTrue(result.errors)
                    self.assertEqual(result.complete, ())

    def test_one_test_cannot_claim_both_positive_and_negative_roles(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            row["proofs"]["negative"][0]["test_id"] = row["proofs"]["positive"][0][
                "test_id"
            ]
            result = audit([row], {"board"}, root)
            self.assertTrue(any("cannot stand in for both" in error for error in result.errors))
            self.assertEqual(result.complete, ())

    def test_invalid_promoted_record_is_not_counted_complete(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            row["area"] = "unknown"
            result = audit([row], {"board"}, root)
            self.assertTrue(
                any("Unknown capability evidence area" in error for error in result.errors)
            )
            self.assertEqual(result.complete, ())

    def test_unpromoted_capability_is_not_inferred_as_supported(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            row["native_build"] = "refused"
            row["fresh_reopen"] = "characterized"
            row.pop("profile")
            row.pop("proofs")
            before = deepcopy(row)
            result = audit([row], {"board"}, root)
            self.assertEqual(result.errors, ())
            self.assertEqual(result.gaps, ())
            self.assertEqual(result.promoted, ())
            self.assertEqual(result.complete, ())
            self.assertEqual(row, before)

    def test_audit_is_repeatable_and_does_not_mutate_registry_rows(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            before = deepcopy(row)
            first = audit([row], {"board"}, root)
            second = audit([row], {"board"}, root)
            self.assertEqual(first, second)
            self.assertEqual(row, before)

    def test_generated_inventory_keeps_characterization_and_corpus_gaps_visible(self):
        page = rendered_outputs()["../developer/implementation-status.adoc"]
        self.assertIn("Capability evidence", page)
        self.assertIn("refused: native build", page)
        self.assertIn("characterized: native read", page)
        self.assertIn("not-run: corpus", page)
