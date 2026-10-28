"""A supported via family does not authorize unrelated controls or hidden anchors."""

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from plaineda.board.ports import BoardBuildPlan
from plaineda.board.source import required_features
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_vias import via_board


class BoardViaTests(unittest.TestCase):
    def test_named_recipe_and_via_anchor_preserve_route_without_helper_copper(self):
        program = "\n".join(plan(via_board()))
        self.assertIn('axlDBCreatePadStack "BOARD_THROUGH"', program)
        self.assertIn('arrayref pedaPadstacks "BOARD_THROUGH"', program)
        self.assertIn('"SIG_A" nil 0 nil', program)
        self.assertIn('axlDBCreatePath pedaPath "ETCH/TOP" "SIG_A"', program)
        self.assertNotIn("axlDBCreateOpenShape", program)
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)

    def test_unsupported_via_fields_and_recipes_refuse_before_native_mutation(self):
        board = via_board()
        first = board.routing.vias[0]
        recipe = board.padstacks[0]
        cases = (
            replace(
                board,
                routing=replace(
                    board.routing, vias=(replace(first, fixed=True), *board.routing.vias[1:])
                ),
            ),
            replace(
                board,
                routing=replace(
                    board.routing,
                    vias=(
                        replace(first, from_layer="BOTTOM", to_layer="TOP"),
                        *board.routing.vias[1:],
                    ),
                ),
            ),
            replace(
                board,
                routing=replace(
                    board.routing,
                    vias=(replace(first, from_layer="", to_layer=""), *board.routing.vias[1:]),
                ),
            ),
            replace(
                board,
                padstacks=(*board.padstacks, replace(recipe, name="UNUSED", id=EntityId("unused"))),
            ),
            replace(board, padstacks=(replace(recipe, plural_via=True), *board.padstacks[1:])),
        )
        port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
        for value in cases:
            with (
                self.subTest(board=value),
                patch.object(Runtime, "run") as run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                port.materialize(
                    BoardBuildPlan(value, "digest", required_features(value)), Path("unused")
                )
            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_VIA")

    def test_different_net_via_does_not_make_a_route_connected(self):
        board = via_board()
        board = replace(
            board,
            routing=replace(
                board.routing,
                vias=(replace(board.routing.vias[0], net="SIG_B"), *board.routing.vias[1:]),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            plan(board)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_FLOATING_ROUTE")
