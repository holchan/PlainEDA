"""Native, source-only generations for exact Board area conversion."""

from __future__ import annotations

import os
import sys
import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as board_model
from plaineda.board.comparison import compare as compare_boards
from plaineda.board.model import BoardTechnology, Layer
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardAreaUnitExtractionTests(unittest.TestCase):
    def test_exact_static_island_area_converts_mil_to_mm_through_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / f"static-area-units-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board exact static island-area conversion evidence: {root}", flush=True)

        authored = replace(
            from_data(blank("Static area units", "board:static-area-units", "mil", 3)),
            technology=BoardTechnology(
                layers=(Layer("TOP"), Layer("BOTTOM")),
                shape_static=board_model.ShapePolicy(minimum_island_area=Decimal("1")),
            ),
        )
        source = write_source(authored, root / "mil-source" / "board.toml")
        source_digest = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = engine.build(source, root / "original.brd", root / "original-state", port)
        native_digest = content_digest(native)
        report_path = root / "state" / "conversion-report.toml"
        operation_report_path = root / "state" / "operation-report.toml"

        extracted = engine.extract(
            native,
            root / "mm-source",
            root / "state",
            port,
            unit="mm",
            accuracy=4,
            report_output=report_path,
            operation_report_output=operation_report_path,
        )

        converted = load(extracted).value
        expected = convert_board_units(authored, Units("mm", 4)).board
        self.assertEqual(compare_boards(expected, converted), ())
        self.assertEqual(converted.units, Units("mm", 4))
        self.assertEqual(
            converted.technology.shape_static.minimum_island_area,
            Decimal("0.00064516"),
        )
        self.assertEqual(content_digest(native), native_digest)
        self.assertEqual(content_digest(source.parent), source_digest)

        with operation_report_path.open("rb") as stream:
            operation_report = tomllib.load(stream)
        stage_statuses = {row["name"]: row["status"] for row in operation_report["stages"]}
        self.assertEqual(operation_report["operation_status"], "COMPLETED")
        self.assertEqual(stage_statuses["generation_1_reopen"], "PASS")
        self.assertEqual(stage_statuses["generation_1_semantic_compare"], "PASS")
        self.assertEqual(stage_statuses["generation_2_reopen"], "PASS")
        self.assertEqual(stage_statuses["generation_2_semantic_compare"], "PASS")


if __name__ == "__main__":
    unittest.main()
