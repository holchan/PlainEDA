"""Characterized Board profiles can coexist in one typed source."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board.port import preflight
from tests.fixtures.board_capability_composition import static_arc_policy_diff_pair_board
from tests.support import temporary_directory


class BoardCapabilityCompositionTests(unittest.TestCase):
    def test_arc_area_policy_and_diff_pair_share_one_source_without_semantic_overlap(self):
        with temporary_directory() as root:
            authored = static_arc_policy_diff_pair_board()
            self.assertEqual(authored.placement.components, ())
            preflight(authored)
            self.assertEqual(authored.technology.stackups[0].layers, ("TOP", "INNER1", "BOTTOM"))
            self.assertEqual(
                authored.technology.shape_static,
                m.ShapePolicy(minimum_island_area=D("0.25")),
            )
            self.assertEqual(
                authored.logical.diff_pairs,
                (m.DiffPair("DP_AB", "NET_A", "NET_B"),),
            )
            arc_shapes = tuple(
                shape
                for shape in authored.copper.shapes
                if shape.layer == "INNER1"
            )
            self.assertEqual(len(arc_shapes), 1)
            self.assertEqual(arc_shapes[0].net, "NET_A")
            self.assertEqual(len(arc_shapes[0].voids), 1)

            source = write_source(authored, root / "authoring" / "board.toml")
            restored = load(source).value
            self.assertEqual(compare(authored, restored), ())

            reversed_pair = replace(
                restored,
                logical=replace(
                    restored.logical,
                    diff_pairs=(m.DiffPair("DP_AB", "NET_B", "NET_A"),),
                ),
            )
            self.assertNotEqual(compare(restored, reversed_pair), ())

    def test_composition_still_refuses_a_dangling_pair_member(self):
        with temporary_directory():
            board = static_arc_policy_diff_pair_board()
            with self.assertRaises(PlainEDAError):
                replace(
                    board,
                    logical=replace(
                        board.logical,
                        diff_pairs=(m.DiffPair("DP_AB", "NET_A", "MISSING_NET"),),
                    ),
                )


if __name__ == "__main__":
    unittest.main()
