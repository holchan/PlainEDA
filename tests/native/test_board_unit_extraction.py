"""Board extraction applies Policy A and source-only rebuilds converted units."""

from __future__ import annotations

import json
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

from plaineda.application import Context, ExtractRequest
from plaineda.board import engine
from plaineda.board import model as board_model
from plaineda.board.application import extract as board_extract
from plaineda.board.comparison import compare as compare_boards
from plaineda.board.model import BoardTechnology, Layer
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.project import load_project
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.board.routing import read as read_board
from plaineda.native.allegro.board.technology import layers as read_technology_layers
from plaineda.native.allegro.observation import read as read_observation
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board
from tests.fixtures.board_vias import unit_conversion_via_board


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardUnitExtractionTests(unittest.TestCase):
    def test_project_preferences_set_board_extraction_profile(self):
        root = ROOT / ".plaineda/native-tests" / f"project-board-units-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Project Board unit preference evidence: {root}", flush=True)

        authored = replace(
            from_data(blank("Project Board units", "board:project-units", "mil", 2)),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = engine.build(source, root / "original.brd", root / "state", port)
        native_digest = content_digest(native)
        project_path = root / "xeon-project.toml"
        project_path.write_text(
            'schema = "plaineda/project/1"\n'
            'name = "Xeon Board"\n'
            'units = "mm"\n'
            "accuracy = 4\n",
            encoding="utf-8",
        )

        result = board_extract(
            ExtractRequest(native, root / "project-extracted"),
            Context(EMPTY_RESOLVER, project=load_project(project_path)),
        )
        extracted = result.path

        self.assertEqual(load(extracted).value.units, Units("mm", 4))
        with extracted.open("rb") as stream:
            document = tomllib.load(stream)
        self.assertEqual((document["units"], document["accuracy"]), ("mm", 4))
        self.assertEqual(content_digest(native), native_digest)

    def test_unit_flag_preserves_native_accuracy_when_project_only_sets_units(self):
        root = ROOT / ".plaineda/native-tests" / f"project-unit-only-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Project units-only extraction evidence: {root}", flush=True)

        authored = replace(
            from_data(blank("Project unit only", "board:project-unit-only", "mil", 3)),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = engine.build(source, root / "original.brd", root / "state", port)
        native_digest = content_digest(native)
        project_path = root / "xeon-project.toml"
        project_path.write_text(
            'schema = "plaineda/project/1"\n'
            'name = "Xeon Board"\n'
            'units = "mm"\n',
            encoding="utf-8",
        )
        project = load_project(project_path)
        self.assertIsNone(project.accuracy)

        result = board_extract(
            ExtractRequest(native, root / "unit-override", unit="mm"),
            Context(EMPTY_RESOLVER, project=project),
        )
        extracted = result.path
        self.assertEqual(load(extracted).value.units, Units("mm", 3))
        with extracted.open("rb") as stream:
            document = tomllib.load(stream)
        self.assertEqual((document["units"], document["accuracy"]), ("mm", 3))
        self.assertEqual(content_digest(native), native_digest)

    def test_owned_embedded_footprint_extents_convert_through_public_extraction(self):
        parent = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = parent / f"embedded-footprint-units-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board embedded Footprint unit conversion evidence: {root}", flush=True)

        authored = component_board(root)
        source = write_source(authored, root / "authored" / "board.toml")
        original_source_digest = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = engine.build(source, root / "original.brd", root / "state", port)
        native_digest = content_digest(native)
        report_path = root / "state" / "extraction-reports" / "embedded-footprint-units.toml"
        extracted = engine.extract(
            native,
            root / "converted-source",
            root / "state",
            port,
            unit="mil",
            accuracy=3,
            report_output=report_path,
        )

        expected = convert_board_units(authored, Units("mil", 3)).board
        actual = load(extracted).value
        self.assertEqual(compare_boards(expected, actual), ())
        self.assertEqual(actual.units, Units("mil", 3))
        self.assertEqual(len(actual.footprints), 1)
        self.assertEqual(actual.footprints[0].footprint.units, Units("mil", 3))
        self.assertEqual(content_digest(native), native_digest)
        self.assertEqual(content_digest(source.parent), original_source_digest)
        self.assertTrue(report_path.is_file())
        with report_path.open("rb") as stream:
            report = tomllib.load(stream)
        self.assertEqual((report["source_units"], report["target_units"]), ("mm", "mil"))
        extent_rows = [
            row for row in report["conversions"]
            if row["owner"] == "footprints[id=R0402].design"
            and row["field"].startswith("extents.")
        ]
        self.assertEqual({row["field"] for row in extent_rows}, {
            "extents.min_x", "extents.min_y", "extents.max_x", "extents.max_y"
        })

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

    def test_mil3_to_mil2_accuracy_decrease_reports_reopened_route_loss(self):
        root = ROOT / ".plaineda/native-tests" / f"accuracy-decrease-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board mil/3 to mil/2 accuracy evidence: {root}", flush=True)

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
            from_data(blank("Accuracy decrease", "board:accuracy-decrease", "mil", 3)),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=board_model.BoardLogical(nets=(board_model.Net("ACCURACY_TRACE"),)),
            copper=board_model.BoardCopper(
                shapes=(board_model.CopperShape("ACCURACY_TRACE", "TOP", boundary),)
            ),
            routing=board_model.BoardRouting(routes=(route,)),
        )
        original_source = write_source(authored, root / "mil3-source" / "board.toml")
        original_source_digest = content_digest(original_source.parent)
        port = AllegroBoardPort(Runtime.discover(timeout=240))
        original = engine.build(original_source, root / "mil3.brd", root / "state", port)
        original_native_digest = content_digest(original)
        report_path = root / "state" / "extraction-reports" / "mil2.toml"
        extracted = engine.extract(
            original,
            root / "mil2-source",
            root / "state",
            port,
            accuracy=2,
            report_output=report_path,
        )

        expected = Line(
            Point(Decimal("1.12"), Decimal("2.12")),
            Point(Decimal("3.38"), Decimal("4.25")),
        )
        actual = load(extracted).value
        self.assertEqual(actual.units, Units("mil", 2))
        self.assertEqual(actual.routing.routes[0].segments[0].geometry, expected)
        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        self.assertEqual(content_digest(original), original_native_digest)
        self.assertTrue(report_path.is_file())
        with extracted.open("rb") as stream:
            source_document = tomllib.load(stream)
        self.assertEqual(source_document["units"], "mil")
        self.assertEqual(source_document["accuracy"], 2)
        source_text = extracted.read_text(encoding="utf-8").lower()
        for shadow_key in (
            "original_units",
            "original_accuracy",
            "native_units",
            "native_accuracy",
        ):
            self.assertNotIn(shadow_key, source_text)

        with report_path.open("rb") as stream:
            report = tomllib.load(stream, parse_float=Decimal)
        self.assertEqual(report["source_units"], "mil")
        self.assertEqual(report["source_accuracy"], 3)
        self.assertEqual(report["target_units"], "mil")
        self.assertEqual(report["target_accuracy"], 2)
        by_field = {
            row["field"]: row
            for row in report["conversions"]
            if row["owner"] == "routing.routes[index=0,net=ACCURACY_TRACE]"
        }
        expected_rows = {
            "segments[0].geometry.start.x": (
                Decimal("1.115"), Decimal("1.12"), Decimal("0.000127")
            ),
            "segments[0].geometry.start.y": (
                Decimal("2.125"), Decimal("2.12"), Decimal("0.000127")
            ),
            "segments[0].geometry.end.x": (
                Decimal("3.375"), Decimal("3.38"), Decimal("0.000127")
            ),
            "segments[0].geometry.end.y": (Decimal("4.25"), Decimal("4.25"), Decimal("0")),
            "width": (Decimal("0.2"), Decimal("0.2"), Decimal("0")),
        }
        self.assertEqual(set(by_field), set(expected_rows))
        for field, (observed, emitted, difference) in expected_rows.items():
            with self.subTest(field=field):
                row = by_field[field]
                self.assertEqual(row["observed"], observed)
                self.assertEqual(row["emitted"], emitted)
                self.assertEqual(row["difference_mm"], difference)
                self.assertEqual(row["quantized"], observed != emitted)

        native = engine.build(extracted, root / "mil2.brd", root / "mil2-state", port)
        native_digest = content_digest(native)
        independent = port.inspect_native(native, root / "independent-native-readback")
        self.assertEqual(independent.board.units, Units("mil", 2))
        self.assertEqual(independent.board.routing.routes[0].segments[0].geometry, expected)
        self.assertEqual(content_digest(native), native_digest)
        self.assertEqual(content_digest(original), original_native_digest)
        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        reopened = independent.board.routing.routes[0].segments[0].geometry
        self.assertEqual(reopened.start.x, by_field["segments[0].geometry.start.x"]["emitted"])
        self.assertEqual(reopened.start.y, by_field["segments[0].geometry.start.y"]["emitted"])
        self.assertEqual(reopened.end.x, by_field["segments[0].geometry.end.x"]["emitted"])
        self.assertEqual(reopened.end.y, by_field["segments[0].geometry.end.y"]["emitted"])

    def test_mil3_to_mm4_coordinate_quantization_reports_and_reopens_native_geometry(self):
        parent = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = parent / f"mil3-mm4-coordinate-loss-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board mil/3 to mm/4 coordinate-loss evidence: {root}", flush=True)

        first = Point(Decimal("1.115"), Decimal("1.125"))
        second = Point(Decimal("3"), Decimal("4"))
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
            from_data(blank("Mil3 to mm4 coordinate loss", "board:mil3-mm4-loss", "mil", 3)),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=board_model.BoardLogical(nets=(board_model.Net("ACCURACY_TRACE"),)),
            copper=board_model.BoardCopper(
                shapes=(board_model.CopperShape("ACCURACY_TRACE", "TOP", boundary),)
            ),
            routing=board_model.BoardRouting(routes=(route,)),
        )
        original_source = write_source(authored, root / "mil3-source" / "board.toml")
        original_source_digest = content_digest(original_source.parent)
        port = AllegroBoardPort(Runtime.discover(timeout=240))
        original = engine.build(original_source, root / "mil3.brd", root / "state", port)
        original_brd_digest = content_digest(original)
        report_path = root / "state" / "extraction-reports" / "mm4.toml"

        extracted = engine.extract(
            original,
            root / "mm4-source",
            root / "state",
            port,
            unit="mm",
            accuracy=4,
            report_output=report_path,
        )

        expected = Line(
            Point(Decimal("0.0283"), Decimal("0.0286")),
            Point(Decimal("0.0762"), Decimal("0.1016")),
        )
        actual = load(extracted).value
        self.assertEqual(actual.units, Units("mm", 4))
        self.assertEqual(actual.routing.routes[0].segments[0].geometry, expected)
        self.assertEqual(actual.routing.routes[0].width, Decimal("0.0051"))
        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        self.assertEqual(content_digest(original), original_brd_digest)
        self.assertTrue(report_path.is_file())
        source_text = extracted.read_text(encoding="utf-8").lower()
        for shadow_key in (
            "original_units",
            "original_accuracy",
            "native_units",
            "native_accuracy",
        ):
            self.assertNotIn(shadow_key, source_text)

        with report_path.open("rb") as stream:
            report = tomllib.load(stream, parse_float=Decimal)
        self.assertEqual(
            (
                report["source_units"],
                report["source_accuracy"],
                report["target_units"],
                report["target_accuracy"],
            ),
            ("mil", 3, "mm", 4),
        )
        owner = "routing.routes[index=0,net=ACCURACY_TRACE]"
        rows = {
            row["field"]: row
            for row in report["conversions"]
            if row["owner"] == owner
        }
        expected_rows = {
            "segments[0].geometry.start.x": (
                Decimal("1.115"), Decimal("0.0283"), Decimal("0.000021"), True
            ),
            "segments[0].geometry.start.y": (
                Decimal("1.125"), Decimal("0.0286"), Decimal("0.000025"), True
            ),
            "segments[0].geometry.end.x": (
                Decimal("3"), Decimal("0.0762"), Decimal("0"), False
            ),
            "segments[0].geometry.end.y": (
                Decimal("4"), Decimal("0.1016"), Decimal("0"), False
            ),
            "width": (Decimal("0.2"), Decimal("0.0051"), Decimal("0.00002"), True),
        }
        self.assertEqual(set(rows), set(expected_rows))
        for field, expected_row in expected_rows.items():
            row = rows[field]
            self.assertEqual(
                (row["observed"], row["emitted"], row["difference_mm"], row["quantized"]),
                expected_row,
                field,
            )
        self.assertEqual(report["quantized_fields"], 3)

        proof_dirs = list((root / "state" / "transactions").glob("*/proof/generation-1"))
        self.assertEqual(len(proof_dirs), 1)
        proof = proof_dirs[0].parent
        for generation in (1, 2):
            with self.subTest(generation=generation):
                reopen = proof / f"generation-{generation}" / "reopen" / "independent"
                execution = json.loads(
                    (reopen / "execution.json").read_text(encoding="utf-8")
                )
                self.assertEqual(execution.get("returncode"), 0)
                self.assertEqual(execution.get("errors"), [])
                reopened = read_board(read_observation(reopen / "observation.sexp"))
                self.assertEqual(reopened.units, Units("mm", 4))
                self.assertEqual(reopened.routing.routes[0].segments[0].geometry, expected)
                self.assertEqual(reopened.routing.routes[0].width, Decimal("0.0051"))

        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        self.assertEqual(content_digest(original), original_brd_digest)

    def test_mil3_to_mil2_negative_coordinate_rounding_reopens_native_geometry(self):
        root = ROOT / ".plaineda/native-tests" / f"negative-accuracy-decrease-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board negative-coordinate rounding evidence: {root}", flush=True)

        first = Point(Decimal("-1.115"), Decimal("-1.125"))
        second = Point(Decimal("-3.375"), Decimal("-4.25"))
        boundary = GeometryPath(
            (
                Line(Point(Decimal("-10"), Decimal("-10")), Point(Decimal("10"), Decimal("-10"))),
                Line(Point(Decimal("10"), Decimal("-10")), Point(Decimal("10"), Decimal("10"))),
                Line(Point(Decimal("10"), Decimal("10")), Point(Decimal("-10"), Decimal("10"))),
                Line(Point(Decimal("-10"), Decimal("10")), Point(Decimal("-10"), Decimal("-10"))),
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
            from_data(
                blank("Negative accuracy decrease", "board:negative-accuracy-decrease", "mil", 3)
            ),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=board_model.BoardLogical(nets=(board_model.Net("ACCURACY_TRACE"),)),
            copper=board_model.BoardCopper(
                shapes=(board_model.CopperShape("ACCURACY_TRACE", "TOP", boundary),)
            ),
            routing=board_model.BoardRouting(routes=(route,)),
        )
        original_source = write_source(authored, root / "mil3-source" / "board.toml")
        original_source_digest = content_digest(original_source.parent)
        port = AllegroBoardPort(Runtime.discover(timeout=240))
        original = engine.build(original_source, root / "mil3.brd", root / "state", port)
        original_brd_digest = content_digest(original)
        report_path = root / "state" / "extraction-reports" / "mil2.toml"

        extracted = engine.extract(
            original,
            root / "mil2-source",
            root / "state",
            port,
            accuracy=2,
            report_output=report_path,
        )

        expected = Line(
            Point(Decimal("-1.12"), Decimal("-1.12")),
            Point(Decimal("-3.38"), Decimal("-4.25")),
        )

        def endpoints(line: Line) -> set[tuple[Decimal, Decimal]]:
            return {
                (line.start.x, line.start.y),
                (line.end.x, line.end.y),
            }

        actual = load(extracted).value
        self.assertEqual(actual.units, Units("mil", 2))
        self.assertEqual(
            endpoints(actual.routing.routes[0].segments[0].geometry),
            endpoints(expected),
        )
        self.assertEqual(actual.routing.routes[0].width, Decimal("0.2"))
        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        self.assertEqual(content_digest(original), original_brd_digest)
        self.assertTrue(report_path.is_file())
        source_text = extracted.read_text(encoding="utf-8").lower()
        for shadow_key in (
            "original_units",
            "original_accuracy",
            "native_units",
            "native_accuracy",
        ):
            self.assertNotIn(shadow_key, source_text)

        with report_path.open("rb") as stream:
            report = tomllib.load(stream, parse_float=Decimal)
        self.assertEqual(
            (
                report["source_units"],
                report["source_accuracy"],
                report["target_units"],
                report["target_accuracy"],
            ),
            ("mil", 3, "mil", 2),
        )
        owner = "routing.routes[index=0,net=ACCURACY_TRACE]"
        rows = {row["field"]: row for row in report["conversions"] if row["owner"] == owner}
        self.assertEqual(
            set(rows),
            {
                "segments[0].geometry.start.x",
                "segments[0].geometry.start.y",
                "segments[0].geometry.end.x",
                "segments[0].geometry.end.y",
                "width",
            },
        )
        self.assertCountEqual(
            [
                (row["observed"], row["emitted"], row["difference_mm"], row["quantized"])
                for field, row in rows.items()
                if field != "width"
            ],
            [
                (Decimal("-1.115"), Decimal("-1.12"), Decimal("0.000127"), True),
                (Decimal("-1.125"), Decimal("-1.12"), Decimal("0.000127"), True),
                (Decimal("-3.375"), Decimal("-3.38"), Decimal("0.000127"), True),
                (Decimal("-4.25"), Decimal("-4.25"), Decimal("0"), False),
            ],
        )
        self.assertEqual(
            (
                rows["width"]["observed"],
                rows["width"]["emitted"],
                rows["width"]["difference_mm"],
                rows["width"]["quantized"],
            ),
            (Decimal("0.2"), Decimal("0.2"), Decimal("0"), False),
        )
        self.assertEqual(report["quantized_fields"], 3)

        proof_dirs = list((root / "state" / "transactions").glob("*/proof/generation-1"))
        self.assertEqual(len(proof_dirs), 1)
        proof = proof_dirs[0].parent
        for generation in (1, 2):
            with self.subTest(generation=generation):
                reopen = proof / f"generation-{generation}" / "reopen" / "independent"
                execution = json.loads((reopen / "execution.json").read_text(encoding="utf-8"))
                self.assertEqual(execution.get("returncode"), 0)
                self.assertEqual(execution.get("errors"), [])
                reopened = read_board(read_observation(reopen / "observation.sexp"))
                self.assertEqual(reopened.units, Units("mil", 2))
                self.assertEqual(
                    endpoints(reopened.routing.routes[0].segments[0].geometry),
                    endpoints(expected),
                )
                self.assertEqual(reopened.routing.routes[0].width, Decimal("0.2"))

        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        self.assertEqual(content_digest(original), original_brd_digest)

    def test_mil3_to_mil2_route_width_tie_rounds_half_even_and_reopens_natively(self):
        root = ROOT / ".plaineda/native-tests" / f"route-width-half-even-tie-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board route-width half-even tie evidence: {root}", flush=True)

        first = Point(Decimal("1"), Decimal("2"))
        second = Point(Decimal("3"), Decimal("4"))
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
            Decimal("0.205"),
            (board_model.RouteSegment(Line(first, second)),),
        )
        authored = replace(
            from_data(
                blank("Route width tie", "board:route-width-tie", "mil", 3)
            ),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=board_model.BoardLogical(nets=(board_model.Net("ACCURACY_TRACE"),)),
            copper=board_model.BoardCopper(
                shapes=(board_model.CopperShape("ACCURACY_TRACE", "TOP", boundary),)
            ),
            routing=board_model.BoardRouting(routes=(route,)),
        )
        original_source = write_source(authored, root / "mil3-source" / "board.toml")
        original_source_digest = content_digest(original_source.parent)
        port = AllegroBoardPort(Runtime.discover(timeout=240))
        original = engine.build(original_source, root / "mil3.brd", root / "state", port)
        original_brd_digest = content_digest(original)

        source_observation = port.inspect_native(original, root / "source-native-observation")
        self.assertEqual(source_observation.board.units, Units("mil", 3))
        self.assertEqual(source_observation.board.routing.routes[0].width, Decimal("0.205"))
        self.assertEqual(
            source_observation.board.routing.routes[0].segments[0].geometry,
            Line(first, second),
        )

        report_path = root / "state" / "extraction-reports" / "mil2.toml"
        extracted = engine.extract(
            original,
            root / "mil2-source",
            root / "state",
            port,
            accuracy=2,
            report_output=report_path,
        )

        expected = Line(first, second)

        def endpoints(line: Line) -> set[tuple[Decimal, Decimal]]:
            return {
                (line.start.x, line.start.y),
                (line.end.x, line.end.y),
            }

        actual = load(extracted).value
        self.assertEqual(actual.units, Units("mil", 2))
        self.assertEqual(
            endpoints(actual.routing.routes[0].segments[0].geometry),
            endpoints(expected),
        )
        self.assertEqual(actual.routing.routes[0].width, Decimal("0.20"))
        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        self.assertEqual(content_digest(original), original_brd_digest)
        self.assertTrue(report_path.is_file())
        source_text = extracted.read_text(encoding="utf-8").lower()
        for shadow_key in (
            "original_units",
            "original_accuracy",
            "native_units",
            "native_accuracy",
        ):
            self.assertNotIn(shadow_key, source_text)

        with report_path.open("rb") as stream:
            report = tomllib.load(stream, parse_float=Decimal)
        self.assertEqual(
            (
                report["source_units"],
                report["source_accuracy"],
                report["target_units"],
                report["target_accuracy"],
            ),
            ("mil", 3, "mil", 2),
        )
        owner = "routing.routes[index=0,net=ACCURACY_TRACE]"
        rows = {row["field"]: row for row in report["conversions"] if row["owner"] == owner}
        self.assertEqual(
            set(rows),
            {
                "segments[0].geometry.start.x",
                "segments[0].geometry.start.y",
                "segments[0].geometry.end.x",
                "segments[0].geometry.end.y",
                "width",
            },
        )
        for field, value in (
            ("segments[0].geometry.start.x", Decimal("1")),
            ("segments[0].geometry.start.y", Decimal("2")),
            ("segments[0].geometry.end.x", Decimal("3")),
            ("segments[0].geometry.end.y", Decimal("4")),
        ):
            with self.subTest(field=field):
                row = rows[field]
                self.assertEqual((row["observed"], row["emitted"]), (value, value))
                self.assertEqual(row["difference_mm"], Decimal("0"))
                self.assertFalse(row["quantized"])

        self.assertEqual(
            (
                rows["width"]["observed"],
                rows["width"]["emitted"],
                rows["width"]["difference_mm"],
                rows["width"]["quantized"],
                rows["width"]["quantization_rounding"],
                rows["width"]["quantization_evidence"],
            ),
            (
                Decimal("0.205"),
                Decimal("0.20"),
                Decimal("0.000127"),
                True,
                "ROUND_HALF_EVEN",
                "footprint/units.adoc#policy-a-half-even",
            ),
        )
        self.assertEqual(report["quantized_fields"], 1)

        proof_dirs = list((root / "state" / "transactions").glob("*/proof/generation-1"))
        self.assertEqual(len(proof_dirs), 1)
        proof = proof_dirs[0].parent
        for generation in (1, 2):
            with self.subTest(generation=generation):
                reopen = proof / f"generation-{generation}" / "reopen" / "independent"
                execution = json.loads((reopen / "execution.json").read_text(encoding="utf-8"))
                self.assertEqual(execution.get("returncode"), 0)
                self.assertEqual(execution.get("errors"), [])
                reopened = read_board(read_observation(reopen / "observation.sexp"))
                self.assertEqual(reopened.units, Units("mil", 2))
                self.assertEqual(
                    endpoints(reopened.routing.routes[0].segments[0].geometry),
                    endpoints(expected),
                )
                self.assertEqual(reopened.routing.routes[0].width, Decimal("0.20"))

        self.assertEqual(content_digest(original_source.parent), original_source_digest)
        self.assertEqual(content_digest(original), original_brd_digest)

    def test_mil3_to_mil2_pad_hole_via_and_layer_owners_reopen_natively(self):
        root = ROOT / ".plaineda/native-tests" / f"pad-hole-via-technology-units-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board pad/hole/via/technology unit evidence: {root}", flush=True)

        authored = unit_conversion_via_board()
        original_source = write_source(authored, root / "mil3-source" / "board.toml")
        source_digest = content_digest(original_source.parent)
        port = AllegroBoardPort(Runtime.discover(timeout=240))
        original = engine.build(original_source, root / "mil3.brd", root / "state", port)
        original_digest = content_digest(original)

        def top_regular_pad(recipe):
            return next(
                item
                for item in recipe.pads
                if item.selector == "TOP" and item.category == "REGULAR"
            )

        observed = port.inspect_native(original, root / "source-native-observation").board
        observed_recipe = next(item for item in observed.padstacks if item.name == "BOARD_THROUGH")
        observed_via = next(item for item in observed.routing.vias if item.net == "SIG_B")
        observed_top = next(item for item in observed.technology.layers if item.name == "TOP")
        observed_pad = top_regular_pad(observed_recipe)
        self.assertEqual(observed.units, Units("mil", 3))
        self.assertEqual(
            (observed_recipe.drill.width, observed_recipe.drill.height),
            (Decimal(".205"), Decimal(".205")),
        )
        self.assertEqual(
            (observed_pad.width, observed_pad.height),
            (Decimal(".205"), Decimal(".205")),
        )
        self.assertEqual(observed_via.at, Point(Decimal("30.205"), Decimal("15.125")))
        self.assertEqual(observed_top.thickness, Decimal(".205"))

        report_path = root / "state" / "extraction-reports" / "mil2-owners.toml"
        extracted = engine.extract(
            original,
            root / "mil2-source",
            root / "state",
            port,
            accuracy=2,
            report_output=report_path,
        )
        converted = load(extracted).value
        converted_recipe = next(
            item for item in converted.padstacks if item.name == "BOARD_THROUGH"
        )
        converted_via = next(item for item in converted.routing.vias if item.net == "SIG_B")
        converted_top = next(item for item in converted.technology.layers if item.name == "TOP")
        converted_pad = top_regular_pad(converted_recipe)
        self.assertEqual(converted.units, Units("mil", 2))
        self.assertEqual(
            (converted_recipe.drill.width, converted_recipe.drill.height),
            (Decimal(".20"), Decimal(".20")),
        )
        self.assertEqual(
            (converted_pad.width, converted_pad.height),
            (Decimal(".20"), Decimal(".20")),
        )
        self.assertEqual(converted_via.at, Point(Decimal("30.20"), Decimal("15.12")))
        self.assertEqual(converted_top.thickness, Decimal(".20"))
        self.assertEqual(content_digest(original_source.parent), source_digest)
        self.assertEqual(content_digest(original), original_digest)

        source_text = extracted.read_text(encoding="utf-8").lower()
        for shadow_key in (
            "original_units",
            "original_accuracy",
            "native_units",
            "native_accuracy",
        ):
            self.assertNotIn(shadow_key, source_text)
        with report_path.open("rb") as stream:
            report = tomllib.load(stream, parse_float=Decimal)
        self.assertEqual(
            (
                report["source_units"],
                report["source_accuracy"],
                report["target_units"],
                report["target_accuracy"],
            ),
            ("mil", 3, "mil", 2),
        )
        owner_fields = {
            ("padstacks.padstack[name=BOARD_THROUGH]", "drill.width"): (
                Decimal(".205"),
                Decimal(".20"),
            ),
            ("padstacks.padstack[name=BOARD_THROUGH]", "drill.height"): (
                Decimal(".205"),
                Decimal(".20"),
            ),
            ("padstacks.padstack[name=BOARD_THROUGH]", "pads[TOP:REGULAR].width"): (
                Decimal(".205"),
                Decimal(".20"),
            ),
            ("padstacks.padstack[name=BOARD_THROUGH]", "pads[TOP:REGULAR].height"): (
                Decimal(".205"),
                Decimal(".20"),
            ),
            ("routing.vias[index=1,net=SIG_B]", "at.x"): (
                Decimal("30.205"),
                Decimal("30.20"),
            ),
            ("routing.vias[index=1,net=SIG_B]", "at.y"): (
                Decimal("15.125"),
                Decimal("15.12"),
            ),
            ("technology.layers[TOP]", "thickness"): (Decimal(".205"), Decimal(".20")),
        }
        rows = {
            (row["owner"], row["field"]): row
            for row in report["conversions"]
            if row["quantized"]
        }
        self.assertEqual(set(rows), set(owner_fields))
        self.assertEqual(report["quantized_fields"], 7)
        for key, (observed_value, emitted_value) in owner_fields.items():
            with self.subTest(owner=key[0], field=key[1]):
                row = rows[key]
                self.assertEqual((row["observed"], row["emitted"]), (observed_value, emitted_value))
                self.assertEqual(row["difference_mm"], Decimal(".000127"))
                self.assertEqual(row["quantization_rounding"], "ROUND_HALF_EVEN")
                self.assertEqual(
                    row["quantization_evidence"], "footprint/units.adoc#policy-a-half-even"
                )

        proof_dirs = list((root / "state" / "transactions").glob("*/proof/generation-1"))
        self.assertEqual(len(proof_dirs), 1)
        proof = proof_dirs[0].parent
        for generation in (1, 2):
            with self.subTest(generation=generation):
                reopen = proof / f"generation-{generation}" / "reopen" / "independent"
                execution = json.loads((reopen / "execution.json").read_text(encoding="utf-8"))
                self.assertEqual(execution.get("returncode"), 0)
                self.assertEqual(execution.get("errors"), [])
                observation = read_observation(reopen / "observation.sexp")
                reopened = read_board(observation)
                recipe = next(item for item in reopened.padstacks if item.name == "BOARD_THROUGH")
                via = next(item for item in reopened.routing.vias if item.net == "SIG_B")
                top = next(
                    item
                    for item in read_technology_layers(observation).layers
                    if item.name == "TOP"
                )
                pad = top_regular_pad(recipe)
                self.assertEqual(reopened.units, Units("mil", 2))
                self.assertEqual(
                    (recipe.drill.width, recipe.drill.height),
                    (Decimal(".20"), Decimal(".20")),
                )
                self.assertEqual(
                    (pad.width, pad.height),
                    (Decimal(".20"), Decimal(".20")),
                )
                self.assertEqual(via.at, Point(Decimal("30.20"), Decimal("15.12")))
                self.assertEqual(top.thickness, Decimal(".20"))
        self.assertEqual(content_digest(original_source.parent), source_digest)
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
        parent = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = parent / str(uuid4())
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

    def test_mil3_to_mil2_top_layer_decimal_tie_reopens_without_float(self):
        configured_root = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        test_root = (
            Path(configured_root)
            if configured_root
            else ROOT / ".plaineda/native-tests"
        )
        root = test_root / f"decimal-tie-units-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board exact decimal tie evidence: {root}", flush=True)

        original_model = unit_conversion_via_board()
        technology = replace(
            original_model.technology,
            layers=tuple(
                replace(layer, thickness=Decimal(".215"))
                if layer.name == "TOP"
                else layer
                for layer in original_model.technology.layers
            ),
        )
        authored = replace(original_model, technology=technology)
        original_source = write_source(authored, root / "mil3-source" / "board.toml")
        source_digest = content_digest(original_source.parent)
        port = AllegroBoardPort(Runtime.discover(timeout=240))
        original = engine.build(original_source, root / "mil3.brd", root / "state", port)
        original_digest = content_digest(original)

        source_native = port.inspect_native(
            original, root / "source-native-observation"
        ).board
        source_top = next(
            layer for layer in source_native.technology.layers if layer.name == "TOP"
        )
        self.assertEqual(source_native.units, Units("mil", 3))
        self.assertEqual(source_top.thickness, Decimal(".215"))

        report_path = root / "state" / "extraction-reports" / "mil2-decimal-tie.toml"
        extracted = engine.extract(
            original,
            root / "mil2-source",
            root / "state",
            port,
            accuracy=2,
            report_output=report_path,
        )
        converted = load(extracted).value
        converted_top = next(
            layer for layer in converted.technology.layers if layer.name == "TOP"
        )
        self.assertEqual(converted.units, Units("mil", 2))
        self.assertEqual(converted_top.thickness, Decimal(".22"))

        with report_path.open("rb") as stream:
            report = tomllib.load(stream, parse_float=Decimal)
        rows = [
            row
            for row in report["conversions"]
            if row["owner"] == "technology.layers[TOP]" and row["field"] == "thickness"
        ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0]["observed"], rows[0]["emitted"]),
            (Decimal(".215"), Decimal(".22")),
        )
        self.assertEqual(rows[0]["quantization_rounding"], "ROUND_HALF_EVEN")
        self.assertEqual(rows[0]["difference_mm"], Decimal(".000127"))

        proof_dirs = list((root / "state" / "transactions").glob("*/proof/generation-1"))
        self.assertEqual(len(proof_dirs), 1)
        tx_root = proof_dirs[0].parents[1]
        for generation in (1, 2):
            with self.subTest(generation=generation):
                reopen = (
                    tx_root
                    / "proof"
                    / f"generation-{generation}"
                    / "reopen"
                    / "independent"
                )
                execution = json.loads(
                    (reopen / "execution.json").read_text(encoding="utf-8")
                )
                self.assertEqual(execution.get("returncode"), 0)
                self.assertEqual(execution.get("errors"), [])
                observation = read_observation(reopen / "observation.sexp")
                top = next(
                    layer
                    for layer in read_technology_layers(observation).layers
                    if layer.name == "TOP"
                )
                self.assertEqual(top.thickness, Decimal(".22"))

        self.assertEqual(content_digest(original_source.parent), source_digest)
        self.assertEqual(content_digest(original), original_digest)


if __name__ == "__main__":
    unittest.main()
