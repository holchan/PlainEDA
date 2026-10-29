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
    def test_no_flags_preserve_native_mil2_units_on_board_extraction(self):
        root = ROOT / ".plaineda/native-tests" / f"default-board-units-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Default Board unit extraction evidence: {root}", flush=True)

        authored = replace(
            from_data(blank("Default Board units", "board:default-units", "mil", 2)),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        original = engine.build(source, root / "original.brd", root / "state", port)
        original_digest = content_digest(original)

        observed = port.inspect_native(original, root / "independent-native-readback")
        self.assertEqual(observed.board.units, Units("mil", 2))

        extracted = engine.extract(original, root / "extracted", root / "state", port)
        actual = load(extracted).value
        self.assertEqual(actual.units, Units("mil", 2))
        with extracted.open("rb") as stream:
            document = tomllib.load(stream)
        self.assertEqual(document["units"], "mil")
        self.assertEqual(document["accuracy"], 2)
        self.assertEqual(content_digest(original), original_digest)

    def test_single_unit_flags_change_only_the_requested_native_source_dimension(self):
        root = ROOT / ".plaineda/native-tests" / f"unit-flags-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Independent unit flag evidence: {root}", flush=True)

        authored = replace(
            from_data(blank("Independent unit flags", "board:unit-flags", "mil", 3)),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        original = engine.build(source, root / "original.brd", root / "state", port)
        original_digest = content_digest(original)

        unit_only = engine.extract(
            original,
            root / "unit-only",
            root / "state",
            port,
            unit="mm",
        )
        accuracy_only = engine.extract(
            original,
            root / "accuracy-only",
            root / "state",
            port,
            accuracy=4,
        )

        for extracted, expected_unit, expected_accuracy in (
            (unit_only, "mm", 3),
            (accuracy_only, "mil", 4),
        ):
            with self.subTest(units=expected_unit, accuracy=expected_accuracy):
                actual = load(extracted).value
                self.assertEqual(actual.units, Units(expected_unit, expected_accuracy))
                with extracted.open("rb") as stream:
                    document = tomllib.load(stream)
                self.assertEqual(document["units"], expected_unit)
                self.assertEqual(document["accuracy"], expected_accuracy)

        self.assertEqual(content_digest(original), original_digest)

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
