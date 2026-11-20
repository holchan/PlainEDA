"""The Board Constraints transport inventory is complete and fail-closed."""

from __future__ import annotations

import csv
import unittest
from pathlib import Path

from plaineda.board import model

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "docs/modules/ROOT/attachments/developer/board-constraints-transport.tsv"
FAMILIES = {"physical", "spacing", "same-net", "electrical"}
VALUE_FIELDS = {
    "minimum_width",
    "maximum_width",
    "minimum_spacing",
    "minimum_line_to_pad",
    "maximum_length",
    "minimum_length",
    "maximum_delay",
    "relative_delay",
    "impedance",
    "vias",
}
STRUCTURES = (
    model.ConstraintSet,
    model.ConstraintDesignValue,
    model.ConstraintAssignment,
    model.Target,
    model.ConstraintOverride,
    model.ConstraintMode,
    model.NetClass,
    model.NetClassMemberships,
    model.NetCSetAssignments,
    model.Region,
    model.RegionClassRule,
    model.ClassTable,
    model.ClassPair,
    model.BoardConstraints,
)
COLUMNS = (
    "ConstraintFamily",
    "source field",
    "native object/owner",
    "transport TCFX|DCFX|PRM|direct API|unsupported",
    "read route",
    "write route",
    "units",
    "legal target types",
    "inheritance and effective/explicit distinction",
    "defaults",
    "order",
    "save/reopen",
    "negative test",
    "evidence",
)


class BoardConstraintsMatrixTests(unittest.TestCase):
    def test_every_value_field_has_one_explicit_gate_per_family(self):
        with MATRIX.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            self.assertEqual(tuple(reader.fieldnames or ()), COLUMNS)
            rows = list(reader)

        value_rows = [row for row in rows if row["source field"].startswith("ConstraintValues.")]
        expected = {
            (family, f"ConstraintValues.{field}") for family in FAMILIES for field in VALUE_FIELDS
        }
        actual = [(row["ConstraintFamily"], row["source field"]) for row in value_rows]
        self.assertEqual(set(actual), expected)
        self.assertEqual(len(actual), len(expected))

    def test_all_constraint_structure_fields_have_a_classified_gate(self):
        with MATRIX.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))

        actual = [
            row["source field"]
            for row in rows
            if not row["source field"].startswith("ConstraintValues.")
        ]
        expected = {
            f"{owner.__name__}.{field}" for owner in STRUCTURES for field in owner.__annotations__
        }
        self.assertEqual(set(actual), expected)
        self.assertEqual(len(actual), len(expected))

    def test_promoted_board_constraint_fields_have_native_evidence(self):
        with MATRIX.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))

        self.assertEqual(len(rows), 92)
        promoted = {
            "BoardConstraints.csets",
            "BoardConstraints.modes",
            "BoardConstraints.net_classes",
            "NetClass.name",
            "NetClass.domain",
            "NetClass.cset",
            "NetClassMemberships.physical",
            "NetClassMemberships.spacing",
            "NetClassMemberships.electrical",
            "NetCSetAssignments.physical",
            "NetCSetAssignments.spacing",
            "NetCSetAssignments.same_net",
            "NetCSetAssignments.electrical",
            "ClassPair.classes",
            "ClassPair.cset",
            "ClassPair.region",
            "BoardConstraints.class_pairs",
            "Region.name",
            "Region.shapes",
            "Region.class_rules",
            "RegionClassRule.domain",
            "RegionClassRule.class_name",
            "RegionClassRule.cset",
        }
        support_only = {
            ("physical", "ConstraintValues.minimum_width"): (
                ("EVID-OPS-0179-REL1-017-BUNDLE",),
                "tests.native.test_board_net_local_min_width_override."
                "NativeBoardNetLocalMinWidthOverrideTests."
                "test_min_line_width_presence_is_independent_of_inherited_equal_value",
            ),
            ("physical", "ConstraintValues.maximum_width"): (
                ("EVID-OPS-0179-BOARD-MAX-LINE-WIDTH-ROUNDTRIP-1CFBE922",),
                "tests.native.test_board_net_local_min_width_override."
                "NativeBoardNetLocalMinWidthOverrideTests."
                "test_maximum_width_typed_source_build_reopen_extract_source_only_generation_two",
            ),
            ("collection", "BoardConstraints.overrides"): (
                (
                    "EVID-OPS-0179-REL1-017-BUNDLE",
                    "EVID-OPS-0179-BOARD-MAX-LINE-WIDTH-ROUNDTRIP-1CFBE922",
                ),
                None,
            ),
        }
        for row in rows:
            with self.subTest(source_field=row["source field"], family=row["ConstraintFamily"]):
                self.assertTrue(all(row[column].strip() for column in COLUMNS))
                if row["source field"] in promoted:
                    self.assertEqual(
                        row["transport TCFX|DCFX|PRM|direct API|unsupported"], "direct API"
                    )
                    native_test = (
                        "tests/native/test_board_regions.py"
                        if row["source field"].startswith("Region")
                        else "tests.native.test_board_electrical_netclass"
                        if row["source field"]
                        in {
                            "NetClass.domain",
                            "NetClass.cset",
                            "NetClassMemberships.electrical",
                        }
                        else "tests/native/test_board_classclass.py"
                        if row["source field"]
                        in {
                            "ClassPair.classes",
                            "ClassPair.cset",
                            "ClassPair.region",
                            "BoardConstraints.class_pairs",
                        }
                        else "tests/native/test_board_constraints.py"
                    )
                    self.assertIn(native_test, row["evidence"])
                elif (row["ConstraintFamily"], row["source field"]) in support_only:
                    evidence_ids, test_reference = support_only[
                        (row["ConstraintFamily"], row["source field"])
                    ]
                    self.assertEqual(
                        row["transport TCFX|DCFX|PRM|direct API|unsupported"], "direct API"
                    )
                    if test_reference is not None:
                        self.assertIn(test_reference, row["evidence"])
                    if len(evidence_ids) == 1:
                        self.assertIn("SUPPORT_ONLY; no V1 PASS", row["evidence"])
                    else:
                        self.assertIn(
                            "do not qualify unrelated override fields or V1 acceptance",
                            row["evidence"],
                        )
                    for evidence_id in evidence_ids:
                        self.assertIn(evidence_id, row["evidence"])
                else:
                    self.assertEqual(
                        row["transport TCFX|DCFX|PRM|direct API|unsupported"], "unsupported"
                    )
                    self.assertIn("No Board native", row["evidence"])


if __name__ == "__main__":
    unittest.main()
