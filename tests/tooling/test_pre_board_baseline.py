"""Frozen evidence distinguishes historical integrity from a current-tree match."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

from pre_board_baseline import ALGORITHM, fingerprint, source_files, validate

from plaineda.core.document import dumps, freeze, table
from tests.support import temporary_directory


class PreBoardBaselineTests(unittest.TestCase):
    def fixture(self, root):
        source = root / "src/example.py"
        source.parent.mkdir(parents=True)
        source.write_text("value = 1\n", encoding="utf-8")
        catalog = root / "tools/catalog"
        catalog.mkdir(parents=True)
        files = source_files(root)
        digest = fingerprint(files)
        (catalog / "pre_board_source.json").write_text(
            json.dumps(
                {
                    "schema": "plaineda/source-manifest/1",
                    "algorithm": ALGORITHM,
                    "files": files,
                    "sha256": digest,
                }
            ),
            encoding="utf-8",
        )
        baseline = {
            "schema": "plaineda/pre-board-baseline/1",
            "state": "frozen",
            "source_tree": digest,
            "plaineda_version": "test",
            "date": "2026-10-18",
            "python": {"version": "test", "optimized_tests": True},
            "quality": {
                name: "PASS"
                for name in (
                    "repo_check",
                    "unit",
                    "unit_optimized",
                    "tooling",
                    "ruff",
                    "pyright",
                    "installed_smoke",
                )
            },
        }
        baseline["quality"].update(unit_count=2, unit_optimized_count=2, tooling_count=1)
        for name in ("allegro", "capture_symbol", "capture_schematic", "max"):
            baseline[name] = {
                "source_tree": digest,
                "runtime": "test",
                "cases": 1,
                "pass": 1,
                "refused": 0,
                "regression": 0,
                "environment": 0,
                "corpus_manifest": "a" * 64,
            }
        self.write(root, baseline)
        return baseline

    def write(self, root, baseline):
        (root / "tools/catalog/pre_board_baseline.toml").write_text(
            dumps(table(freeze(baseline))), encoding="utf-8"
        )

    def test_identity_tampering_and_current_tree_changes_are_detected(self):
        with temporary_directory() as root:
            baseline = self.fixture(root)
            validate(root, current_tree=True)
            (root / "src/example.py").write_text("value = 2\n", encoding="utf-8")
            validate(root)  # The historical artifact remains internally consistent.
            with self.assertRaisesRegex(ValueError, "Current source tree"):
                validate(root, current_tree=True)
            baseline["source_tree"] = "b" * 64
            self.write(root, baseline)
            with self.assertRaisesRegex(ValueError, "identity differ"):
                validate(root)

    def test_regressions_incomplete_totals_and_private_paths_refuse_a_freeze(self):
        with temporary_directory() as root:
            baseline = self.fixture(root)
            for field, value in (
                ("regression", 1),
                ("cases", 2),
                ("runtime", "C:/private/product"),
            ):
                original = baseline["allegro"][field]
                baseline["allegro"][field] = value
                self.write(root, baseline)
                with self.assertRaises(ValueError):
                    validate(root)
                baseline["allegro"][field] = original

    def test_published_repository_baseline_has_integrity(self):
        artifact = ROOT / "tools/catalog/pre_board_baseline.toml"
        if artifact.exists():
            validate(ROOT)
        else:
            self.assertFalse(
                (ROOT / "tools/catalog/pre_board_source.json").exists(),
                "Do not publish an orphaned final source manifest.",
            )
