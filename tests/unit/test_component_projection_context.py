"""Existing native-grid projection is independent of caller Decimal settings."""

import unittest
from dataclasses import replace
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.core.geometry import Point
from plaineda.core.values import Units
from tests.fixtures.board_component import component_board, component_sources
from tests.support import temporary_directory


class ComponentProjectionContextTests(unittest.TestCase):
    def test_projected_positions_keep_default_grid_results_and_caller_state(self):
        with temporary_directory() as root:
            board = component_board(root)
            footprint = board.footprints[0].footprint
            pin = replace(component_sources().pins[0], position=Point("1.25", "-2.5"))
            for side, expected in (
                (m.Side.TOP, Point("12.6517", "19.1161")),
                (m.Side.BOTTOM, Point("10.8839", "17.3483")),
            ):
                component = replace(
                    board.placement.components[0],
                    at=Point(10, 20),
                    rotation=Decimal(45),
                    side=side,
                )
                self.assertEqual(component_pin_position(board, component, footprint, pin), expected)
                for precision in (1, 3, 28):
                    for rounding in (ROUND_DOWN, ROUND_UP):
                        for trapped in (False, True):
                            with (
                                self.subTest(
                                    side=side,
                                    precision=precision,
                                    rounding=rounding,
                                    trapped=trapped,
                                ),
                                localcontext() as context,
                            ):
                                context.prec, context.rounding = precision, rounding
                                context.Emin, context.Emax, context.clamp = -1, 0, 1
                                for signal in context.traps:
                                    context.traps[signal] = trapped
                                context.clear_flags()
                                before = context.copy()
                                actual = component_pin_position(board, component, footprint, pin)
                                self.assertEqual(actual, expected)
                                self.assertFalse(any(context.flags.values()))
                                self.assertEqual(context.traps, before.traps)
                                self.assertEqual(context.rounding, before.rounding)
                                self.assertEqual(context.prec, before.prec)
                                self.assertEqual(context.Emin, before.Emin)
                                self.assertEqual(context.Emax, before.Emax)
                                self.assertEqual(context.clamp, before.clamp)

    def test_exact_half_grid_still_has_no_resolved_native_position(self):
        with temporary_directory() as root:
            board = replace(component_board(root), units=Units("mm", 0))
            footprint = board.footprints[0].footprint
            pin = replace(component_sources().pins[0], position=Point(1, 0))
            component = replace(board.placement.components[0], at=Point(0, 0), rotation=Decimal(30))
            for trapped in (False, True):
                with self.subTest(trapped=trapped), localcontext() as context:
                    context.prec, context.Emin, context.Emax = 1, -1, 0
                    for signal in context.traps:
                        context.traps[signal] = trapped
                    context.clear_flags()
                    self.assertIsNone(component_pin_position(board, component, footprint, pin))
                    self.assertFalse(any(context.flags.values()))


if __name__ == "__main__":
    unittest.main()
