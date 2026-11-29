"""Local catalog validation stays independent of external review selections."""

import subprocess
import sys
import tomllib
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import implementation_evidence
import repo

from tests.support import temporary_directory
from tests.tooling import test_implementation_evidence as fixtures


class CatalogLocalBindingsTests(unittest.TestCase):
    def test_checkout_keeps_local_roles_and_all_capability_states(self):
        catalog = tomllib.loads((ROOT / "tools/catalog/implementation.toml").read_text())
        rows = catalog["verification"]
        references = [
            reference
            for row in rows
            for role in implementation_evidence.PROOF_ROLES
            for reference in row.get("proofs", {}).get(role, [])
        ]
        self.assertEqual(len(rows), 35)
        self.assertEqual(len(references), 32)
        self.assertEqual(len({ref["test_file"] for ref in references}), 18)
        self.assertTrue(all("control_evidence_id" not in ref for ref in references))
        self.assertTrue(all(row["corpus"] == "not-run" for row in rows))
        areas = {area["id"] for area in catalog["areas"]}
        with patch.object(
            implementation_evidence, "_load_control_context", side_effect=AssertionError
        ):
            local = implementation_evidence.audit_local(rows, areas, ROOT)
        self.assertEqual(local.errors, ())
        self.assertEqual((local.gaps, local.complete, local.failed), ((), (), ()))
        self.assertEqual(len(local.promoted), 31)
        historical = implementation_evidence.audit(rows, areas, ROOT)
        self.assertEqual(len(historical.gaps), 31)
        self.assertEqual((historical.complete, historical.failed), ((), ()))

    def test_local_validation_preserves_snapshots_and_refuses_broken_roles(self):
        fixture = fixtures.ImplementationEvidenceTests()
        with temporary_directory() as root:
            row = fixture._promoted_row(root)
            for role in implementation_evidence.PROOF_ROLES:
                del row["proofs"][role][0]["control_evidence_id"]
            before = deepcopy(row)
            self.assertEqual(implementation_evidence.audit_local([row], {"board"}, root).errors, ())
            self.assertEqual(row, before)
            mutations = (
                ("hash", lambda ref: ref.update(sha256="0" * 64)),
                ("missing", lambda ref: ref.update(test_file="tests/native/absent.py")),
                (
                    "does not resolve",
                    lambda ref: ref.update(
                        test_id=row["tests"][-1].replace("wrong_role", "absent")
                    ),
                ),
                ("does not match", lambda ref: ref.update(profile="other")),
                ("both", lambda ref: ref.update(test_id=row["proofs"]["negative"][0]["test_id"])),
            )
            for diagnostic, mutate in mutations:
                with self.subTest(diagnostic=diagnostic):
                    changed = deepcopy(row)
                    mutate(changed["proofs"]["positive"][0])
                    if diagnostic == "does not resolve":
                        changed["tests"].append(changed["proofs"]["positive"][0]["test_id"])
                    result = implementation_evidence.audit_local([changed], {"board"}, root)
                    self.assertTrue(any(diagnostic in error for error in result.errors), result)
            path = root / row["proofs"]["positive"][0]["test_file"]
            path.write_bytes(path.read_bytes().replace(b"test_positive", b"test_renamed"))
            result = implementation_evidence.audit_local([row], {"board"}, root)
            self.assertTrue(any("does not resolve" in error for error in result.errors))
            self.assertEqual(row, before)

    def test_catalog_path_checks_use_local_validation_and_keep_path_refusals(self):
        with patch.object(implementation_evidence, "audit", side_effect=AssertionError):
            self.assertEqual(repo.check_catalog(ROOT), [])
        with temporary_directory() as root:
            path = root / "tools/catalog/implementation.toml"
            path.parent.mkdir(parents=True)
            path.write_text('verification = []\n[[areas]]\nid = "missing"\npath = "src/absent"\n')
            self.assertTrue(
                any("Missing implementation location" in e for e in repo.check_catalog(root))
            )

    def test_explicit_report_retains_historical_review_path(self):
        report = repo.capability_evidence_report(ROOT)
        self.assertEqual(len(report.gaps), 31)
        self.assertEqual(report.complete, ())

    def test_strict_preflight_still_requires_binding_queue_and_checkpoint(self):
        import execution_state

        state = ROOT / ".plaineda/catalog-review/absent/control/ops-execution-state.json"
        with self.assertRaisesRegex(RuntimeError, "requires --verify-control-evidence"):
            repo.check(require_capability_evidence=True)
        with (
            patch.object(execution_state, "resolve_state_path", return_value=(state, "legacy")),
            self.assertRaisesRegex(RuntimeError, "requires PLAINEDA_OPS_STATE"),
        ):
            repo.check(verify_control_evidence=True)
        for report, message in (
            ({"queue": "INVALID", "errors": ["fixture refusal"]}, "OPS is not valid"),
            ({"queue": "VALID", "checkpoint": "STALE"}, "checkpoint is not CURRENT"),
        ):
            with (
                self.subTest(report=report),
                patch.object(
                    execution_state, "resolve_state_path", return_value=(state, "control")
                ),
                patch.object(
                    execution_state, "_load_and_validate_state", return_value=({}, report)
                ),
                self.assertRaisesRegex(RuntimeError, message),
            ):
                repo.check(verify_control_evidence=True)

    def test_local_checker_imports_without_external_modules(self):
        script = """
import importlib.abc
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'tools'))
class BlockExternal(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname in {'implementation_evidence', 'execution_state'}:
            raise ImportError('external reviewer unavailable')
sys.meta_path.insert(0, BlockExternal())
import repo
if repo.check_catalog():
    raise RuntimeError('local catalog failed')
if {'implementation_evidence', 'execution_state'} & set(sys.modules):
    raise RuntimeError('external module imported')
"""
        result = subprocess.run(
            [sys.executable, "-B", *(["-O"] if sys.flags.optimize else []), "-c", script],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_shared_checker_classifies_errors_without_proofs(self):
        fixture = fixtures.ImplementationEvidenceTests()
        with temporary_directory() as root:
            row = fixture._promoted_row(root)
            del row["proofs"]
            row["profile"] = ""
            local = implementation_evidence.audit_local([row], {"board"}, root)
            reviewed = implementation_evidence.audit([row], {"board"}, root)
            self.assertEqual(local.errors, reviewed.errors)
            self.assertEqual(local.failed, (row["id"],))
            self.assertEqual(reviewed.failed, local.failed)
