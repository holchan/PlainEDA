"""Static minimum-island-area support is exact and does not imply geometry edits."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board import source as board_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps
from plaineda.core.values import Units
from plaineda.native.allegro.board import technology
from plaineda.native.allegro.observation import Fields, Observation
from tests.fixtures.board_native import connected_board


def observed(area_suppress: D) -> Observation:
    base = Observation(
        "dbid:design",
        ("LAYOUT", "BOARD"),
        (),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (),
    )
    return replace(
        base,
        parameters=(
            ("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),
            (
                "shapeStatic",
                Fields((("areaSuppress", area_suppress), ("objType", "shapeStatic"))),
            ),
        ),
    )


class BoardShapePolicyTests(unittest.TestCase):
    def test_exact_area_roots_are_mapped_to_native_length_without_rounding(self):
        cases = (
            (D("0.25"), Units("mm", 4), D("0.5")),
            (D("25"), Units("mil", 3), D("5")),
            (D("0"), Units("mm", 4), D("0")),
        )
        for area, units, expected in cases:
            with self.subTest(area=area, units=units):
                self.assertEqual(technology.area_suppress_length(area, units), expected)

    def test_irrational_or_off_grid_roots_are_refused(self):
        for area in (D("0.2"), D("0.0000000004")):
            with self.subTest(area=area), self.assertRaises(PlainEDAError) as caught:
                technology.area_suppress_length(area, Units("mm", 4))
            self.assertEqual(
                caught.exception.diagnostic.code, "BOARD_AREA_SUPPRESS_UNREPRESENTABLE"
            )

    def test_only_static_minimum_area_is_allowed_and_native_plan_never_revoids(self):
        policy = m.BoardTechnology(shape_static=m.ShapePolicy(minimum_island_area=D("0.25")))
        technology.validate(policy, geometry=True, units=Units("mm", 4))
        code = "\n".join(technology.plan(policy, geometry=True, units=Units("mm", 4)))
        self.assertIn('(axlGetParam "shapeStatic")', code)
        self.assertIn("areaSuppress 0.5", code)
        self.assertIn("axlSetParam pedaStaticShapeParam", code)
        self.assertNotIn("axlShapeAutoVoid", code)

        unsupported = m.BoardTechnology(shape_static=m.ShapePolicy(remove_islands=True))
        with self.assertRaises(PlainEDAError):
            technology.validate(unsupported, geometry=True, units=Units("mm", 4))
        with self.assertRaises(PlainEDAError):
            technology.validate(policy, geometry=True)

    def test_source_roundtrips_policy_and_refuses_unrepresentable_unit_conversion(self):
        base = connected_board()
        board = replace(
            base,
            technology=replace(
                base.technology,
                shape_static=m.ShapePolicy(minimum_island_area=D("0.25")),
            ),
        )
        serialized = dumps(board_source.data(board))
        self.assertIn("minimum_island_area = 0.25", serialized)
        self.assertIn("[technology.shape_static]", serialized)
        with self.assertRaises(PlainEDAError) as caught:
            convert_board_units(board, Units("mil", 3))
        self.assertEqual(
            caught.exception.diagnostic.code, "BOARD_AREA_SUPPRESS_UNREPRESENTABLE"
        )

    def test_reader_elides_native_default_and_decodes_nondefault_area(self):
        baseline = observed(D("0.635"))
        actual = observed(D("0.5"))
        with patch.object(technology, "layers", return_value=m.BoardTechnology()):
            self.assertIsNone(technology.read(baseline, baseline).shape_static)
            decoded = technology.read(actual, baseline)
        self.assertEqual(decoded.shape_static, m.ShapePolicy(minimum_island_area=D("0.25")))


if __name__ == "__main__":
    unittest.main()
