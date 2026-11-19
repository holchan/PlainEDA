"""Unverified Footprint zero semantics remain source-valid but unbuildable for Board."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import engine, source, validation
from plaineda.board import model as m
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board import constraints
from tests.support import temporary_directory


class BoardZeroSpecialValueTests(unittest.TestCase):
    _RULES = ("width_max", "dp_neck_gap", "dp_primary_gap", "necklength_max")

    @staticmethod
    def board(cset: CSet) -> m.Board:
        return replace(
            source.from_data(source.blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(csets=(cset,)),
        )

    def test_source_keeps_explicit_zero_but_board_plan_refuses_unverified_semantics(self):
        for scope in ("rules", "layers"):
            for name in self._RULES:
                with self.subTest(scope=scope, rule=name):
                    rule = ConstraintRule(name, D("0"))
                    cset = (
                        CSet("PHYSICAL_ZERO", "physical", rules=(rule,))
                        if scope == "rules"
                        else CSet(
                            "PHYSICAL_ZERO",
                            "physical",
                            layers=(CSetLayerGroup(("TOP",), (rule,)),),
                        )
                    )
                    authored = self.board(cset)

                    reloaded = source.from_data(source.data(authored))
                    self.assertEqual(reloaded.constraints.csets, authored.constraints.csets)
                    validation.validate(reloaded)

                    with self.assertRaises(PlainEDAError) as caught:
                        constraints.plan(reloaded)

                    self.assertEqual(
                        caught.exception.diagnostic.code,
                        "BOARD_CSET_ZERO_SEMANTICS_UNVERIFIED",
                    )
                    self.assertIn(name, caught.exception.diagnostic.location)

    def test_nonzero_physical_value_keeps_its_existing_board_plan(self):
        authored = self.board(
            CSet(
                "PHYSICAL_NONZERO",
                "physical",
                rules=(ConstraintRule("width_max", D("0.25")),),
            )
        )

        plan = constraints.plan(authored)

        self.assertTrue(
            any("'width_max 0.25)" in command for command in plan),
            plan,
        )

    def test_public_build_refuses_before_output_or_transaction_state(self):
        authored = self.board(
            CSet(
                "PHYSICAL_ZERO",
                "physical",
                rules=(ConstraintRule("width_max", D("0")),),
            )
        )
        with temporary_directory() as root:
            artifact = source.write_source(authored, root / "board.toml")
            destination = root / "existing.brd"
            destination.write_bytes(b"preserve previous Board")
            state = root / "state"

            with self.assertRaises(PlainEDAError) as caught:
                engine.build(artifact, destination, state, object())

            self.assertEqual(
                caught.exception.diagnostic.code,
                "BOARD_CSET_ZERO_SEMANTICS_UNVERIFIED",
            )
            self.assertEqual(destination.read_bytes(), b"preserve previous Board")
            self.assertFalse(state.exists())


if __name__ == "__main__":
    unittest.main()
