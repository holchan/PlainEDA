import unittest

from plaineda.board.capabilities import Feature, Status
from plaineda.board.source import required_features
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board.port import PROFILE, preflight
from plaineda.native.allegro.board.routing import plan, read_fixed
from plaineda.native.allegro.observation import Fields, NativeObject
from tests.fixtures.board_fixed_route import fixed_route_board


class BoardFixedRouteTests(unittest.TestCase):
    def test_fixed_is_written_at_creation_only_on_its_cline(self):
        board = fixed_route_board()
        create = [line for line in plan(board) if "(axlDBCreatePath " in line]
        self.assertEqual(len(create), 2)
        self.assertIn('"SIG_A" nil (list (list "FIXED" t))', create[0])
        self.assertIn('"SIG_A" nil) (error "BOARD_ROUTE_FAILED")', create[1])

    def test_public_profile_refuses_unproved_fixed_route_before_mutation(self):
        board = fixed_route_board()
        self.assertIn(Feature.ROUTE_FIXED, required_features(board))
        self.assertEqual(PROFILE.gate(Feature.ROUTE_FIXED).status, Status.EXPERIMENTAL)
        with self.assertRaisesRegex(PlainEDAError, "board.route-fixed"):
            preflight(board)

    def test_only_a_single_direct_true_property_establishes_fixed(self):
        fields = Fields((("isFixed", True), ("objType", "path")))
        self.assertFalse(read_fixed(NativeObject("path", fields, None)))
        self.assertTrue(read_fixed(NativeObject("path", fields, (("FIXED", True),))))
        for malformed in (
            (("FIXED",),),
            (("FIXED", False),),
            (("FIXED", 1),),
            (("FIXED", True), ("FIXED", True)),
        ):
            with self.subTest(malformed=malformed), self.assertRaises(PlainEDAError):
                read_fixed(NativeObject("path", fields, malformed))
