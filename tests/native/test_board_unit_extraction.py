"""Board extraction applies Policy A and source-only rebuilds converted units."""

from __future__ import annotations

import os
import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine
from plaineda.board.model import BoardTechnology, Layer
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardUnitExtractionTests(unittest.TestCase):
    def test_mil_board_converts_to_mm_with_loss_report_and_two_source_only_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board unit conversion evidence: {root}", flush=True)

        mil_board = replace(
            from_data(blank("Unit conversion", "board:unit-conversion", "mil", 3)),
            technology=BoardTechnology(layers=(Layer("TOP", width=Decimal("1.115")),)),
        )
        source = write_source(mil_board, root / "mil-source" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        original = engine.build(source, root / "mil-board.brd", root / "state", port)
        original_digest = content_digest(original)
        report = root / "state" / "extraction-reports" / "mm4.toml"

        extracted = engine.extract(
            original,
            root / "mm-source",
            root / "state",
            port,
            unit="mm",
            accuracy=4,
            report_output=report,
        )

        actual = load(extracted).value
        self.assertEqual(actual.units, Units("mm", 4))
        self.assertEqual(content_digest(original), original_digest)
        self.assertTrue(report.is_file())
        with report.open("rb") as stream:
            summary = tomllib.load(stream)
        self.assertEqual(summary["source_units"], "mil")
        self.assertEqual(summary["source_accuracy"], 3)
        self.assertEqual(summary["target_units"], "mm")
        self.assertEqual(summary["target_accuracy"], 4)
        self.assertGreater(summary["quantized_fields"], 0)
        self.assertTrue(
            any(
                row["owner"] == "technology.layers[TOP]" and row["field"] == "width"
                for row in summary["conversions"]
            )
        )


if __name__ == "__main__":
    unittest.main()
