"""Detached selections retain strict preflight and immutable review inputs."""

import contextlib
import io
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import execution_state
import implementation_evidence as evidence
import repo

from plaineda.core.document import dumps, freeze, table
from tests.support import temporary_directory
from tests.tooling import test_implementation_evidence as fixtures


class CatalogReviewSelectionTests(unittest.TestCase):
    def test_selected_roles_complete_and_linked_artifact_failures_preserve_inputs(self):
        fixture = fixtures.ImplementationEvidenceTests()
        with temporary_directory() as root:
            row = fixture._promoted_row(root)
            state, ledger, head = fixture._control_context(root, row)
            for role in evidence.PROOF_ROLES:
                del row["proofs"][role][0]["control_evidence_id"]
            bindings = {row["id"]: "EVID-CONTROL-ROLE-REVIEW"}
            before = deepcopy((row, bindings))
            source = (root / "tests/native/test_gate_demo.py").read_bytes()
            catalog = {"areas": [{"id": "board", "path": "tests/native"}], "verification": [row]}
            completed = subprocess.CompletedProcess([], 0, stdout=source, stderr=b"")

            catalog_path = root / "tools/catalog/implementation.toml"
            catalog_path.parent.mkdir(parents=True)
            catalog_path.write_text(dumps(table(freeze(catalog))), encoding="utf-8")

            def review(selected, *, strict=True):
                with (
                    patch.object(evidence, "_current_product_head", return_value=(head, None)),
                    patch.object(evidence.subprocess, "run", return_value=completed),
                ):
                    if not strict:
                        return [], evidence.audit(
                            [row], {"board"}, root, control_state=state, review_bindings=selected
                        )
                    return repo._catalog_validation(
                        root, control_state=state, review=True, review_bindings=selected
                    )

            errors, result = review(bindings)
            self.assertEqual(errors, [])
            self.assertEqual(result.complete, (row["id"],))
            self.assertEqual(review(bindings, strict=False), (errors, result))
            _, absent = review(None)
            self.assertEqual(absent.complete, ())
            self.assertIn("binding", absent.gaps[0])
            _, empty = review({})
            self.assertEqual(empty, absent)
            linked = state.parent / "records/native-test.log"
            content = linked.read_bytes()
            for missing in (True, False):
                with self.subTest(missing=missing):
                    try:
                        if missing:
                            linked.unlink()
                        else:
                            linked.write_bytes(content + b"modified")
                        errors, result = review(bindings)
                        self.assertEqual(result.complete, ())
                        self.assertEqual(result.failed, (row["id"],))
                        self.assertTrue(
                            any(("missing" if missing else "hash") in e for e in errors)
                        )
                    finally:
                        linked.write_bytes(content)
            self.assertEqual(review(bindings)[1].complete, (row["id"],))
            self.assertEqual((row, bindings), before)
            self.assertEqual(state.read_bytes(), ledger)
            self.assertEqual(
                catalog_path.read_text(encoding="utf-8"), dumps(table(freeze(catalog)))
            )

    def test_invalid_and_conflicting_selections_fail_without_mutation(self):
        fixture = fixtures.ImplementationEvidenceTests()
        with temporary_directory() as root:
            row = fixture._promoted_row(root)
            for selected in (
                [],
                {"unknown": "review"},
                {row["id"]: ""},
                {row["id"]: 1},
                {row["id"]: "different"},
            ):
                with self.subTest(selected=selected):
                    before = deepcopy((row, selected))
                    report = evidence.audit([row], {"board"}, root, review_bindings=selected)
                    self.assertTrue(report.errors)
                    self.assertEqual(report.complete, ())
                    self.assertEqual((row, selected), before)
            selected = {row["id"]: "EVID-CONTROL-ROLE-REVIEW"}
            self.assertEqual(
                evidence.audit([row], {"board"}, root),
                evidence.audit([row], {"board"}, root, review_bindings=selected),
            )

    def test_external_toml_requires_exact_capture_and_mapping(self):
        with temporary_directory() as root:
            path = root / "reviews.toml"
            prefix = 'captured_at = "' + "a" * 40 + '"\n'
            for content in (
                '[reviews]\na="review"',
                prefix + "[reviews]\na=1",
                prefix + "extra=true\n[reviews]",
                'captured_at="invalid"\n[reviews]',
            ):
                with self.subTest(content=content):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "Review bindings"):
                        repo._load_review_bindings(path)
            path.write_text(prefix + '[reviews]\na="review"', encoding="utf-8")
            self.assertEqual(repo._load_review_bindings(path), {"a": "review"})
            with self.assertRaisesRegex(ValueError, "explicit external review"):
                repo._catalog_validation(root, review_bindings={})

    def test_mapping_cannot_bypass_strict_preflight(self):
        selection = Path("absent-reviews.toml")
        with self.assertRaisesRegex(RuntimeError, "requires --verify-control-evidence"):
            repo.check(review_bindings=selection)
        state = ROOT / "absent/ops-execution-state.json"
        for source, report, message in (
            ("legacy", {}, "requires PLAINEDA_OPS_STATE"),
            ("control", {"queue": "INVALID"}, "OPS is not valid"),
            ("control", {"queue": "VALID", "checkpoint": "STALE"}, "checkpoint is not CURRENT"),
        ):
            with (
                self.subTest(source=source, report=report),
                patch.object(execution_state, "resolve_state_path", return_value=(state, source)),
                patch.object(
                    execution_state, "_load_and_validate_state", return_value=({}, report)
                ),
                patch.object(repo, "_load_review_bindings") as load,
                patch.object(repo, "_catalog_validation") as validate,
                self.assertRaisesRegex(RuntimeError, message),
            ):
                repo.check(
                    verify_control_evidence=True,
                    require_capability_evidence=True,
                    review_bindings=selection,
                )
            load.assert_not_called()
            validate.assert_not_called()

    def test_cli_preserves_both_switches_and_explicit_path(self):
        with (
            patch.object(
                sys,
                "argv",
                [
                    "repo.py",
                    "check",
                    "--verify-control-evidence",
                    "--require-capability-evidence",
                    "--review-bindings",
                    "external.toml",
                ],
            ),
            patch.object(repo, "check") as check,
        ):
            self.assertEqual(repo.main(), 0)
        check.assert_called_once_with(
            verify_control_evidence=True,
            require_capability_evidence=True,
            review_bindings=Path("external.toml"),
        )

    def test_valid_preflight_forwards_loaded_mapping_after_checkpoint(self):
        state = ROOT / "external/ops-execution-state.json"
        events = []

        def preflight(*args, **kwargs):
            events.append("preflight")
            self.assertTrue(kwargs["verify_evidence_hashes"])
            return {}, {"queue": "VALID", "checkpoint": "CURRENT"}

        def load(path):
            events.append("selection")
            return {"capability": "review"}

        def validate(**kwargs):
            events.append("catalog")
            self.assertEqual(
                kwargs,
                dict(control_state=state, review=True, review_bindings={"capability": "review"}),
            )
            raise RuntimeError("bounded catalog boundary")

        with (
            patch.object(execution_state, "resolve_state_path", return_value=(state, "control")),
            patch.object(execution_state, "_load_and_validate_state", side_effect=preflight),
            patch.object(repo, "_load_review_bindings", side_effect=load),
            patch.object(repo, "_catalog_validation", side_effect=validate),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(RuntimeError, "bounded catalog boundary"),
        ):
            repo.check(
                verify_control_evidence=True,
                require_capability_evidence=True,
                review_bindings=Path("external.toml"),
            )
        self.assertEqual(events, ["preflight", "selection", "catalog"])
