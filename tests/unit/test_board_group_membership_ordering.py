"""Source semantics for unordered named Board memberships."""

import unittest
from dataclasses import replace

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data
from plaineda.board.source import data as board_data
from plaineda.core.diagnostics import PlainEDAError
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory


class BoardGroupMembershipOrderingTests(unittest.TestCase):
    def test_match_group_members_are_unordered_through_source_roundtrip(self):
        with temporary_directory() as root:
            base = component_board(root, 2)
            first_pair = m.PinPair(("R1.1", "R1.2"))
            second_pair = m.PinPair(("R2.1", "R2.2"))
            members = ("R1.1", "R1.2", "R2.1", "R2.2")
            first_order = m.MatchGroup(
                "MG_PIN",
                (second_pair.name, first_pair.name),
                ("NET_B", "NET_A"),
            )
            reverse_order = m.MatchGroup(
                "MG_PIN",
                (first_pair.name, second_pair.name),
                ("NET_A", "NET_B"),
            )
            self.assertEqual(first_order, reverse_order)

            authored = replace(
                base,
                logical=m.BoardLogical(
                    nets=(m.Net("NET_A", members), m.Net("NET_B")),
                    pin_pairs=(first_pair, second_pair),
                    match_groups=(first_order,),
                ),
            )
            reordered = replace(
                base,
                logical=m.BoardLogical(
                    nets=(m.Net("NET_A", members), m.Net("NET_B")),
                    pin_pairs=(first_pair, second_pair),
                    match_groups=(reverse_order,),
                ),
            )
            self.assertEqual(compare(authored, reordered), ())

            reopened = from_data(board_data(authored), footprints=authored.footprints)
            self.assertEqual(reopened.logical.match_groups, (first_order,))
            self.assertEqual(compare(authored, reopened), ())

            duplicates = m.MatchGroup(
                "MG_PIN",
                (first_pair.name, first_pair.name),
                ("NET_A", "NET_A"),
            )
            self.assertEqual(duplicates.pin_pairs, (first_pair.name, first_pair.name))
            self.assertEqual(duplicates.nets, ("NET_A", "NET_A"))
            with self.assertRaises(PlainEDAError) as caught:
                replace(
                    authored,
                    logical=replace(authored.logical, match_groups=(duplicates,)),
                )
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")

    def test_net_group_members_are_unordered_through_source_roundtrip(self):
        base = from_data(blank("NetGroup membership", "net-group-membership"))
        members = ("NET_A", "NET_B")
        authored = replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("NET_A"), m.Net("NET_B")),
                net_groups=(m.NetGroup("NG_SIGNAL", ("NET_B", "NET_A")),),
            ),
        )
        reordered = replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("NET_A"), m.Net("NET_B")),
                net_groups=(m.NetGroup("NG_SIGNAL", members),),
            ),
        )
        self.assertEqual(authored.logical.net_groups, reordered.logical.net_groups)
        self.assertEqual(compare(authored, reordered), ())

        reopened = from_data(board_data(authored))
        self.assertEqual(reopened.logical.net_groups, (m.NetGroup("NG_SIGNAL", members),))
        self.assertEqual(compare(authored, reopened), ())

        duplicate = m.NetGroup("NG_SIGNAL", ("NET_A", "NET_A"))
        self.assertEqual(duplicate.nets, ("NET_A", "NET_A"))
        with self.assertRaises(PlainEDAError) as caught:
            replace(
                authored,
                logical=replace(authored.logical, net_groups=(duplicate,)),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")
