"""The Board Constraints transport inventory is complete and fail-closed."""

from __future__ import annotations

import csv
import re
import unittest
from decimal import Decimal as D
from pathlib import Path

from plaineda.board import model, source
from plaineda.core.document import Table, loads, sequence, table
from plaineda.native.allegro.board.port import preflight
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "docs/modules/ROOT/attachments/developer/board-constraints-transport.tsv"
PAGE = ROOT / "docs/modules/ROOT/pages/developer/board-constraints-matrix.adoc"
EXAMPLE = ROOT / "docs/examples/board/generic-csets"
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
    "limitation",
)


class BoardConstraintsMatrixTests(unittest.TestCase):
    def test_documented_physical_sources_match_example_and_pass_preflight(self):
        page = PAGE.read_text(encoding="utf-8")
        blocks = re.findall(r"\[source,toml\]\n----\n(.*?)\n----", page, re.DOTALL)
        self.assertEqual(len(blocks), 2)
        with temporary_directory() as root:
            (root / "board.toml").write_text(
                (EXAMPLE / "board.toml").read_text(encoding="utf-8"), encoding="utf-8"
            )
            sections = root / "board.sources"
            sections.mkdir()
            for section, block in zip(("constraints", "logical"), blocks, strict=True):
                example = loads(
                    (EXAMPLE / "board.sources" / f"{section}.toml").read_text(encoding="utf-8")
                )
                excerpt = loads(block)
                for key, values in excerpt.entries:
                    originals = sequence(example.require(key))
                    for value in sequence(values):
                        original = next(
                            item
                            for item in originals
                            if table(item).require("name") == table(value).require("name")
                        )
                        for field, authored in table(value).entries:
                            observed = table(original).require(field)
                            if isinstance(authored, Table):
                                for name, selection in authored.entries:
                                    self.assertEqual(table(observed).require(name), selection)
                            else:
                                self.assertEqual(observed, authored)
                (sections / f"{section}.toml").write_text(
                    f'schema = "plaineda/board-{section}/1"\n\n{block}\n', encoding="utf-8"
                )
            value = source.load(root / "board.toml").value
            preflight(value)
            self.assertEqual(value.logical.nets[0].csets.physical, "POWER")
            self.assertEqual(value.logical.nets[0].classes.physical, "POWER_RAILS")
            self.assertEqual(value.constraints.net_classes[0].cset, "CLASS_POWER")
            self.assertEqual(
                {cset.name: cset.rules[0].value for cset in value.constraints.csets},
                {"POWER": D("0.20"), "CLASS_POWER": D("0.30")},
            )

    def test_reference_links_resolve_to_guide_example_and_attachment(self):
        page = PAGE.read_text(encoding="utf-8")
        for target in re.findall(r"xref:([^\[]+)\[", page):
            path, _, anchor = target.partition("#")
            linked_page = ROOT / "docs/modules/ROOT/pages" / path
            self.assertTrue(linked_page.is_file(), target)
            if anchor == "_class_class_relations":
                guide = linked_page.read_text(encoding="utf-8")
                self.assertIn("=== Class-Class relations", guide)
                self.assertIn("docs/examples/board/generic-csets/", guide)
        self.assertIn("xref:domains/board.adoc[", page)
        self.assertIn("xref:domains/board.adoc#_class_class_relations[", page)
        self.assertIn("docs/examples/board/generic-csets/board.toml", page)
        self.assertIn("link:{attachmentsdir}/developer/" + MATRIX.name + "[", page)

    def test_typed_assignment_rows_distinguish_source_support_from_native_transport(self):
        with MATRIX.open(encoding="utf-8", newline="") as stream:
            rows = {row["source field"]: row for row in csv.DictReader(stream, delimiter="\t")}
        for field in (
            "BoardConstraints.assignments",
            "ConstraintAssignment.set",
            "ConstraintAssignment.target",
            "ConstraintAssignment.family",
        ):
            with self.subTest(field=field):
                row = rows[field]
                self.assertIn("constraints.assignments", row["native object/owner"])
                self.assertIn("constraints.sets", row["native object/owner"])
                self.assertIn("source", row["read route"])
                self.assertIn("source", row["write route"])
                self.assertIn("no supported native", row["read route"])
                self.assertIn("no supported native", row["write route"])
                self.assertIn("logical.nets[].csets", row["limitation"])
                self.assertIn("BOARD_CSET_NET_OWNER_REQUIRED", row["limitation"])
                self.assertEqual(
                    row["transport TCFX|DCFX|PRM|direct API|unsupported"], "unsupported"
                )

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

    def test_supported_board_constraint_fields_name_their_owner_and_limit(self):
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
        supported = {
            ("physical", "ConstraintValues.minimum_width"),
            ("physical", "ConstraintValues.maximum_width"),
            ("collection", "BoardConstraints.overrides"),
        }
        for row in rows:
            with self.subTest(source_field=row["source field"], family=row["ConstraintFamily"]):
                self.assertTrue(all(row[column].strip() for column in COLUMNS))
                is_supported = row["source field"] in promoted or (
                    row["ConstraintFamily"], row["source field"]
                ) in supported
                if is_supported:
                    self.assertEqual(
                        row["transport TCFX|DCFX|PRM|direct API|unsupported"], "direct API"
                    )
                    self.assertTrue(row["native object/owner"].strip())
                    self.assertTrue(row["read route"].strip())
                    self.assertTrue(row["write route"].strip())
                    self.assertTrue(row["save/reopen"].strip())
                    self.assertTrue(row["limitation"].strip())
                else:
                    self.assertEqual(
                        row["transport TCFX|DCFX|PRM|direct API|unsupported"], "unsupported"
                    )
                    self.assertTrue(row["limitation"].strip())

    def test_minimum_width_is_owned_and_observed_on_each_named_net(self):
        with MATRIX.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        row = next(
            row
            for row in rows
            if row["ConstraintFamily"] == "physical"
            and row["source field"] == "ConstraintValues.minimum_width"
        )
        self.assertIn("MIN_LINE_WIDTH", row["native object/owner"])
        self.assertIn("named Net", row["read route"])
        self.assertIn("each exact named Net", row["write route"])
        self.assertIn("Physical NetClass", row["legal target types"])
        self.assertIn("0.2 mm", row["save/reopen"])
        self.assertIn("equal to inherited", row["save/reopen"])
        self.assertIn("Higher-cardinality", row["limitation"])


if __name__ == "__main__":
    unittest.main()
