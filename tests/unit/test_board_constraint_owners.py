"""CSet owner lookup uses validated keys without repeating rule normalization."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board import source, validation
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from tests.support import temporary_directory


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
