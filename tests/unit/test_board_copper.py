"""Route anchors use actual static copper, respecting holes and concavity."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.allegro.board import copper
from plaineda.native.allegro.board.routing import plan
from tests.fixtures.board_copper import copper_board, polygon


class BoardCopperTests(unittest.TestCase):
    def test_exact_polygon_and_hole_membership_does_not_create_hidden_route_anchors(self):
        board = copper_board()
        shape = board.copper.shapes[0]
        for x, y, expected in (
            (0, 0, True),
            (1, 1, True),
            (3, 3, False),
            (7, 7, False),
            (20, 20, False),
        ):
            with self.subTest(point=(x, y)):
                self.assertEqual(copper.connects(Point(D(x), D(y)), shape), expected)
        notch = polygon(((0, 0), (4, 0), (4, 4), (3, 4), (3, 1), (1, 1), (1, 4), (0, 4)))
        self.assertFalse(copper.contains(Point(D(2), D(2)), notch))
        self.assertTrue(copper.contains(Point(D(".5"), D(2)), notch))
        route = replace(
            board.routing.routes[0],
            segments=(
                replace(
                    board.routing.routes[0].segments[0],
                    geometry=replace(
                        board.routing.routes[0].segments[0].geometry, start=Point(D(3), D(3))
                    ),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            plan(replace(board, routing=replace(board.routing, routes=(route,))))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_FLOATING_ROUTE")

    def test_voids_are_explicit_and_dynamic_policy_is_still_refused(self):
        board = copper_board()
        program = "\n".join(plan(board))
        self.assertEqual(program.count("axlDBCreateVoid"), 3)
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        with self.assertRaises(PlainEDAError):
            copper.validate(replace(board.copper.shapes[0], priority=2))
