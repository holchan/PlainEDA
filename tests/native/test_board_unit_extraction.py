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
from plaineda.board import model as board_model
from plaineda.board.model import BoardTechnology, Layer
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as GeometryPath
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

    def test_mil3_to_mil4_accuracy_increase_preserves_reopened_route_positions(self):
        root = ROOT / ".plaineda/native-tests" / f"accuracy-increase-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board mil/3 to mil/4 accuracy evidence: {root}", flush=True)

        first = Point(Decimal("1.115"), Decimal("2.125"))
        second = Point(Decimal("3.375"), Decimal("4.25"))
        boundary = GeometryPath(
            (
                Line(Point(Decimal("0"), Decimal("0")), Point(Decimal("10"), Decimal("0"))),
                Line(Point(Decimal("10"), Decimal("0")), Point(Decimal("10"), Decimal("10"))),
                Line(Point(Decimal("10"), Decimal("10")), Point(Decimal("0"), Decimal("10"))),
                Line(Point(Decimal("0"), Decimal("10")), Point(Decimal("0"), Decimal("0"))),
            ),
            closed=True,
        )
        route = board_model.Route(
            "ACCURACY_TRACE",
            "TOP",
            Decimal("0.2"),
            (board_model.RouteSegment(Line(first, second)),),
        )
        authored = replace(
            from_data(blank("Accuracy increase", "board:accuracy-increase", "mil", 3)),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=board_model.BoardLogical(nets=(board_model.Net("ACCURACY_TRACE"),)),
            copper=board_model.BoardCopper(
                shapes=(board_model.CopperShape("ACCURACY_TRACE", "TOP", boundary),)
            ),
            routing=board_model.BoardRouting(routes=(route,)),
        )
        self.assertEqual(authored.units, Units("mil", 3))
        original_source = write_source(authored, root / "mil3-source" / "board.toml")
        original_source_digest = content_digest(original_source.parent)

        converted = convert_board_units(authored, Units("mil", 4))
        self.assertEqual(converted.board.units, Units("mil", 4))
        self.assertEqual(
            converted.board.routing.routes[0].segments[0].geometry,
            Line(first, second),
        )
        self.assertFalse(any(row.quantized for row in converted.report))
        before_line = authored.routing.routes[0].segments[0].geometry
        after_line = converted.board.routing.routes[0].segments[0].geometry
        for before, after in (
            (before_line.start, after_line.start),
            (before_line.end, after_line.end),
        ):
            self.assertEqual(
                Units("mil", 3).convert(before.x, Units("mm", 4)),
                Units("mil", 4).convert(after.x, Units("mm", 4)),
            )
            self.assertEqual(
                Units("mil", 3).convert(before.y, Units("mm", 4)),
                Units("mil", 4).convert(after.y, Units("mm", 4)),
            )

        target_source = write_source(converted.board, root / "mil4-source" / "board.toml")
        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        port = AllegroBoardPort(Runtime.discover(timeout=240))
        native = engine.build(target_source, root / "mil4.brd", root / "state", port)
        native_digest = content_digest(native)
        observed = port.inspect_native(native, root / "independent-native-readback")
        self.assertEqual(observed.board.units, Units("mil", 4))
        reopened_line = observed.board.routing.routes[0].segments[0].geometry
        self.assertEqual(reopened_line, Line(first, second))
        self.assertEqual(content_digest(native), native_digest)
        self.assertEqual(content_digest(original_source.parent), original_source_digest)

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
