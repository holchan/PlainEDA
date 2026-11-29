"""The Board Technology transport inventory stays complete and typed."""

from __future__ import annotations

import csv
import unittest
from dataclasses import fields
from pathlib import Path

from plaineda.board import model

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "docs/modules/ROOT/attachments/developer/board-technology-transport.tsv"
OWNERS = (
    model.Layer,
    model.Material,
    model.Stackup,
    model.Zone,
    model.BoardTechnology,
    model.ShapePolicy,
    model.DynamicFilletPolicy,
    model.SmoothSettings,
)
CLASSIFICATIONS = {
    "supported exact",
    "supported canonicalized",
    "conditional",
    "derived",
    "readable but unsupported",
    "not applicable",
}
COLUMNS = (
    "schema_version",
    "source_field",
    "semantic_owner",
    "native_entry_object_parameter",
    "native_factory_default",
    "units_accuracy",
    "representation",
    "public_read_route",
    "public_write_route",
    "setter_order",
    "persistence",
    "dependency",
    "native observation",
    "comparator_location",
    "negative",
    "gate_decision",
)
SCHEMA_VERSION = "plaineda/board-technology-transport/1"


class BoardTechnologyMatrixTests(unittest.TestCase):
    def test_inventory_covers_each_typed_field_once_with_a_complete_row(self):
        with MATRIX.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            self.assertEqual(tuple(reader.fieldnames or ()), COLUMNS)
            rows = list(reader)

        expected = {f"{owner.__name__}.{field.name}" for owner in OWNERS for field in fields(owner)}
        actual = [row["source_field"] for row in rows]
        self.assertEqual(set(actual), expected)
        self.assertEqual(len(actual), len(expected), "Each model field must have exactly one row.")
        for row in rows:
            with self.subTest(source_field=row["source_field"]):
                self.assertEqual(row["schema_version"], SCHEMA_VERSION)
                self.assertIn(row["gate_decision"], CLASSIFICATIONS)
                self.assertTrue(all(row[column].strip() for column in COLUMNS))


if __name__ == "__main__":
    unittest.main()
