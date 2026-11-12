"""Keep the characterized Net-local Physical override owner explicit."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, required_features
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.port import PROFILE
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Fields, NativeObject, Observation


def override_board(value: D = D("0.2")) -> m.Board:
    return replace(
        from_data(blank(unit="mm", accuracy=4)),
        logical=m.BoardLogical(
            nets=(
                m.Net(
                    "NET_A",
                    classes=m.NetClassMemberships(physical="POWER_RAILS"),
                ),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "CLASS_POWER",
                    "physical",
                    (ConstraintRule("width_min", D("0.2")),),
                ),
            ),
            net_classes=(
                m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
            ),
            overrides=(
                m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(minimum_width=value),
                    m.ConstraintFamily.PHYSICAL,
                ),
            ),
        ),
    )


class BoardLocalConstraintOverrideTests(unittest.TestCase):
    def test_equal_local_value_remains_present_in_source_comparison_and_native_plan(self):
        value = override_board()
        features = required_features(value)
        self.assertIn(Feature.CONSTRAINT_OVERRIDES, features)
        self.assertNotIn(Feature.CONSTRAINTS, features)
        PROFILE.require(features)

        code = "\n".join(plan(value, include_setup=False))
        self.assertIn('(list "MIN_LINE_WIDTH" 0.2)', code)
        self.assertIn('(list "PHYSICAL_CONSTRAINT_SET" "CLASS_POWER")', code)
        self.assertNotEqual(
            compare(value, replace(value, constraints=replace(value.constraints, overrides=()))),
            (),
        )

    def test_native_read_preserves_equal_value_local_owner_with_units(self):
        observed = Observation(
            "net",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "net",
                    Fields((("name", "NET_A"), ("objType", "net"))),
                    (("MIN_LINE_WIDTH", "0.2 MM"),),
                ),
            ),
            (),
            (),
        )
        overrides = connections.read_net_overrides(observed, Units("mm", 4))
        self.assertEqual(
            overrides,
            (
                m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(minimum_width=D("0.2")),
                    m.ConstraintFamily.PHYSICAL,
                ),
            ),
        )

    def test_unsupported_family_or_rule_fails_before_native_materialization(self):
        board = override_board()
        wrong_family = replace(
            board.constraints.overrides[0], family=m.ConstraintFamily.SPACING
        )
        rejected = replace(
            board,
            constraints=replace(board.constraints, overrides=(wrong_family,)),
        )
        with self.assertRaises(PlainEDAError) as caught:
            connections.net_overrides_plan(rejected)
        self.assertIn("positive Physical minimum_width", caught.exception.diagnostic.message)

        multiple_values = replace(
            board.constraints.overrides[0],
            values=m.ConstraintValues(minimum_width=D("0.2"), maximum_width=D("0.5")),
        )
        rejected = replace(
            board,
            constraints=replace(board.constraints, overrides=(multiple_values,)),
        )
        with self.assertRaises(PlainEDAError) as caught:
            plan(rejected, include_setup=False)
        self.assertIn("Only a positive local Physical", caught.exception.diagnostic.message)


if __name__ == "__main__":
    unittest.main()
