"""Round-trip typed Board analysis modes through canonical source."""

from __future__ import annotations

import unittest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.capabilities import Feature
from plaineda.core.values import EntityId, Units


class BoardAnalysisModeSourceTests(unittest.TestCase):
    def test_electrical_relative_propagation_delay_mode_roundtrips(self):
        authored = m.Board(
            EntityId("test-board"),
            "Test board",
            Units("mm", 4),
            technology=m.BoardTechnology(
                layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
                stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")),),
            ),
            constraints=m.BoardConstraints(
                modes=(
                    m.ConstraintMode("Electrical", "Relative_Propagation_Delay", "batch"),
                )
            ),
        )

        document = source.data(authored)
        restored = source.from_data(document)

        self.assertEqual(restored.constraints.modes, authored.constraints.modes)
        self.assertEqual(source.data(restored), document)
        self.assertIn(Feature.CONSTRAINT_MODES, source.required_features(authored))
        self.assertNotIn(Feature.CONSTRAINTS, source.required_features(authored))
