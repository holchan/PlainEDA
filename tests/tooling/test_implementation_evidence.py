"""A broad status cannot replace explicit source, native and assurance coverage."""

import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from generate_reference import rendered_outputs
from implementation_evidence import DIMENSIONS, check


class ImplementationEvidenceTests(unittest.TestCase):
    def test_closed_dimensions_reject_missing_unknown_and_duplicate_records(self):
        valid = {
            "id": "fixture",
            "area": "board",
            "scope": "One exact case",
            "tests": ["tests.native.fixture.test_case"],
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

    def test_generated_inventory_keeps_characterization_and_corpus_gaps_visible(self):
        page = rendered_outputs()["../developer/implementation-status.adoc"]
        self.assertIn("Capability evidence", page)
        self.assertIn("refused: native build", page)
        self.assertIn("characterized: native read", page)
        self.assertIn("not-run: corpus", page)
