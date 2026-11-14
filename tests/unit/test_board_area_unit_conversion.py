"""Exact-only conversion for the characterized static Board area owner."""

from __future__ import annotations

import unittest
from decimal import Decimal

from plaineda.board.model import Board, BoardTechnology, ShapePolicy
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units


class BoardAreaUnitConversionTests(unittest.TestCase):
    def test_static_area_converts_only_when_exact_roots_fit_both_native_grids(self) -> None:
        source = Board(
            EntityId("board:area-conversion"),
            "Area conversion",
            Units("mil", 3),
            technology=BoardTechnology(
                shape_static=ShapePolicy(minimum_island_area=Decimal("1"))
            ),
        )

        converted = convert_board_units(source, Units("mm", 4))

        self.assertEqual(converted.board.units, Units("mm", 4))
        self.assertEqual(
            converted.board.technology.shape_static.minimum_island_area,
            Decimal("0.00064516"),
        )
        self.assertEqual(converted.report, ())

        off_grid = Board(
            source.id,
            source.name,
            Units("mm", 4),
            technology=BoardTechnology(
                shape_static=ShapePolicy(minimum_island_area=Decimal("0.25"))
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_board_units(off_grid, Units("mil", 4))

        self.assertEqual(
            caught.exception.diagnostic.code, "BOARD_AREA_SUPPRESS_UNREPRESENTABLE"
        )
        self.assertIn("target Board grid", caught.exception.diagnostic.message)
        self.assertIn("minimum_island_area", caught.exception.diagnostic.location)
        self.assertEqual(
            off_grid.technology.shape_static.minimum_island_area, Decimal("0.25")
        )

    def test_irrational_area_root_is_refused_without_rounding(self) -> None:
        source = Board(
            EntityId("board:irrational-area"),
            "Irrational area",
            Units("mil", 3),
            technology=BoardTechnology(
                shape_static=ShapePolicy(minimum_island_area=Decimal("0.5"))
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_board_units(source, Units("mm", 4))

        self.assertEqual(
            caught.exception.diagnostic.code, "BOARD_AREA_SUPPRESS_UNREPRESENTABLE"
        )
        self.assertIn("exact rational square root", caught.exception.diagnostic.message)
        self.assertEqual(
            source.technology.shape_static.minimum_island_area, Decimal("0.5")
        )

    def test_source_area_root_off_grid_is_refused(self) -> None:
        source = Board(
            EntityId("board:off-grid-source-area"),
            "Off-grid source area",
            Units("mm", 4),
            technology=BoardTechnology(
                shape_static=ShapePolicy(
                    minimum_island_area=Decimal("0.0000000025")
                )
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_board_units(source, Units("mil", 4))

        self.assertEqual(
            caught.exception.diagnostic.code, "BOARD_AREA_SUPPRESS_UNREPRESENTABLE"
        )
        self.assertIn("source Board grid", caught.exception.diagnostic.message)

    def test_exact_static_area_conversion_does_not_generalize_to_dynamic_policy(self) -> None:
        source = Board(
            EntityId("board:dynamic-area-conversion"),
            "Dynamic area conversion",
            Units("mil", 3),
            technology=BoardTechnology(
                shape_dynamic=ShapePolicy(minimum_island_area=Decimal("1"))
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_board_units(source, Units("mm", 4))

        self.assertEqual(
            caught.exception.diagnostic.code, "UNCLASSIFIED_DIMENSIONAL_FIELD"
        )
        self.assertIn(
            "shape_dynamic.minimum_island_area", caught.exception.diagnostic.location
        )


if __name__ == "__main__":
    unittest.main()
