"""Bounded native Allegro unit-change characterization on disposable designs."""

from __future__ import annotations

import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal as D
from io import StringIO
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine as board_engine
from plaineda.board import model as board_model
from plaineda.board.source import blank as blank_board
from plaineda.board.source import from_data as board_from_data
from plaineda.board.source import write_source as write_board_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.cli import main
from plaineda.core.document import freeze, load, sequence, table
from plaineda.core.geometry import Circle as BoardCircle
from plaineda.core.geometry import Line
from plaineda.core.geometry import Point as BoardPoint
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.core.workspace import Workspace, initialize_workspace
from plaineda.footprint.artwork import (
    Artwork,
    Circle,
    Entity,
    Kind,
    Point,
)
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.shape_parameters import DynamicShapes, Hatch, Shapes
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.build import build as build_footprint
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read as read_native


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeUnitConversionTests(unittest.TestCase):
    def workspace(self, root: Path, *, units: str, accuracy: int) -> Workspace:
        workspace, _ = initialize_workspace(root / "workspace")
        project = workspace.root / workspace.paths.project / "xeon.toml"
        project.parent.mkdir(parents=True, exist_ok=True)
        project.write_text(
            'schema = "plaineda/project/1"\n'
            'name = "Xeon"\n'
            f'units = "{units}"\n'
            f"accuracy = {accuracy}\n",
            encoding="utf-8",
        )
        return workspace

    def footprint_native(
        self,
        root: Path,
        *,
        circle_x: str,
        settings: Settings | None = None,
        text_blocks: tuple[TextBlock, ...] = (),
    ) -> Path:
        source_units = Units("mm", 4)
        circle_layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        shape_layer = "ETCH/TOP"
        circle = Entity(
            EntityId("circle:unit-conversion"),
            Kind.CIRCLE,
            circle_layer,
            Circle(Point(D(circle_x), D("-50.8")), D("1.27")),
            D("0.0254"),
        )
        body = Entity(
            EntityId("shape:unit-conversion"),
            Kind.SHAPE,
            shape_layer,
            Circle(Point(D(0), D(0)), D("2.54")),
            filled=True,
        )
        hole = Entity(
            EntityId("void:unit-conversion"),
            Kind.VOID,
            shape_layer,
            Circle(Point(D("0.254"), D(0)), D("0.0254")),
            parent=body.id.value,
        )
        base = Sources.empty(
            EntityId("footprint:unit-conversion"), "Unit conversion", source_units
        )
        authored = replace(
            base,
            design=base.design.with_field(
                "extents",
                table(
                    freeze(
                        {
                            "min_x": D("-127"),
                            "min_y": D("-127"),
                            "max_x": D("127"),
                            "max_y": D("127"),
                        }
                    )
                ),
            ),
            artworks=(
                Artwork(circle_layer, source_units, (circle,), circle_layer),
                Artwork(shape_layer, source_units, (body, hole), shape_layer),
            ),
            settings=settings if settings is not None else base.settings,
            text_blocks=text_blocks,
        )
        footprint = authored.write(root / "authored", root / "build-state")
        runtime = Runtime.discover(timeout=240)
        built = build_footprint(
            footprint, root / "original.dra", root / "native-build-state", runtime
        )
        return built.output

    def test_board_public_conversion_uses_automatic_project_and_reopens(self):
        root = ROOT / ".plaineda/native-tests" / f"unit-conversion-board-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Native Board unit-conversion characterization: {root}", flush=True)

        source_units, target_units = Units("mm", 4), Units("mil", 4)
        workspace = self.workspace(root, units=target_units.name, accuracy=target_units.accuracy)
        start, end = BoardPoint(D("25.4"), D("25.4")), BoardPoint(D("50.8"), D("25.4"))
        authored = replace(
            board_from_data(blank_board("Unit conversion", "board:unit-conversion", "mm", 4)),
            technology=board_model.BoardTechnology(
                layers=(board_model.Layer("BOTTOM"), board_model.Layer("TOP"))
            ),
            logical=board_model.BoardLogical(nets=(board_model.Net("SIG_A"),)),
            copper=board_model.BoardCopper(
                shapes=(
                    board_model.CopperShape(
                        "SIG_A", "TOP", BoardCircle(start, D("2.54"))
                    ),
                )
            ),
            routing=board_model.BoardRouting(
                routes=(
                    board_model.Route(
                        "SIG_A",
                        "TOP",
                        D("0.254"),
                        (board_model.RouteSegment(Line(start, end)),),
                    ),
                )
            ),
        )
        self.assertEqual(authored.units, source_units)
        source = write_board_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        original = board_engine.build(
            source,
            root / "original.brd",
            root / "build-state",
            port,
        )
        original_digest = content_digest(original)
        destination = root / "converted.brd"
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(
                [
                    "convert",
                    str(original),
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ],
                checkout=ROOT,
            )
        self.assertEqual(code, 0, stdout.getvalue())
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["target_units"], target_units.name)
        self.assertEqual(result["target_accuracy"], target_units.accuracy)
        self.assertEqual(result["method"], "typed-source-rebuild-independent-reopen")
        self.assertTrue(destination.is_file())
        self.assertEqual(content_digest(original), original_digest)
        report = load(Path(result["report"]))
        conversion = table(report.require("conversion"))
        expected = convert_board_units(authored, target_units, source_only=True)
        self.assertEqual(conversion, expected.report_document(source_units, target_units))

    def test_footprint_public_conversion_overrides_project_unit_and_reopens(self):
        root = ROOT / ".plaineda/native-tests" / f"unit-conversion-footprint-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Native Footprint unit-conversion characterization: {root}", flush=True)

        source_units, target_units = Units("mm", 4), Units("mil", 2)
        workspace = self.workspace(root, units="mm", accuracy=target_units.accuracy)
        original = self.footprint_native(root, circle_x="25.4")
        original_digest = content_digest(original)

        converted = root / "converted.dra"
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(
                [
                    "convert",
                    str(original),
                    "--unit",
                    "mil",
                    "--output",
                    str(converted),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ],
                checkout=ROOT,
            )
        self.assertEqual(code, 0, stdout.getvalue())
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["target_units"], target_units.name)
        self.assertEqual(result["target_accuracy"], target_units.accuracy)
        self.assertEqual(
            result["method"], "native-allegro-unit-change-independent-reopen"
        )
        self.assertTrue(converted.is_file())
        self.assertEqual(content_digest(original), original_digest)
        report = load(Path(result["report"]))
        conversion = table(report.require("conversion"))
        self.assertEqual(conversion.require("source_units"), source_units.name)
        self.assertEqual(conversion.require("source_accuracy"), source_units.accuracy)
        self.assertEqual(conversion.require("target_units"), target_units.name)
        self.assertEqual(conversion.require("target_accuracy"), target_units.accuracy)
        rows = tuple(table(row) for row in sequence(conversion.require("conversions")))
        self.assertEqual(conversion.require("converted_fields"), len(rows))
        self.assertEqual(
            conversion.require("quantized_fields"),
            sum(bool(row.require("quantized")) for row in rows),
        )
        self.assertTrue(rows)
        for row in rows:
            self.assertTrue(row.require("owner"))
            self.assertTrue(row.require("field"))
            self.assertEqual(row.require("observed_unit"), source_units.name)
            self.assertEqual(row.require("emitted_unit"), target_units.name)
            self.assertIn("observed", dict(row.entries))
            self.assertIn("emitted", dict(row.entries))
            self.assertIn("difference_mm", dict(row.entries))

    def test_footprint_public_conversion_preserves_hatch_angle_and_text_block_indices(self):
        root = ROOT / ".plaineda/native-tests" / f"unit-conversion-dimensionless-{uuid4()}"
        root.mkdir(parents=True)
        print(
            f"Native Footprint dimensionless unit-conversion characterization: {root}",
            flush=True,
        )

        source_units, target_units = Units("mm", 4), Units("in", 4)
        workspace = self.workspace(root, units=target_units.name, accuracy=target_units.accuracy)
        hatch = Hatch(
            border_width=D("2.54"),
            line_width_1=D("0.254"),
            line_spacing_1=D("0.508"),
            line_angle_1=D("45"),
        )
        settings = Settings(shapes=Shapes(dynamic=DynamicShapes(hatch=hatch)))
        dimensions = (
            ("0.254", "0.508", "0.0254", "0.127", "0.254"),
            ("0.508", "0.762", "0.0508", "0.254", "0.508"),
            ("0.762", "1.016", "0.0762", "0.381", "0.762"),
        )
        blocks = tuple(
            TextBlock(
                EntityId(f"text-block:{number}"),
                number - 1,
                D(values[0]),
                D(values[1]),
                D(values[2]),
                D(values[3]),
                D(values[4]),
                f"UNIT_CONVERSION_{number}",
            )
            for number, values in enumerate(dimensions, start=1)
        )
        original = self.footprint_native(
            root, circle_x="25.4", settings=settings, text_blocks=blocks
        )
        original_digest = content_digest(original)

        converted = root / "converted.dra"
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(
                [
                    "convert",
                    str(original),
                    "--unit",
                    target_units.name,
                    "--accuracy",
                    str(target_units.accuracy),
                    "--output",
                    str(converted),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ],
                checkout=ROOT,
            )
        self.assertEqual(code, 0, stdout.getvalue())
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["target_units"], target_units.name)
        self.assertEqual(result["target_accuracy"], target_units.accuracy)
        self.assertEqual(
            result["method"], "native-allegro-unit-change-independent-reopen"
        )
        self.assertTrue(converted.is_file())
        self.assertNotEqual(converted.resolve(), original.resolve())
        self.assertEqual(content_digest(original), original_digest)

        report = load(Path(result["report"]))
        conversion = table(report.require("conversion"))
        self.assertEqual(conversion.require("source_units"), source_units.name)
        self.assertEqual(conversion.require("source_accuracy"), source_units.accuracy)
        self.assertEqual(conversion.require("target_units"), target_units.name)
        self.assertEqual(conversion.require("target_accuracy"), target_units.accuracy)
        self.assertEqual(conversion.require("quantized_fields"), 0)
        rows = tuple(table(row) for row in sequence(conversion.require("conversions")))
        by_location = {
            (str(row.require("owner")), str(row.require("field"))): row for row in rows
        }
        expected_dimensions = {
            ("parameters", "settings.shapes.dynamic.hatch.border_width"): D("0.1000"),
            ("parameters", "settings.shapes.dynamic.hatch.line_width_1"): D("0.0100"),
            ("parameters", "settings.shapes.dynamic.hatch.line_spacing_1"): D("0.0200"),
        }
        for index, expected in enumerate(
            (
                ("0.0100", "0.0200", "0.0010", "0.0050", "0.0100"),
                ("0.0200", "0.0300", "0.0020", "0.0100", "0.0200"),
                ("0.0300", "0.0400", "0.0030", "0.0150", "0.0300"),
            )
        ):
            for field, emitted in zip(
                ("width", "height", "line_width", "character_spacing", "line_spacing"),
                expected,
                strict=True,
            ):
                expected_dimensions[(
                    "parameters",
                    f"text_blocks[index={index}].{field}",
                )] = D(emitted)
        for location, emitted in expected_dimensions.items():
            row = by_location[location]
            self.assertEqual(row.require("emitted"), emitted)
            self.assertEqual(row.require("observed_unit"), source_units.name)
            self.assertEqual(row.require("emitted_unit"), target_units.name)
            self.assertFalse(row.require("quantized"))
        self.assertFalse(any(field.endswith(".line_angle_1") for _, field in by_location))
        self.assertFalse(any(field.endswith(".index") for _, field in by_location))

        runtime = Runtime.discover(timeout=240)
        observation = observe(converted, root / "independent-reopen", runtime)
        reopened = read_native(
            observation, EntityId("footprint:unit-conversion"), "Unit conversion"
        ).sources
        self.assertEqual(reopened.units, target_units)
        blocks_by_index = {block.index: block for block in reopened.text_blocks}
        self.assertTrue({0, 1, 2} <= blocks_by_index.keys())
        for index, expected in enumerate(
            (
                ("0.0100", "0.0200", "0.0010", "0.0050", "0.0100"),
                ("0.0200", "0.0300", "0.0020", "0.0100", "0.0200"),
                ("0.0300", "0.0400", "0.0030", "0.0150", "0.0300"),
            )
        ):
            block = blocks_by_index[index]
            self.assertEqual(block.name, f"UNIT_CONVERSION_{index + 1}")
            self.assertEqual(
                (
                    block.width,
                    block.height,
                    block.line_width,
                    block.character_spacing,
                    block.line_spacing,
                ),
                tuple(D(value) for value in expected),
            )
        self.assertIsNotNone(reopened.settings.shapes)
        assert reopened.settings.shapes is not None
        self.assertIsNotNone(reopened.settings.shapes.dynamic)
        assert reopened.settings.shapes.dynamic is not None
        self.assertIsNotNone(reopened.settings.shapes.dynamic.hatch)
        assert reopened.settings.shapes.dynamic.hatch is not None
        self.assertEqual(reopened.settings.shapes.dynamic.hatch.line_angle_1, D("45"))
        self.assertEqual(reopened.settings.shapes.dynamic.hatch.border_width, D("0.1000"))
        self.assertEqual(reopened.settings.shapes.dynamic.hatch.line_width_1, D("0.0100"))
        self.assertEqual(reopened.settings.shapes.dynamic.hatch.line_spacing_1, D("0.0200"))

    def test_native_dra_quantization_mismatch_fails_closed(self):
        root = ROOT / ".plaineda/native-tests" / f"unit-conversion-footprint-quantization-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Native DRA quantization refusal characterization: {root}", flush=True)

        target_units = Units("mil", 2)
        workspace = self.workspace(root, units="mm", accuracy=target_units.accuracy)
        original = self.footprint_native(root, circle_x="25.4002")
        original_digest = content_digest(original)
        destination = root / "converted.dra"
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(
                [
                    "convert",
                    str(original),
                    "--unit",
                    "mil",
                    "--output",
                    str(destination),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ],
                checkout=ROOT,
            )

        self.assertEqual(code, 1)
        self.assertIn("NATIVE_CONVERSION_UNACCOUNTED_CHANGE", stdout.getvalue())
        self.assertTrue(original.is_file())
        self.assertEqual(content_digest(original), original_digest)
        self.assertFalse(destination.exists())
        report_directory = workspace.root / workspace.paths.analysis / "unit-conversions"
        self.assertFalse(
            list(report_directory.glob("*.toml")) if report_directory.exists() else []
        )

    def test_footprint_public_in_place_conversion_reopens_before_replacement(self):
        root = ROOT / ".plaineda/native-tests" / f"unit-conversion-footprint-in-place-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Native DRA in-place publication characterization: {root}", flush=True)

        target_units = Units("mil", 2)
        workspace = self.workspace(root, units=target_units.name, accuracy=target_units.accuracy)
        source = self.footprint_native(root, circle_x="25.4")
        original_digest = content_digest(source)
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(
                [
                    "convert",
                    str(source),
                    "--workspace",
                    str(workspace.root),
                    "--json",
                ],
                checkout=ROOT,
            )

        self.assertEqual(code, 0, stdout.getvalue())
        result = json.loads(stdout.getvalue())
        self.assertTrue(result["in_place"])
        self.assertEqual(Path(result["output"]), source.resolve())
        self.assertEqual(result["target_units"], target_units.name)
        self.assertEqual(result["target_accuracy"], target_units.accuracy)
        self.assertNotEqual(content_digest(source), original_digest)
        self.assertTrue(Path(result["report"]).is_file())
