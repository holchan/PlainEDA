"""A broad capability status cannot replace explicit source and native evidence roles."""

import hashlib
import json
import sys
import unittest
import zipfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import implementation_evidence
from generate_reference import rendered_outputs
from implementation_evidence import DIMENSIONS, PROOF_ROLES, audit, check

from tests.support import directory_junction, temporary_directory


class ImplementationEvidenceTests(unittest.TestCase):
    def test_symbol_hash_ignores_checkout_line_endings_but_detects_content_changes(self):
        lf = b"class Owner:\n    def build(self):\n        return 'same'\n"
        crlf = lf.replace(b"\n", b"\r\n")
        hash_lf = implementation_evidence._symbol_sha256(lf, "Owner.build")
        hash_crlf = implementation_evidence._symbol_sha256(crlf, "Owner.build")
        changed = crlf.replace(b"same", b"other")

        self.assertIsNotNone(hash_lf)
        self.assertEqual(hash_lf, hash_crlf)
        self.assertNotEqual(
            hash_crlf,
            implementation_evidence._symbol_sha256(changed, "Owner.build"),
        )

    def test_control_state_rejects_linked_ancestor_before_resolution(self):
        with temporary_directory() as root:
            real = root / "real"
            control = real / "control"
            control.mkdir(parents=True)
            state = control / "ops-execution-state.json"
            original = json.dumps(
                {"schema": "plaineda/ops-execution-state/1", "evidence": {}, "tasks": []}
            ).encode()
            state.write_bytes(original)
            direct, error = implementation_evidence._load_control_context(state)
            self.assertIsNone(error)
            self.assertIsNotNone(direct)
            alias = root / "alias"
            try:
                directory_junction(alias, real)
            except OSError as exc:
                self.skipTest(f"Creating a directory link is unavailable: {exc}")
            try:
                context, error = implementation_evidence._load_control_context(
                    alias / "control" / state.name
                )
                self.assertIsNone(context)
                self.assertIn("symlink or junction", error or "")
                self.assertEqual(state.read_bytes(), original)
            finally:
                alias.rmdir()

    def _promoted_row(self, root: Path, identity: str = "board-demo") -> dict:
        relative = "tests/native/test_gate_demo.py"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "class GateCases:\n"
            "    def test_positive(self): pass\n"
            "    def test_negative(self): pass\n"
            "    def test_reopen(self): pass\n"
            "    def test_regression(self): pass\n"
            "    def test_wrong_role(self): pass\n",
            encoding="utf-8",
        )
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        test_ids = {
            role: f"tests.native.test_gate_demo.GateCases.test_{role}"
            for role in ("positive", "negative", "reopen", "regression")
        }
        profile = "Allegro 25.1-2025 S010"
        row = {
            "id": identity,
            "area": "board",
            "scope": "One exact profile and native owner slice",
            "tests": [*test_ids.values(), "tests.native.test_gate_demo.GateCases.test_wrong_role"],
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
                            "control_evidence_id": "EVID-CONTROL-ROLE-REVIEW",
                        }
                    ]
                    for role in PROOF_ROLES
                },
            },
        }
        return row

    def _control_context(self, root: Path, row: dict) -> tuple[Path, bytes, str]:
        """Build an isolated OPS/Vault fixture with real file hashes and role attestations."""
        product_file = root / "tests/native/test_gate_demo.py"
        product_head = "pilot-product-head"
        native_code_revision = "a" * 40
        digest = hashlib.sha256(product_file.read_bytes()).hexdigest()
        profile = row["profile"]
        control = root / "engineering" / "control"
        records = control / "records"
        records.mkdir(parents=True, exist_ok=True)
        profile_member = "native/profile/runtime.sexp"
        profile_bytes = (
            f'("plaineda/allegro-runtime/1" "{profile.removeprefix("Allegro ")}")'.encode()
        )
        bundle_tmp = root / "proofs.zip"
        test_member = "product/tests/native/test_gate_demo.py"
        with zipfile.ZipFile(bundle_tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(test_member, product_file.read_bytes())
            archive.writestr(profile_member, profile_bytes)
        bundle_hash = hashlib.sha256(bundle_tmp.read_bytes()).hexdigest()
        bundle_path = control / "vault" / "sha256" / bundle_hash[:2] / f"{bundle_hash}.blob"
        bundle_path.parent.mkdir(parents=True)
        bundle_path.write_bytes(bundle_tmp.read_bytes())
        native_revision = "native-product-head"
        test_run = records / "native-test.log"
        native_test_ids = [
            row["proofs"][role][0]["test_id"] for role in ("positive", "reopen", "regression")
        ]
        test_run.write_text(
            "3 passed; unittest reported Ran 3 tests and OK.\n"
            "Tests: " + "; ".join(native_test_ids) + "\n",
            encoding="utf-8",
        )
        negative_run = records / "negative-test.log"
        negative_run.write_text(
            row["proofs"]["negative"][0]["test_id"] + "\nRan 1 test in 0.01s\n\nOK\n",
            encoding="utf-8",
        )
        native_report_path = records / "native-report.json"
        native_report_path.write_text(
            json.dumps(
                {
                    "task": "OPS-TASK-0142",
                    "product_head": native_revision,
                    "native_release": "25.1",
                    "limits": ["Allegro 25.1 S010 only"],
                }
            ),
            encoding="utf-8",
        )
        product_revision_path = records / "product-revision.json"
        product_revision_path.write_text(
            json.dumps(
                {
                    "product_head": native_revision,
                    "native_test_code_revision": native_code_revision,
                    "native_characterization_baseline": native_revision,
                }
            ),
            encoding="utf-8",
        )
        manifest_path = records / "bundle-manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema": "plaineda/task-evidence-bundle/1",
                    "work_id": "OPS-TASK-0142",
                    "product_revision": native_revision,
                    "native_code_revision": native_code_revision,
                    "bundle_sha256": bundle_hash,
                    "files": [
                        {"path": test_member, "sha256": digest},
                        {
                            "path": profile_member,
                            "sha256": hashlib.sha256(profile_bytes).hexdigest(),
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        ids = {
            "bundle_evidence_id": "EVID-NATIVE-BUNDLE",
            "manifest_evidence_id": "EVID-BUNDLE-MANIFEST",
            "product_revision_evidence_id": "EVID-PRODUCT-REVISION",
            "native_report_evidence_id": "EVID-NATIVE-CHARACTERIZATION",
            "native_test_evidence_id": "EVID-NATIVE-TEST-RUN",
        }
        evidence_paths = {
            ids["bundle_evidence_id"]: ("NATIVE_VERIFICATION_BUNDLE", bundle_path, native_revision),
            ids["manifest_evidence_id"]: (
                "VERIFICATION_ARTIFACT_MANIFEST",
                manifest_path,
                native_revision,
            ),
            ids["product_revision_evidence_id"]: (
                "PRODUCT_REVISION_MANIFEST",
                product_revision_path,
                native_revision,
            ),
            ids["native_report_evidence_id"]: (
                "NATIVE_CHARACTERIZATION",
                native_report_path,
                native_revision,
            ),
            ids["native_test_evidence_id"]: (
                "NATIVE_PUBLIC_BUILD_EXTRACT_GEN2_RESULT",
                test_run,
                native_code_revision,
            ),
            "EVID-NEGATIVE-TEST-RUN": ("FOCUSED_UNIT_TEST_RUN", negative_run, product_head),
        }
        artifacts = {
            **ids,
            "test_member": test_member,
            "profile_member": profile_member,
        }
        proof_rows = {}
        for role in PROOF_ROLES:
            proof = row["proofs"][role][0]
            proof_rows[role] = {
                "test_id": proof["test_id"],
                "test_file": proof["test_file"],
                "sha256": proof["sha256"],
                "evidence_context": "source_preflight" if role == "negative" else "native",
                "reviewed_behavior": (
                    f"Reviewed {role} behavior in the exact test body and its assertions."
                ),
                "evidence_ids": ["EVID-NEGATIVE-TEST-RUN"]
                if role == "negative"
                else list(ids.values()),
                **({} if role == "negative" else {"artifacts": artifacts}),
            }
        review = {
            "schema": "plaineda/capability-role-review/1",
            "work_id": "OPS-TASK-0142",
            "product_revision": product_head,
            "native_code_revision": native_code_revision,
            "capability": row["id"],
            "area": row["area"],
            "profile": profile,
            "applicability_paths": [{"path": "tests/native/test_gate_demo.py", "sha256": digest}],
            "proofs": proof_rows,
        }
        review_path = records / "capability-role-review.json"
        review_path.write_text(json.dumps(review, sort_keys=True), encoding="utf-8")
        review_id = "EVID-CONTROL-ROLE-REVIEW"
        evidence = {}
        for evidence_id, (kind, path, revision) in evidence_paths.items():
            evidence[evidence_id] = {
                "kind": kind,
                "path": str(path),
                "revision_id": revision,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "supports_work_ids": ["OPS-TASK-0142"],
            }
        evidence[review_id] = {
            "kind": "CAPABILITY_ROLE_REVIEW",
            "path": str(review_path),
            "revision_id": product_head,
            "sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
            "supports_work_ids": ["OPS-TASK-0142"],
        }
        state_path = control / "ops-execution-state.json"
        state_path.write_text(
            json.dumps(
                {
                    "schema": "plaineda/ops-execution-state/1",
                    "tasks": [{"work_id": "OPS-TASK-0142", "state": "ACTIVE"}],
                    "evidence": evidence,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        return state_path, state_path.read_bytes(), product_head

    def _audit_with_control(self, row: dict, root: Path, control_state: Path, product_head: str):
        source = (root / "tests/native/test_gate_demo.py").read_bytes()

        def fake_git_show(args, **kwargs):
            self.assertIn("show", args)
            return type("Completed", (), {"stdout": source, "stderr": b"", "returncode": 0})()

        with patch.object(implementation_evidence.subprocess, "run", side_effect=fake_git_show):
            return audit(
                [row],
                {"board"},
                root,
                control_state=control_state,
                product_revision=product_head,
            )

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
            control_state, _, product_head = self._control_context(root, row)
            result = self._audit_with_control(row, root, control_state, product_head)
            self.assertEqual(result.errors, ())
            self.assertEqual(result.gaps, ())
            self.assertEqual(result.promoted, ("board-demo",))
            self.assertEqual(result.complete, ("board-demo",))

    def test_native_result_accepts_three_exact_native_role_tests(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            control_state, _, product_head = self._control_context(root, row)
            result = self._audit_with_control(row, root, control_state, product_head)
            self.assertEqual(result.errors, ())
            self.assertEqual(result.complete, ("board-demo",))

    def test_native_result_accepts_pytest_summary_and_rejects_nonzero_exit(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            control_state, _, product_head = self._control_context(root, row)
            control = json.loads(control_state.read_text(encoding="utf-8"))
            native_record = control["evidence"]["EVID-NATIVE-TEST-RUN"]
            native_path = Path(native_record["path"])
            native_ids = [
                row["proofs"][role][0]["test_id"] for role in ("positive", "reopen", "regression")
            ]
            native_path.write_text(
                "pytest reported 3 passed; exit code 0.\nTests: " + "; ".join(native_ids) + "\n",
                encoding="utf-8",
            )
            native_record["sha256"] = hashlib.sha256(native_path.read_bytes()).hexdigest()
            control_state.write_text(json.dumps(control, sort_keys=True), encoding="utf-8")
            result = self._audit_with_control(row, root, control_state, product_head)
            self.assertEqual(result.errors, ())
            self.assertEqual(result.complete, ("board-demo",))

            native_path.write_text(
                "pytest reported 3 passed; exit code 1.\nTests: " + "; ".join(native_ids) + "\n",
                encoding="utf-8",
            )
            control["evidence"]["EVID-NATIVE-TEST-RUN"]["sha256"] = hashlib.sha256(
                native_path.read_bytes()
            ).hexdigest()
            control_state.write_text(json.dumps(control, sort_keys=True), encoding="utf-8")
            result = self._audit_with_control(row, root, control_state, product_head)
            self.assertEqual(result.complete, ())
            self.assertTrue(
                any("lacks a structured passing result" in error for error in result.errors)
            )

    def test_native_result_rejects_unrelated_or_inconsistent_test_ids(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            control_state, _, product_head = self._control_context(root, row)
            control = json.loads(control_state.read_text(encoding="utf-8"))
            native_record = control["evidence"]["EVID-NATIVE-TEST-RUN"]
            native_path = Path(native_record["path"])
            wrong_ids = [
                row["proofs"]["reopen"][0]["test_id"],
                row["proofs"]["regression"][0]["test_id"],
                "tests.native.test_gate_demo.GateCases.test_wrong_role",
            ]
            native_path.write_text(
                "4 passed; unittest reported Ran 4 tests and OK.\n"
                "Tests: " + "; ".join(wrong_ids) + "\n",
                encoding="utf-8",
            )
            native_record["sha256"] = hashlib.sha256(native_path.read_bytes()).hexdigest()
            control_state.write_text(json.dumps(control, sort_keys=True), encoding="utf-8")
            result = self._audit_with_control(row, root, control_state, product_head)
            self.assertTrue(any("test count does not match" in error for error in result.errors))
            self.assertTrue(
                any(
                    "does not list the referenced Product test ID" in error
                    for error in result.errors
                )
            )
            self.assertEqual(result.complete, ())

    def test_each_missing_proof_role_is_reported_without_lexical_inference(self):
        with temporary_directory() as root:
            for role in PROOF_ROLES:
                with self.subTest(role=role):
                    row = self._promoted_row(root)
                    row["proofs"].pop(role)
                    if role == "negative":
                        row["tests"].append(
                            "tests.native.test_gate_demo.GateCases.test_reject_unknown"
                        )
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
            missing_file["proofs"]["positive"][0]["test_file"] = "tests/native/missing.py"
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
            row["proofs"]["negative"][0]["test_id"] = row["proofs"]["positive"][0]["test_id"]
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
            control_state, control_before, product_head = self._control_context(root, row)
            before = deepcopy(row)
            first = self._audit_with_control(row, root, control_state, product_head)
            second = self._audit_with_control(row, root, control_state, product_head)
            self.assertEqual(first, second)
            self.assertEqual(row, before)
            self.assertEqual(control_state.read_bytes(), control_before)

    def test_external_review_rejects_a_valid_reference_under_the_wrong_role(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            control_state, _, product_head = self._control_context(root, row)
            wrong = row["proofs"]["negative"][0]
            wrong["test_id"] = "tests.native.test_gate_demo.GateCases.test_wrong_role"
            result = self._audit_with_control(row, root, control_state, product_head)
            self.assertTrue(any("negative Product reference" in error for error in result.errors))
            self.assertEqual(result.complete, ())

    def test_external_review_reports_absence_as_gap_and_tampering_as_failure(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            control_state, _, product_head = self._control_context(root, row)
            no_context = audit([row], {"board"}, root)
            self.assertTrue(
                any("explicit Control state not supplied" in gap for gap in no_context.gaps)
            )
            evidence = json.loads(control_state.read_text(encoding="utf-8"))["evidence"]
            bundle = Path(evidence["EVID-NATIVE-BUNDLE"]["path"])
            bundle.write_bytes(bundle.read_bytes() + b"tamper")
            tampered = self._audit_with_control(row, root, control_state, product_head)
            self.assertTrue(any("hash mismatch" in error for error in tampered.errors))
            self.assertEqual(tampered.complete, ())

    def test_external_review_rejects_incompatible_profile_and_dangling_id(self):
        with temporary_directory() as root:
            row = self._promoted_row(root)
            control_state, _, product_head = self._control_context(root, row)
            control = json.loads(control_state.read_text(encoding="utf-8"))
            record = control["evidence"]["EVID-CONTROL-ROLE-REVIEW"]
            review_path = Path(record["path"])
            review = json.loads(review_path.read_text(encoding="utf-8"))
            review["profile"] = "Allegro 24.1"
            review_path.write_text(json.dumps(review, sort_keys=True), encoding="utf-8")
            record["sha256"] = hashlib.sha256(review_path.read_bytes()).hexdigest()
            control_state.write_text(json.dumps(control, sort_keys=True), encoding="utf-8")
            incompatible = self._audit_with_control(row, root, control_state, product_head)
            self.assertTrue(any("review profile" in error for error in incompatible.errors))
            self.assertEqual(incompatible.complete, ())

        with temporary_directory() as root:
            row = self._promoted_row(root)
            control_state, _, product_head = self._control_context(root, row)
            control = json.loads(control_state.read_text(encoding="utf-8"))
            control["evidence"].pop("EVID-CONTROL-ROLE-REVIEW")
            control_state.write_text(json.dumps(control, sort_keys=True), encoding="utf-8")
            dangling = self._audit_with_control(row, root, control_state, product_head)
            self.assertTrue(
                any("dangling Control evidence ID" in error for error in dangling.errors)
            )
            self.assertEqual(dangling.complete, ())

    def test_generated_inventory_keeps_characterization_and_corpus_gaps_visible(self):
        page = rendered_outputs()["../developer/implementation-status.adoc"]
        self.assertIn("Capability evidence", page)
        self.assertIn("refused: native build", page)
        self.assertIn("characterized: native read", page)
        self.assertIn("not-run: corpus", page)
