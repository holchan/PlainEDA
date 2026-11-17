"""Board property assignment ownership regressions."""

from __future__ import annotations

import unittest

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units


class BoardPropertyAssignmentTests(unittest.TestCase):
    def test_one_native_property_owner_rejects_casefold_duplicate_assignments(self):
        definitions = (m.PropertyDefinition("BOARD_NET_NOTE", "STRING", ("nets",)),)
        with self.assertRaises(PlainEDAError) as caught:
            m.Board(
                EntityId("test-board"),
                "Test board",
                Units("mm", 4),
                properties=m.BoardProperties(definitions=definitions),
                logical=m.BoardLogical(
                    nets=(
                        m.Net(
                            "NET_A",
                            properties=(
                                m.Property("BOARD_NET_NOTE", "first"),
                                m.Property("board_net_note", "second"),
                            ),
                        ),
                    )
                ),
            )

        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")


if __name__ == "__main__":
    unittest.main()
