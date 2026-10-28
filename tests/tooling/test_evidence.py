"""Evidence verification must survive relocation and reject incomplete records."""

import hashlib
import json
import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import evidence

from tests.support import temporary_directory


def fixture(root):
    root.mkdir()
    shutil.copyfile(ROOT / "tools/evidence.py", root / "verify.py")
    (root / "report.adoc").write_text("= Retained evidence\n", encoding="utf8")
    (root / "result.log").write_text("final result\n", encoding="utf8")
    for directory in ("first", "second"):
        (root / directory).mkdir()
        (root / directory / "source.toml").write_text("value = 1\n", encoding="utf8")
    manifest = {
        "schema": evidence.SCHEMA,
        "starting_generation": "a" * 64,
        "ending_generation": "b" * 64,
        "profile": "test-profile",
        "runtime": {"version": "fixture"},
        "cases": [
            {
                "id": "final",
                "classification": "gate-pass",
                "test_ids": ["test_final"],
                "evidence": ["result.log"],
            },
            {
                "id": "investigation",
                "classification": "investigation-fail",
                "test_ids": ["old_probe"],
                "evidence": ["result.log"],
            },
        ],
        "fixed_points": [{"first": "first", "second": "second"}],
        "judges": [],
        "hashes_sha256": "0" * 64,
    }
    seal(root, manifest)
    return manifest


def seal(root, manifest):
    hashes = {
        k: v for k, v in evidence.files(root).items() if k not in {"hashes.json", "manifest.json"}
    }
    raw = json.dumps(hashes, sort_keys=True).encode()
    (root / "hashes.json").write_bytes(raw)
    manifest["hashes_sha256"] = hashlib.sha256(raw).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf8")


class EvidenceTests(unittest.TestCase):
    def test_failed_junit_cannot_be_classified_as_a_passing_gate(self):
        with temporary_directory() as root:
            bundle = root / "bundle"
            manifest = fixture(bundle)
            (bundle / "junit").mkdir()
            report = bundle / "junit/result.xml"
            manifest["cases"][0]["evidence"].append("junit/result.xml")
            report.write_text(
                '<testsuite failures="1" errors="0"><testcase name="test_final"/></testsuite>',
                encoding="utf8",
            )
            seal(bundle, manifest)
            with self.assertRaisesRegex(ValueError, "failed JUnit"):
                evidence.verify(bundle)
            report.write_text(
                '<testsuite failures="0" errors="0"><testcase name="wrong_test"/></testsuite>',
                encoding="utf8",
            )
            seal(bundle, manifest)
            with self.assertRaisesRegex(ValueError, "test IDs"):
                evidence.verify(bundle)

    def test_relocation_and_failure_classification(self):
        with temporary_directory() as root:
            original, relocated = root / "original", root / "relocated with spaces"
            fixture(original)
            original.rename(relocated)
            result = evidence.verify(relocated)
            self.assertEqual(result["cases"]["gate-pass"], 1)
            self.assertEqual(result["cases"]["investigation-fail"], 1)
            self.assertEqual(result["fixed_points"], 1)

    def test_missing_changed_and_unexpected_files_refuse(self):
        for mode in ("missing", "changed", "extra"):
            with self.subTest(mode=mode), temporary_directory() as root:
                bundle = root / "bundle"
                fixture(bundle)
                if mode == "missing":
                    (bundle / "result.log").unlink()
                elif mode == "changed":
                    (bundle / "result.log").write_text("other\n", encoding="utf8")
                else:
                    (bundle / "unlisted.log").write_text("extra\n", encoding="utf8")
                with self.assertRaises(ValueError):
                    evidence.verify(bundle)

    def test_schema_case_identity_classification_and_reference_refuse(self):
        for mode in ("schema", "duplicate", "classification", "reference", "empty"):
            with self.subTest(mode=mode), temporary_directory() as root:
                bundle = root / "bundle"
                manifest = fixture(bundle)
                if mode == "schema":
                    manifest["unexpected"] = True
                elif mode == "duplicate":
                    manifest["cases"].append(manifest["cases"][0])
                elif mode == "classification":
                    manifest["cases"][0]["classification"] = "passed-somehow"
                elif mode == "reference":
                    manifest["cases"][0]["evidence"] = ["absent.log"]
                else:
                    manifest["cases"][0]["test_ids"] = []
                seal(bundle, manifest)
                with self.assertRaises(ValueError):
                    evidence.verify(bundle)

    def test_hash_ledger_and_source_fixed_point_are_independent_checks(self):
        with temporary_directory() as root:
            bundle = root / "bundle"
            manifest = fixture(bundle)
            (bundle / "second/source.toml").write_text("value = 2\n", encoding="utf8")
            seal(bundle, manifest)
            with self.assertRaisesRegex(ValueError, "fixed-point"):
                evidence.verify(bundle)
            (bundle / "hashes.json").write_text("{}", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "ledger changed"):
                evidence.verify(bundle)

    def test_host_absolute_traversal_and_duplicate_json_keys_refuse(self):
        with temporary_directory() as root:
            for value in ("/abs", "C:/abs", "../up", "a/../b", "a\\b", "a//b", ""):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    evidence.member(root, value)
            file = root / "duplicate.json"
            file.write_text('{"a": 1, "a": 2}', encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Duplicate JSON"):
                evidence.document(file)

    def test_board_judge_reexecutes_bound_comparator_after_relocation(self):
        with temporary_directory() as root:
            bundle = root / "bundle"
            manifest = fixture(bundle)
            shutil.copytree(
                ROOT / "src/plaineda",
                bundle / "source/plaineda",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            raw = (
                '("plaineda/allegro-observation/1" ("root" "root") '
                '("type" "LAYOUT" "BOARD") '
                '("object" "root" ("objType" "design") nil) '
                '("selected" nil) ("complete" t))'
            )
            (bundle / "left.sexp").write_text(raw, encoding="utf8")
            (bundle / "right.sexp").write_text(raw, encoding="utf8")
            manifest["judges"] = [
                {
                    "kind": "board-audit",
                    "source": "source",
                    "left": "left.sexp",
                    "right": "right.sexp",
                    "equal": True,
                }
            ]
            seal(bundle, manifest)
            relocated = root / "other location"
            bundle.rename(relocated)
            self.assertEqual(evidence.verify(relocated)["judges"], 1)
            (relocated / "right.sexp").write_text(
                raw.replace('"design") nil', '"design") (("FIXED" t))'), encoding="utf8"
            )
            seal(relocated, manifest)
            import subprocess

            with self.assertRaises(subprocess.CalledProcessError):
                evidence.verify(relocated)
            manifest["judges"][0]["equal"] = False
            seal(relocated, manifest)
            self.assertEqual(evidence.verify(relocated)["judges"], 1)
