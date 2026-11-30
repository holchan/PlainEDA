"""CSet owner lookup uses validated keys without repeating rule normalization."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board import source, validation
from plaineda.cli import main
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load, sequence, table
from tests.support import temporary_directory

EXAMPLE = Path(__file__).resolve().parents[2] / "docs/examples/board/generic-csets"
CONSTRAINTS = "board.sources/constraints.toml"


def reverse_definitions(path):
    text = path.read_text(encoding="utf-8")
    prefix, _, definitions = text.partition("[[csets]]")
    definitions, separator, remainder = definitions.partition("[[net_classes]]")
    blocks = definitions.split("[[csets]]")
    path.write_text(
        prefix + "".join("[[csets]]" + block for block in reversed(blocks)) + separator + remainder,
        encoding="utf-8",
    )


def invoke(arguments):
    output = io.StringIO()
    with redirect_stdout(output):
        code = main([*arguments, "--json"])
    return code, json.loads(output.getvalue())


def owner_board():
    return replace(
        source.from_data(source.blank()),
        logical=m.BoardLogical(
            (
                m.Net(
                    "SIGNAL",
                    csets=m.NetCSetAssignments(physical="DIRECT"),
                    classes=m.NetClassMemberships(physical="PHYSICAL", spacing="SPACING"),
                ),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "SHARED",
                    "physical",
                    (ConstraintRule("width_min", D("0.2")),),
                    (CSetLayerGroup(("BOTTOM", "TOP"), (ConstraintRule("width_min", D("0.3")),)),),
                ),
                CSet("SHARED", "same_net", (ConstraintRule("shape_shape", D("0.4")),)),
                CSet("DIRECT", "physical", (ConstraintRule("width_min", D("0.5")),)),
            ),
            net_classes=(
                m.NetClass("PHYSICAL", m.NetClassDomain.PHYSICAL, "SHARED"),
                m.NetClass("SPACING", m.NetClassDomain.SPACING, "SHARED"),
                m.NetClass("INHERITED", m.NetClassDomain.PHYSICAL, "DEFAULT"),
            ),
        ),
    )


class BoardConstraintOwnerTests(unittest.TestCase):
    def test_definition_order_is_equivalent_in_public_diff_inspection_and_writer(self):
        expected = (
            ("physical", "CLASS_POWER"),
            ("physical", "POWER"),
            ("same_net", "LOCAL"),
            ("spacing", "CLEARANCE"),
        )
        with temporary_directory() as root:
            first = root / "first" / "board.toml"
            second = root / "second" / "board.toml"
            for path in (first, second):
                shutil.copytree(EXAMPLE, path.parent)
            reverse_definitions(second.parent / CONSTRAINTS)
            before = source.load(first)
            after = source.load(second)
            self.assertEqual(before.semantic_digest, after.semantic_digest)
            for prefix in ([], ["board"]):
                status, result = invoke([*prefix, "diff", str(first), str(second)])
                self.assertEqual(status, 0)
                self.assertTrue(result["equivalent"])
                self.assertEqual(result["changes"], [])
                status, result = invoke([*prefix, "inspect", str(second)])
                self.assertEqual(status, 0)
                self.assertEqual(
                    tuple((row["family"], row["name"]) for row in result["constraints"]["csets"]),
                    expected,
                )
            written = source.write_source(after.value, root / "written" / "board.toml")
            document = load(written.parent / CONSTRAINTS)
            self.assertEqual(
                tuple(
                    (table(row).get("family"), table(row).get("name"))
                    for row in sequence(document.require("csets"))
                ),
                expected,
            )
            standalone = source.section_data("constraints", after.value.constraints)
            self.assertEqual(
                source.canonical_value(standalone),
                table(before.document.require("constraints")),
            )
            self.assertEqual(source.load(written).semantic_digest, before.semantic_digest)

    def test_reordered_rule_edit_and_explicit_zero_remain_public_differences(self):
        with temporary_directory() as root:
            first = root / "first" / "board.toml"
            second = root / "second" / "board.toml"
            for path in (first, second):
                shutil.copytree(EXAMPLE, path.parent)
            constraints = second.parent / CONSTRAINTS
            reverse_definitions(constraints)
            original = constraints.read_text(encoding="utf-8")
            for replacement, field in (
                ("width_min = 0.25", "width_min"),
                ("width_min = 0.2\nwidth_max = 0", "width_max"),
            ):
                with self.subTest(field=field):
                    constraints.write_text(
                        original.replace("width_min = 0.2", replacement), encoding="utf-8"
                    )
                    self.assertNotEqual(
                        source.load(first).semantic_digest, source.load(second).semantic_digest
                    )
                    for prefix in ([], ["board"]):
                        status, result = invoke([*prefix, "diff", str(first), str(second)])
                        self.assertEqual(status, 2)
                        self.assertFalse(result["equivalent"])
                        self.assertEqual(len(result["changes"]), 1)
                        self.assertEqual(
                            result["changes"][0]["path"], f"constraints.csets[1].rules.{field}"
                        )
                    written = source.write_source(
                        source.load(second).value, root / field / "board.toml"
                    )
                    loaded = source.load(written)
                    power = next(c for c in loaded.value.constraints.csets if c.name == "POWER")
                    self.assertTrue(power.locked)
                    self.assertIn(
                        ConstraintRule(field, D("0.25") if field == "width_min" else D(0)),
                        power.rules,
                    )
                    net = next(n for n in loaded.value.logical.nets if n.name == "VCORE")
                    self.assertEqual(net.csets.physical, "POWER")
                    self.assertEqual(loaded.semantic_digest, source.load(second).semantic_digest)

    def test_via_order_and_multiplicity_survive_source_writing_and_affect_diff(self):
        board = source.from_data(source.blank())
        board = replace(
            board,
            constraints=m.BoardConstraints(
                csets=(CSet("VIAS", "physical", (ConstraintRule("vias", ("B", "A", "B")),)),)
            ),
        )
        with temporary_directory() as root:
            first = source.write_source(board, root / "first" / "board.toml")
            loaded = source.load(first)
            self.assertEqual(loaded.value.constraints.csets[0].rules[0].value, ("B", "A", "B"))
            for index, names in enumerate((("B", "B", "A"), ("B", "A"))):
                changed = replace(
                    board,
                    constraints=m.BoardConstraints(
                        csets=(CSet("VIAS", "physical", (ConstraintRule("vias", names),)),)
                    ),
                )
                path = source.write_source(changed, root / str(index) / "board.toml")
                self.assertNotEqual(loaded.semantic_digest, source.load(path).semantic_digest)
                status, result = invoke(["diff", str(first), str(path)])
                self.assertEqual(status, 2)
                self.assertFalse(result["equivalent"])
                self.assertTrue(result["changes"])

    def test_definition_reorder_changes_guarded_bytes_without_changing_digest(self):
        with temporary_directory() as root:
            path = root / "copy" / "board.toml"
            shutil.copytree(EXAMPLE, path.parent)
            loaded = source.load(path)
            reverse_definitions(path.parent / CONSTRAINTS)
            self.assertEqual(loaded.semantic_digest, source.load(path).semantic_digest)
            with self.assertRaises(PlainEDAError) as caught:
                loaded.snapshot.verify()
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_layer_rules_survive_ordering_and_validation_reports_original_row(self):
        board = owner_board()
        with temporary_directory() as root:
            path = source.write_source(board, root / "board.toml")
            loaded = source.load(path).value
            physical = next(
                c for c in loaded.constraints.csets if c.family == "physical" and c.name == "SHARED"
            )
            self.assertEqual(physical.layers[0].names, ("TOP", "BOTTOM"))
            self.assertEqual(physical.layers[0].rules, (ConstraintRule("width_min", D("0.3")),))
            constraints = path.parent / CONSTRAINTS
            reverse_definitions(constraints)
            constraints.write_text(
                constraints.read_text(encoding="utf-8").replace(
                    'name = "DIRECT"', 'name = "direct"'
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as caught:
                source.load(path)
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_CSET_NAME")
            self.assertEqual(caught.exception.diagnostic.location, "csets[2].name")

    def test_each_cset_is_normalized_once_during_validation(self):
        board = owner_board()
        with patch.object(validation, "normalize_cset", wraps=validation.normalize_cset) as call:
            validation.validate(board)
        self.assertEqual(call.call_count, len(board.constraints.csets))

    def test_lookup_preserves_family_and_inherited_default_without_normalization(self):
        board = owner_board()
        with patch.object(validation, "normalize_cset", side_effect=AssertionError("rule lookup")):
            self.assertEqual(
                tuple(
                    validation.net_class_cset_family(board, c)
                    for c in board.constraints.net_classes
                ),
                ("physical", "same_net", None),
            )
        self.assertEqual(board.constraints.csets[0].layers[0].names, ("BOTTOM", "TOP"))
        self.assertEqual(board.logical.nets[0].csets.physical, "DIRECT")

    def test_writer_reload_fixed_point_and_textual_owner_rename(self):
        board = owner_board()
        document = source.data(board)
        self.assertEqual(source.data(source.from_data(document)), document)
        with temporary_directory() as root:
            path = source.write_source(board, root / "first" / "board.toml")
            loaded = source.load(path).value
            second = source.write_source(loaded, root / "second" / "board.toml")
            self.assertEqual(source.data(source.load(second).value), source.data(loaded))
            for relative in (
                "board.toml",
                "board.sources/constraints.toml",
                "board.sources/logical.toml",
            ):
                self.assertEqual(
                    (path.parent / relative).read_bytes(), (second.parent / relative).read_bytes()
                )
            constraints_path = path.parent / "board.sources/constraints.toml"
            text = constraints_path.read_text(encoding="utf-8")
            self.assertNotIn("DEFAULT", text)
            constraints_path.write_text(text.replace('"SHARED"', '"RENAMED"'), encoding="utf-8")
            renamed = source.load(path).value
            self.assertEqual(
                tuple(
                    validation.net_class_cset_family(renamed, c)
                    for c in renamed.constraints.net_classes
                ),
                ("physical", "same_net", None),
            )
            self.assertEqual(renamed.logical.nets[0].csets.physical, "DIRECT")
            constraints_path.write_text(
                text.replace('cset = "SHARED"', 'cset = "MISSING"'), encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError) as caught:
                source.load(path)
            self.assertEqual(
                caught.exception.diagnostic.code, "BOARD_DANGLING_CONSTRAINT_REFERENCE"
            )

    def test_compatible_family_ambiguity_and_missing_names_still_refuse(self):
        board = owner_board()
        for csets, code in (
            (
                (*board.constraints.csets, CSet("SHARED", "spacing")),
                "BOARD_AMBIGUOUS_CONSTRAINT_REFERENCE",
            ),
            (
                tuple(c for c in board.constraints.csets if c.family != "same_net"),
                "BOARD_DANGLING_CONSTRAINT_REFERENCE",
            ),
            ((*board.constraints.csets, board.constraints.csets[0]), "CSET_KEY_CONFLICT"),
        ):
            with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                replace(board, constraints=replace(board.constraints, csets=csets))
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_invalid_rules_and_conflicting_layer_owners_are_still_validated(self):
        board = owner_board()
        cset = board.constraints.csets[0]
        for changed, code in (
            (
                replace(cset, rules=(ConstraintRule("unknown_rule", D("0.2")),)),
                "UNKNOWN_CONSTRAINT_RULE",
            ),
            (
                replace(cset, layers=(*cset.layers, cset.layers[0])),
                "CONSTRAINT_LAYER_CONFLICT",
            ),
        ):
            with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                replace(
                    board,
                    constraints=replace(
                        board.constraints, csets=(changed, *board.constraints.csets[1:])
                    ),
                )
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_electrical_owner_and_domain_mismatch_are_independent_of_physical_rules(self):
        board = owner_board()
        electrical = CSet(
            "SHARED", "electrical", (ConstraintRule("Maximum_Via_Count", 2),), locked=True
        )
        electrical_class = m.NetClass("ELECTRICAL", m.NetClassDomain.ELECTRICAL, "SHARED")
        board = replace(
            board,
            constraints=replace(
                board.constraints,
                csets=(*board.constraints.csets, electrical),
                net_classes=(*board.constraints.net_classes, electrical_class),
            ),
        )
        self.assertEqual(validation.net_class_cset_family(board, electrical_class), "electrical")
        with self.assertRaises(PlainEDAError) as caught:
            replace(
                board,
                logical=m.BoardLogical(
                    (m.Net("SIGNAL", classes=m.NetClassMemberships(physical="ELECTRICAL")),)
                ),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NET_CLASS_DOMAIN_MISMATCH")


if __name__ == "__main__":
    unittest.main()
