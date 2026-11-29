"""Exact Board-owned dimensional conversion and explicit unsupported areas."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.model import Board, BoardDesign, BoardTechnology, Layer, ShapePolicy
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, sequence, table
from plaineda.core.geometry import Arc, Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from tests.fixtures.board_component import component_board
from tests.fixtures.board_vias import unit_conversion_via_board, via_board
from tests.fixtures.csets import cset_conversion_loss_fixture
from tests.support import temporary_directory


class BoardUnitConversionTests(unittest.TestCase):
    @staticmethod
    def quarter_circle(center: Point, radius: Decimal) -> GeometryPath:
        points = (
            Point(center.x + radius, center.y),
            Point(center.x, center.y + radius),
            Point(center.x - radius, center.y),
            Point(center.x, center.y - radius),
        )
        return GeometryPath(
            tuple(
                Arc(points[index], points[(index + 1) % len(points)], center)
                for index in range(len(points))
            ),
            closed=True,
        )

    def board(self, *, width: str = "1.115", accuracy: int = 3) -> Board:
        return Board(
            EntityId("board:unit-test"),
            "Unit conversion",
            Units("mil", accuracy),
            technology=BoardTechnology(
                layers=(Layer("TOP", width=Decimal(width), conductivity=Decimal("5")),)
            ),
        )

    def test_policy_a_converts_a_layer_width_and_reports_physical_loss(self) -> None:
        source = self.board()

        converted = convert_board_units(source, Units("mm", 4))

        layer = converted.board.technology.layers[0]
        self.assertEqual(layer.width, Decimal("0.0283"))
        self.assertEqual(layer.conductivity, Decimal("5"))
        self.assertEqual(converted.board.units, Units("mm", 4))
        self.assertEqual(len(converted.report), 1)
        row = converted.report[0]
        self.assertEqual(row.owner, "technology.layers[TOP]")
        self.assertEqual(row.field, "width")
        self.assertEqual(row.observed, Decimal("1.115"))
        self.assertEqual(row.emitted, Decimal("0.0283"))
        self.assertEqual(row.difference_mm, Decimal("0.000021"))
        self.assertTrue(row.quantized)
        report = converted.report_document(source.units, converted.board.units)
        self.assertEqual(report.get("quantized_fields"), 1)
        self.assertEqual(report.get("schema"), "plaineda/length-conversion-report/1")
        rows = sequence(report.require("conversions"))
        self.assertEqual(len(rows), 1)
        serialized = table(rows[0])
        self.assertEqual(serialized.require("owner"), row.owner)
        self.assertEqual(serialized.require("field"), row.field)
        self.assertEqual(serialized.require("observed"), row.observed)
        self.assertEqual(serialized.require("observed_unit"), row.observed_units.name)
        self.assertEqual(serialized.require("emitted"), row.emitted)
        self.assertEqual(serialized.require("emitted_unit"), row.emitted_units.name)
        self.assertEqual(serialized.require("difference_mm"), row.difference_mm)
        self.assertEqual(serialized.require("count"), row.count)

    def test_mil_mm_mil_roundtrip_reports_loss_without_reversibility_metadata(self) -> None:
        original = self.board()

        with temporary_directory() as temporary:
            original_path = source.write_source(original, temporary / "original.toml")
            authored = source.load(original_path).value
            first = convert_board_units(authored, Units("mm", 4))
            first_report = first.report_document(authored.units, first.board.units)
            first_path = source.write_source(first.board, temporary / "mm4.toml")
            first_reopened = source.load(first_path).value
            second = convert_board_units(first_reopened, Units("mil", 3))
            second_report = second.report_document(first_reopened.units, second.board.units)
            second_path = source.write_source(second.board, temporary / "mil3.toml")
            final = source.load(second_path).value

        first_row = table(sequence(first_report.require("conversions"))[0])
        second_row = table(sequence(second_report.require("conversions"))[0])
        original_width = original.technology.layers[0].width
        final_width = final.technology.layers[0].width
        self.assertEqual(first.board.units, Units("mm", 4))
        self.assertEqual(first.board.technology.layers[0].width, Decimal("0.0283"))
        self.assertEqual(first_row.require("observed"), Decimal("1.115"))
        self.assertEqual(first_row.require("observed_unit"), "mil")
        self.assertEqual(first_row.require("emitted"), Decimal("0.0283"))
        self.assertEqual(first_row.require("emitted_unit"), "mm")
        self.assertEqual(first_row.require("difference_mm"), Decimal("0.000021"))
        self.assertTrue(first_row.require("quantized"))
        self.assertEqual(final.units, Units("mil", 3))
        self.assertEqual(final_width, Decimal("1.114"))
        self.assertNotEqual(final_width, original_width)
        self.assertEqual(second_row.require("observed"), Decimal("0.0283"))
        self.assertEqual(second_row.require("observed_unit"), "mm")
        self.assertEqual(second_row.require("emitted"), Decimal("1.114"))
        self.assertEqual(second_row.require("emitted_unit"), "mil")
        self.assertEqual(second_row.require("difference_mm"), Decimal("0.0000044"))
        self.assertTrue(second_row.require("quantized"))
        for document in (
            source.data(authored),
            source.data(first_reopened),
            source.data(final),
            first_report,
            second_report,
        ):
            serialized = str(document.entries).lower()
            for forbidden in (
                "reversible",
                "original_units",
                "original_accuracy",
                "native_accuracy",
            ):
                self.assertNotIn(forbidden, serialized)

    def test_accuracy_increase_preserves_representable_dimensions_and_coordinates(self) -> None:
        source = replace(
            self.board(width="1.234"),
            design=BoardDesign(origin=Point(Decimal("-2.345"), Decimal("0"))),
        )

        converted = convert_board_units(source, Units("mil", 4))

        self.assertEqual(converted.board.technology.layers[0].width, Decimal("1.234"))
        self.assertEqual(converted.board.design.origin, Point(Decimal("-2.345"), Decimal("0")))
        self.assertTrue(converted.report)
        self.assertFalse(any(row.quantized for row in converted.report))

    def test_accuracy_decrease_quantizes_negative_coordinates_and_reports_loss(self) -> None:
        source = replace(
            self.board(width="1.12"),
            design=BoardDesign(
                origin=Point(Decimal("-1.115"), Decimal("1.125")),
                reference=Point(Decimal("0"), Decimal("-1.125")),
            ),
        )

        converted = convert_board_units(source, Units("mil", 2))

        self.assertEqual(converted.board.units, Units("mil", 2))
        self.assertEqual(
            converted.board.design.origin,
            Point(Decimal("-1.12"), Decimal("1.12")),
        )
        self.assertEqual(
            converted.board.design.reference,
            Point(Decimal("0"), Decimal("-1.12")),
        )
        rows = {row.field: row for row in converted.report if row.owner == "design"}
        self.assertEqual(set(rows), {"origin.x", "origin.y", "reference.x", "reference.y"})
        for field, observed, emitted in (
            ("origin.x", Decimal("-1.115"), Decimal("-1.12")),
            ("origin.y", Decimal("1.125"), Decimal("1.12")),
            ("reference.x", Decimal("0"), Decimal("0")),
            ("reference.y", Decimal("-1.125"), Decimal("-1.12")),
        ):
            with self.subTest(field=field):
                row = rows[field]
                self.assertEqual(row.observed, observed)
                self.assertEqual(row.emitted, emitted)
                expected_difference = Decimal("0.000127") if observed != emitted else Decimal("0")
                self.assertEqual(row.difference_mm, expected_difference)
                self.assertEqual(row.quantized, observed != emitted)

        report = converted.report_document(source.units, converted.board.units)
        report_rows = {
            table(item).require("field"): table(item)
            for item in sequence(report.require("conversions"))
            if table(item).require("owner") == "design"
        }
        self.assertEqual(report.require("quantized_fields"), 3)
        self.assertEqual(report_rows["origin.x"].require("difference_mm"), Decimal("0.000127"))
        self.assertEqual(report_rows["reference.x"].require("difference_mm"), Decimal("0"))

    def test_mil3_to_mm4_quantizes_route_coordinates_and_reports_physical_loss(self) -> None:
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
        route = m.Route(
            "ACCURACY_TRACE",
            "TOP",
            Decimal("0.2"),
            (m.RouteSegment(Line(first, second)),),
        )
        original = replace(
            self.board(width="0.2"),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=m.BoardLogical(nets=(m.Net("ACCURACY_TRACE"),)),
            copper=m.BoardCopper(shapes=(m.CopperShape("ACCURACY_TRACE", "TOP", boundary),)),
            routing=m.BoardRouting(routes=(route,)),
        )

        converted = convert_board_units(original, Units("mm", 4))
        expected = Line(
            Point(Decimal("0.0283"), Decimal("0.0286")),
            Point(Decimal("0.0762"), Decimal("0.1016")),
        )
        self.assertEqual(converted.board.units, Units("mm", 4))
        self.assertEqual(converted.board.routing.routes[0].segments[0].geometry, expected)
        self.assertEqual(original.units, Units("mil", 3))
        self.assertEqual(original.routing.routes[0].segments[0].geometry, Line(first, second))

        owner = "routing.routes[index=0,net=ACCURACY_TRACE]"
        rows = {row.field: row for row in converted.report if row.owner == owner}
        expected_rows = {
            "segments[0].geometry.start.x": (
                Decimal("1.115"),
                Decimal("0.0283"),
                Decimal("0.000021"),
                True,
            ),
            "segments[0].geometry.start.y": (
                Decimal("1.125"),
                Decimal("0.0286"),
                Decimal("0.000025"),
                True,
            ),
            "segments[0].geometry.end.x": (Decimal("3"), Decimal("0.0762"), Decimal("0"), False),
            "segments[0].geometry.end.y": (Decimal("4"), Decimal("0.1016"), Decimal("0"), False),
            "width": (Decimal("0.2"), Decimal("0.0051"), Decimal("0.00002"), True),
        }
        self.assertEqual(set(rows), set(expected_rows))
        for field, expected_row in expected_rows.items():
            row = rows[field]
            self.assertEqual(
                (row.observed, row.emitted, row.difference_mm, row.quantized),
                expected_row,
                field,
            )

        report = converted.report_document(original.units, converted.board.units)
        report_rows = {
            table(item).require("field"): table(item)
            for item in sequence(report.require("conversions"))
            if table(item).require("owner") == owner
        }
        self.assertEqual(report.require("quantized_fields"), 3)
        self.assertEqual(
            report_rows["segments[0].geometry.start.x"].require("difference_mm"),
            Decimal("0.000021"),
        )
        self.assertEqual(
            report_rows["segments[0].geometry.start.y"].require("difference_mm"),
            Decimal("0.000025"),
        )

    def test_mil3_to_mm4_refuses_copper_arc_when_quantization_changes_radius(self) -> None:
        center = Point(Decimal("-0.999"), Decimal("-0.999"))
        boundary = self.quarter_circle(center, Decimal("0.005"))
        enclosing = Circle(center, Decimal("1"))
        cases = (
            (
                m.CopperShape("TOP_NET", "TOP", boundary),
                "copper.shapes[index=0,net=TOP_NET].boundary.segments[1]",
            ),
            (
                m.CopperShape("TOP_NET", "TOP", enclosing, voids=(boundary,)),
                "copper.shapes[index=0,net=TOP_NET].voids[0].segments[1]",
            ),
        )

        for shape, expected_location in cases:
            with self.subTest(owner=expected_location):
                authored = replace(
                    self.board(),
                    technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
                    logical=m.BoardLogical(nets=(m.Net("TOP_NET"),)),
                    copper=m.BoardCopper(shapes=(shape,)),
                )
                self.assertEqual(authored.units, Units("mil", 3))
                with self.assertRaises(PlainEDAError) as caught:
                    convert_board_units(authored, Units("mm", 4))

                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "BOARD_UNIT_CONVERSION_ARC_UNREPRESENTABLE",
                )
                self.assertEqual(caught.exception.diagnostic.location, expected_location)
                self.assertEqual(authored.copper.shapes[0], shape)

    def test_mil3_to_mm4_keeps_copper_arcs_exact_when_target_grid_represents_them(self) -> None:
        boundary = self.quarter_circle(Point(Decimal(0), Decimal(0)), Decimal("3"))
        authored = replace(
            self.board(),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=m.BoardLogical(nets=(m.Net("TOP_NET"),)),
            copper=m.BoardCopper(shapes=(m.CopperShape("TOP_NET", "TOP", boundary),)),
        )

        converted = convert_board_units(authored, Units("mm", 4))

        target = converted.board.copper.shapes[0].boundary
        self.assertIsInstance(target, GeometryPath)
        self.assertEqual(len(target.segments), 4)
        self.assertEqual(
            target,
            self.quarter_circle(Point(Decimal(0), Decimal(0)), Decimal("0.0762")),
        )
        for segment in target.segments:
            self.assertIsInstance(segment, Arc)
            start_radius_squared = (segment.start.x - segment.center.x) ** 2 + (
                segment.start.y - segment.center.y
            ) ** 2
            end_radius_squared = (segment.end.x - segment.center.x) ** 2 + (
                segment.end.y - segment.center.y
            ) ** 2
            self.assertEqual(start_radius_squared, end_radius_squared)
        self.assertEqual(converted.board.units, Units("mm", 4))
        self.assertEqual(authored.copper.shapes[0].boundary, boundary)

    def test_mm2_to_mm1_rejects_new_copper_void_tangency_and_preserves_source(self) -> None:
        def authored(center: str) -> Board:
            shape = m.CopperShape(
                "TOP_NET",
                "TOP",
                Circle(Point(Decimal(0), Decimal(0)), Decimal(5)),
                voids=(Circle(Point(Decimal(center), Decimal(0)), Decimal(2)),),
            )
            return replace(
                self.board(accuracy=2),
                units=Units("mm", 2),
                logical=m.BoardLogical(nets=(m.Net("TOP_NET"),)),
                copper=m.BoardCopper(shapes=(shape,)),
            )

        source_board = authored("2.96")
        source_shape = source_board.copper.shapes[0]
        for source_only in (False, True):
            with self.subTest(source_only=source_only):
                with self.assertRaises(PlainEDAError) as caught:
                    convert_board_units(source_board, Units("mm", 1), source_only=source_only)
                self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")
                self.assertEqual(source_board.copper.shapes[0], source_shape)

        converted = convert_board_units(authored("2.94"), Units("mm", 1))
        self.assertEqual(
            converted.board.copper.shapes[0].voids[0].center,
            Point(Decimal("2.9"), Decimal(0)),
        )
        self.assertTrue(any(row.quantized for row in converted.report))

    def test_mm2_to_mm1_checks_oblique_arc_void_clearance_after_rounding(self) -> None:
        start = Point(Decimal(9), Decimal(8))
        end = Point(Decimal(6), Decimal(11))
        hole = GeometryPath(
            (Arc(start, end, Point(Decimal(6), Decimal(8))), Line(end, start)),
            closed=True,
        )
        for radius in ("13.04", "13.06"):
            shape = m.CopperShape(
                "TOP_NET",
                "TOP",
                Circle(Point(Decimal(0), Decimal(0)), Decimal(radius)),
                voids=(hole,),
            )
            authored = replace(
                self.board(width="0.2", accuracy=2),
                units=Units("mm", 2),
                logical=m.BoardLogical(nets=(m.Net("TOP_NET"),)),
                copper=m.BoardCopper(shapes=(shape,)),
            )
            self.assertFalse(authored.routing.routes)
            self.assertFalse(authored.routing.vias)
            for source_only in (False, True):
                with self.subTest(radius=radius, source_only=source_only):
                    if radius == "13.04":
                        with self.assertRaises(PlainEDAError) as caught:
                            convert_board_units(authored, Units("mm", 1), source_only=source_only)
                        self.assertEqual(
                            caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID"
                        )
                        self.assertEqual(
                            caught.exception.diagnostic.location,
                            "copper.shapes[index=0,net=TOP_NET].voids[0]",
                        )
                    else:
                        converted = convert_board_units(
                            authored, Units("mm", 1), source_only=source_only
                        )
                        self.assertEqual(converted.board.units, Units("mm", 1))
                        target_shape = converted.board.copper.shapes[0]
                        self.assertEqual(
                            target_shape.boundary,
                            Circle(Point(Decimal(0), Decimal(0)), Decimal("13.1")),
                        )
                        self.assertEqual(target_shape.voids, (hole,))
                        rows = [
                            row
                            for row in converted.report
                            if row.owner == "copper.shapes[index=0,net=TOP_NET]"
                            and row.field == "boundary.radius"
                        ]
                        self.assertEqual(len(rows), 1)
                        row = rows[0]
                        self.assertEqual(row.observed, Decimal("13.06"))
                        self.assertEqual(row.emitted, Decimal("13.1"))
                        self.assertEqual(row.observed_units, Units("mm", 2))
                        self.assertEqual(row.emitted_units, Units("mm", 1))
                        self.assertEqual(row.difference_mm, Decimal("0.04"))
                        self.assertTrue(row.quantized)
                        self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                    self.assertEqual(authored.copper.shapes, (shape,))

    def test_mil3_to_mil2_quantizes_negative_route_coordinates_and_reports_loss(self) -> None:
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
        route = m.Route(
            "ACCURACY_TRACE",
            "TOP",
            Decimal("0.2"),
            (m.RouteSegment(Line(first, second)),),
        )
        original = replace(
            self.board(width="0.2"),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=m.BoardLogical(nets=(m.Net("ACCURACY_TRACE"),)),
            copper=m.BoardCopper(shapes=(m.CopperShape("ACCURACY_TRACE", "TOP", boundary),)),
            routing=m.BoardRouting(routes=(route,)),
        )

        converted = convert_board_units(original, Units("mil", 2))
        expected = Line(
            Point(Decimal("-1.12"), Decimal("-1.12")),
            Point(Decimal("-3.38"), Decimal("-4.25")),
        )
        self.assertEqual(converted.board.units, Units("mil", 2))
        self.assertEqual(converted.board.routing.routes[0].segments[0].geometry, expected)
        self.assertEqual(original.units, Units("mil", 3))
        self.assertEqual(original.routing.routes[0].segments[0].geometry, Line(first, second))

        owner = "routing.routes[index=0,net=ACCURACY_TRACE]"
        rows = {row.field: row for row in converted.report if row.owner == owner}
        expected_rows = {
            "segments[0].geometry.start.x": (
                Decimal("-1.115"),
                Decimal("-1.12"),
                Decimal("0.000127"),
                True,
            ),
            "segments[0].geometry.start.y": (
                Decimal("-1.125"),
                Decimal("-1.12"),
                Decimal("0.000127"),
                True,
            ),
            "segments[0].geometry.end.x": (
                Decimal("-3.375"),
                Decimal("-3.38"),
                Decimal("0.000127"),
                True,
            ),
            "segments[0].geometry.end.y": (Decimal("-4.25"), Decimal("-4.25"), Decimal("0"), False),
            "width": (Decimal("0.2"), Decimal("0.2"), Decimal("0"), False),
        }
        self.assertEqual(set(rows), set(expected_rows))
        for field, expected_row in expected_rows.items():
            row = rows[field]
            self.assertEqual(
                (row.observed, row.emitted, row.difference_mm, row.quantized),
                expected_row,
                field,
            )
        report = converted.report_document(original.units, converted.board.units)
        self.assertEqual(report.require("quantized_fields"), 3)

    def test_mil3_to_mil2_route_width_tie_uses_half_even_and_reports_owner_loss(self) -> None:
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
        route = m.Route(
            "ACCURACY_TRACE",
            "TOP",
            Decimal("0.205"),
            (m.RouteSegment(Line(first, second)),),
        )
        original = replace(
            self.board(width="0.2"),
            technology=BoardTechnology(layers=(Layer("TOP"), Layer("BOTTOM"))),
            logical=m.BoardLogical(nets=(m.Net("ACCURACY_TRACE"),)),
            copper=m.BoardCopper(shapes=(m.CopperShape("ACCURACY_TRACE", "TOP", boundary),)),
            routing=m.BoardRouting(routes=(route,)),
        )

        converted = convert_board_units(original, Units("mil", 2))
        self.assertEqual(converted.board.units, Units("mil", 2))
        self.assertEqual(converted.board.routing.routes[0].width, Decimal("0.20"))
        self.assertEqual(
            converted.board.routing.routes[0].segments[0].geometry,
            Line(first, second),
        )
        self.assertEqual(original.routing.routes[0].width, Decimal("0.205"))
        self.assertEqual(
            original.routing.routes[0].segments[0].geometry,
            Line(first, second),
        )

        owner = "routing.routes[index=0,net=ACCURACY_TRACE]"
        rows = {row.field: row for row in converted.report if row.owner == owner}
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
                self.assertEqual((row.observed, row.emitted), (value, value))
                self.assertEqual(row.difference_mm, Decimal("0"))
                self.assertFalse(row.quantized)

        width = rows["width"]
        self.assertEqual(
            (width.observed, width.emitted, width.difference_mm, width.quantized),
            (Decimal("0.205"), Decimal("0.20"), Decimal("0.000127"), True),
        )
        self.assertEqual(width.quantization_rounding, "ROUND_HALF_EVEN")
        self.assertEqual(
            width.quantization_evidence,
            "footprint/units.adoc#policy-a-half-even",
        )

        report = converted.report_document(original.units, converted.board.units)
        report_rows = {
            table(item).require("field"): table(item)
            for item in sequence(report.require("conversions"))
            if table(item).require("owner") == owner
        }
        self.assertEqual(report.require("quantized_fields"), 1)
        self.assertEqual(
            (
                report_rows["width"].require("observed"),
                report_rows["width"].require("emitted"),
                report_rows["width"].require("difference_mm"),
                report_rows["width"].require("quantized"),
                report_rows["width"].require("quantization_rounding"),
                report_rows["width"].require("quantization_evidence"),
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

    def test_preserves_electrical_delay_and_impedance_during_length_conversion(self) -> None:
        source = replace(
            self.board(),
            constraints=m.BoardConstraints(
                sets=(
                    m.ConstraintSet(
                        name="PHYSICAL",
                        family=m.ConstraintFamily.PHYSICAL,
                        minimum_width=Decimal("1.115"),
                    ),
                    m.ConstraintSet(
                        name="ELECTRICAL",
                        family=m.ConstraintFamily.ELECTRICAL,
                        maximum_delay=Decimal("9.7"),
                        relative_delay=Decimal("3.25"),
                        impedance=Decimal("50"),
                    ),
                )
            ),
        )

        converted = convert_board_units(source, Units("mm", 4))

        physical, electrical = converted.board.constraints.sets
        self.assertEqual(physical.minimum_width, Decimal("0.0283"))
        self.assertEqual(electrical.maximum_delay, Decimal("9.7"))
        self.assertEqual(electrical.relative_delay, Decimal("3.25"))
        self.assertEqual(electrical.impedance, Decimal("50"))

    def test_static_area_conversion_preserves_exact_square_unit_values(self) -> None:
        source = replace(
            self.board(),
            technology=BoardTechnology(
                shape_static=ShapePolicy(minimum_island_area=Decimal("0.25"))
            ),
        )

        converted = convert_board_units(source, Units("mm", 4))

        self.assertEqual(
            converted.board.technology.shape_static.minimum_island_area,
            Decimal("0.00016129"),
        )
        self.assertEqual(converted.report, ())
        self.assertEqual(source.technology.shape_static.minimum_island_area, Decimal("0.25"))

    def test_typed_length_properties_convert_for_every_direct_owner(self) -> None:
        authored = m.Property("BOARD_DISTANCE", Decimal("1.115"))
        definition = m.PropertyDefinition(
            "BOARD_DISTANCE",
            "REAL",
            ("design", "symbols", "pins", "nets", "vias"),
            units="mil",
            minimum=Decimal("1.115"),
            maximum=Decimal("2.345"),
        )
        with temporary_directory() as temporary:
            base = component_board(temporary)
            via_source = via_board()
            component = replace(
                base.placement.components[0],
                properties=(authored,),
                pin_overrides=(m.PinOverride("1", properties=(authored,)),),
            )
            net = replace(via_source.logical.nets[0], properties=(authored,))
            via = replace(via_source.routing.vias[0], properties=(authored,))
            source = replace(
                base,
                units=Units("mm", 4),
                technology=via_source.technology,
                properties=m.BoardProperties(
                    definitions=(definition,),
                    values=(authored,),
                    assignments=(m.PropertyAssignment(m.Target(net=net.name), (authored,)),),
                ),
                logical=replace(
                    via_source.logical,
                    nets=(net, *via_source.logical.nets[1:]),
                ),
                placement=replace(base.placement, components=(component,)),
                padstacks=via_source.padstacks,
                routing=replace(
                    via_source.routing,
                    vias=(via, *via_source.routing.vias[1:]),
                ),
            )

            converted = convert_board_units(source, Units("mm", 5)).board

        self.assertEqual(converted.properties.definitions[0].units, "mm")
        self.assertEqual(converted.units, Units("mm", 5))
        self.assertEqual(converted.properties.definitions[0].minimum, Decimal("0.02832"))
        self.assertEqual(converted.properties.values[0].value, Decimal("0.02832"))
        self.assertEqual(
            converted.properties.assignments[0].properties[0].value, Decimal("0.02832")
        )
        self.assertEqual(converted.logical.nets[0].properties[0].value, Decimal("0.02832"))
        self.assertEqual(converted.placement.components[0].properties[0].value, Decimal("0.02832"))
        self.assertEqual(
            converted.placement.components[0].pin_overrides[0].properties[0].value,
            Decimal("0.02832"),
        )
        self.assertEqual(converted.routing.vias[0].properties[0].value, Decimal("0.02832"))

    def test_board_cset_family_lengths_quantize_and_report_owner_losses(self) -> None:
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        authored = replace(
            self.board(),
            technology=BoardTechnology(layers=(Layer("TOP"),)),
            constraints=m.BoardConstraints(csets=cset_conversion_loss_fixture()),
        )

        converted = convert_board_units(authored, target_units)

        self.assertEqual(authored.units, source_units)
        self.assertEqual(converted.board.units, target_units)
        expected_values = {
            ("physical", "PHYSICAL_UNIT"): ("width_min", Decimal("0.20")),
            ("spacing", "SPACING_UNIT"): ("line_line", Decimal("0.20")),
            ("same_net", "SAMENET_UNIT"): ("shape_shape", Decimal("0.20")),
        }
        for cset in authored.constraints.csets:
            self.assertEqual(cset.rules[0].value, Decimal("0.205"))
        actual_values = {
            (cset.family, cset.name): (cset.rules[0].name, cset.rules[0].value)
            for cset in converted.board.constraints.csets
        }
        self.assertEqual(actual_values, expected_values)

        expected_rows = {
            ("constraints.cset[physical:PHYSICAL_UNIT]", "rules.width_min"),
            ("constraints.cset[spacing:SPACING_UNIT]", "rules.line_line"),
            ("constraints.cset[same_net:SAMENET_UNIT]", "rules.shape_shape"),
        }
        rows = {(row.owner, row.field): row for row in converted.report}
        self.assertEqual(set(rows), expected_rows)
        for key, row in rows.items():
            with self.subTest(owner=key[0], field=key[1]):
                self.assertEqual(
                    (row.observed, row.observed_units), (Decimal("0.205"), source_units)
                )
                self.assertEqual((row.emitted, row.emitted_units), (Decimal("0.20"), target_units))
                self.assertEqual(row.difference_mm, Decimal("0.000127"))
                self.assertEqual(row.count, 1)
                self.assertTrue(row.quantized)
                self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                self.assertEqual(
                    row.quantization_evidence,
                    "footprint/units.adoc#policy-a-half-even",
                )

        report = converted.report_document(source_units, target_units)
        serialized_rows = tuple(table(item) for item in sequence(report.require("conversions")))
        self.assertEqual(len(serialized_rows), 3)
        self.assertTrue(all(item.require("count") == 1 for item in serialized_rows))

    def test_board_global_spacing_bbvia_gap_quantizes_as_global_owner(self) -> None:
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        cset_name = "SPACING_GLOBAL_BBVIA_GAP"
        authored = replace(
            self.board(accuracy=3),
            technology=BoardTechnology(layers=(Layer("TOP"),)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_GLOBAL_BBVIA_CONVERSION",
                        csets=m.NetCSetAssignments(spacing=cset_name),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        cset_name,
                        "spacing",
                        rules=(ConstraintRule("bbvia_gap", Decimal("0.205")),),
                    ),
                )
            ),
        )

        with temporary_directory() as temporary:
            authored_path = source.write_source(authored, temporary / "authored/board.toml")
            authored_digest = content_digest(authored_path.parent)
            authored_read = source.load(authored_path).value
            converted = convert_board_units(authored_read, target_units)

            self.assertEqual(content_digest(authored_path.parent), authored_digest)
            self.assertEqual(converted.board.units, target_units)
            self.assertEqual(len(converted.report), 1)
            row = converted.report[0]
            self.assertEqual(row.owner, f"constraints.cset[spacing:{cset_name}]")
            self.assertEqual(row.field, "rules.bbvia_gap")
            self.assertEqual((row.observed, row.observed_units), (Decimal("0.205"), source_units))
            self.assertEqual((row.emitted, row.emitted_units), (Decimal("0.20"), target_units))
            self.assertEqual(row.difference_mm, Decimal("0.000127"))
            self.assertEqual(row.count, 1)
            self.assertTrue(row.quantized)
            self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
            self.assertEqual(
                row.quantization_evidence,
                "footprint/units.adoc#policy-a-half-even",
            )

            converted_path = source.write_source(
                converted.board, temporary / "converted/board.toml"
            )
            converted_read = source.load(converted_path).value
            (converted_cset,) = converted_read.constraints.csets
            self.assertEqual(converted_cset.rules, (ConstraintRule("bbvia_gap", Decimal("0.20")),))
            self.assertEqual(converted_cset.layers, ())
            self.assertEqual(
                converted_read.logical.nets[0].csets,
                m.NetCSetAssignments(spacing=cset_name),
            )
            self.assertEqual(content_digest(authored_path.parent), authored_digest)

    def test_board_physical_cset_layer_length_quantizes_and_reports_owner_loss(self) -> None:
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        authored = replace(
            self.board(),
            technology=BoardTechnology(layers=(Layer("TOP"),)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_LAYER_CONVERSION",
                        csets=m.NetCSetAssignments(physical="PHYSICAL_LAYER"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "PHYSICAL_LAYER",
                        "physical",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",),
                                (ConstraintRule("width_min", Decimal("0.205")),),
                            ),
                        ),
                    ),
                )
            ),
        )

        with temporary_directory() as temporary:
            authored_path = source.write_source(authored, temporary / "authored/board.toml")
            authored_digest = content_digest(authored_path.parent)
            converted = convert_board_units(source.load(authored_path).value, target_units)

            self.assertEqual(authored.units, source_units)
            self.assertEqual(
                authored.constraints.csets[0].layers[0].rules[0].value,
                Decimal("0.205"),
            )
            self.assertEqual(converted.board.units, target_units)
            self.assertEqual(
                converted.board.constraints.csets[0].layers[0].rules[0].value,
                Decimal("0.20"),
            )
            self.assertEqual(len(converted.report), 1)
            row = converted.report[0]
            self.assertEqual(row.owner, "constraints.cset[physical:PHYSICAL_LAYER]")
            self.assertEqual(row.field, "layers[0].width_min")
            self.assertEqual((row.observed, row.observed_units), (Decimal("0.205"), source_units))
            self.assertEqual((row.emitted, row.emitted_units), (Decimal("0.20"), target_units))
            self.assertEqual(row.difference_mm, Decimal("0.000127"))
            self.assertEqual(row.count, 1)
            self.assertTrue(row.quantized)
            self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
            self.assertEqual(
                row.quantization_evidence,
                "footprint/units.adoc#policy-a-half-even",
            )

            converted_path = source.write_source(
                converted.board, temporary / "converted/board.toml"
            )
            report_path = temporary / "conversion-report.toml"
            report_path.write_text(
                dumps(converted.report_document(source_units, target_units)),
                encoding="utf-8",
                newline="\n",
            )
            self.assertTrue(converted_path.is_file())
            self.assertTrue(report_path.is_file())
            self.assertEqual(content_digest(authored_path.parent), authored_digest)

    def test_board_spacing_and_samenet_layer_lengths_report_separately(self) -> None:
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        authored = replace(
            self.board(accuracy=3),
            technology=BoardTechnology(layers=(Layer("TOP"),)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_LAYER_CONVERSION",
                        csets=m.NetCSetAssignments(
                            spacing="SPACING_LAYER",
                            same_net="SAMENET_LAYER",
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "SPACING_LAYER",
                        "spacing",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",), (ConstraintRule("line_line", Decimal("0.205")),)
                            ),
                        ),
                    ),
                    CSet(
                        "SAMENET_LAYER",
                        "same_net",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",), (ConstraintRule("shape_shape", Decimal("0.205")),)
                            ),
                        ),
                    ),
                )
            ),
        )
        expected = {
            "constraints.cset[spacing:SPACING_LAYER]": (
                "layers[0].line_line",
                "line_line",
            ),
            "constraints.cset[same_net:SAMENET_LAYER]": (
                "layers[0].shape_shape",
                "shape_shape",
            ),
        }

        with temporary_directory() as temporary:
            authored_path = source.write_source(authored, temporary / "authored/board.toml")
            authored_digest = content_digest(authored_path.parent)
            authored_read = source.load(authored_path).value
            converted = convert_board_units(authored_read, target_units)
            self.assertEqual(content_digest(authored_path.parent), authored_digest)
            self.assertEqual(converted.board.units, target_units)

            rows = [row for row in converted.report if row.owner.startswith("constraints.cset[")]
            self.assertEqual(len(rows), 2)
            self.assertEqual(
                {(row.owner, row.field) for row in rows},
                {(owner, field) for owner, (field, _) in expected.items()},
            )
            for row in rows:
                with self.subTest(owner=row.owner, field=row.field):
                    self.assertEqual(
                        (row.observed, row.observed_units),
                        (Decimal("0.205"), source_units),
                    )
                    self.assertEqual(
                        (row.emitted, row.emitted_units),
                        (Decimal("0.20"), target_units),
                    )
                    self.assertEqual(row.difference_mm, Decimal("0.000127"))
                    self.assertEqual(row.count, 1)
                    self.assertTrue(row.quantized)
                    self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                    self.assertEqual(
                        row.quantization_evidence,
                        "footprint/units.adoc#policy-a-half-even",
                    )

            converted_path = source.write_source(
                converted.board, temporary / "converted/board.toml"
            )
            converted_read = source.load(converted_path).value
            actual_csets = {
                (cset.family, cset.name): {
                    (rule.name, layer): rule.value
                    for group in cset.layers
                    for layer in group.names
                    for rule in group.rules
                }
                for cset in converted_read.constraints.csets
            }
            self.assertEqual(
                actual_csets,
                {
                    ("spacing", "SPACING_LAYER"): {("line_line", "TOP"): Decimal("0.20")},
                    ("same_net", "SAMENET_LAYER"): {("shape_shape", "TOP"): Decimal("0.20")},
                },
            )
            self.assertEqual(
                converted_read.logical.nets[0].csets,
                m.NetCSetAssignments(spacing="SPACING_LAYER", same_net="SAMENET_LAYER"),
            )
            self.assertEqual(content_digest(authored_path.parent), authored_digest)

    def test_board_remaining_physical_and_spacing_layer_lengths_report_individually(self) -> None:
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        physical_name = "PHYSICAL_LAYER_REMAINING"
        spacing_name = "SPACING_LAYER_REMAINING"
        physical_fields = (
            "width_max",
            "dp_neck_gap",
            "dp_primary_gap",
            "neckwidth_min",
            "necklength_max",
        )
        authored = replace(
            self.board(accuracy=3),
            technology=BoardTechnology(layers=(Layer("TOP"),)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_LAYER_CONVERSION",
                        csets=m.NetCSetAssignments(
                            physical=physical_name,
                            spacing=spacing_name,
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        physical_name,
                        "physical",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",),
                                tuple(
                                    ConstraintRule(field, Decimal("0.205"))
                                    for field in physical_fields
                                ),
                            ),
                        ),
                    ),
                    CSet(
                        spacing_name,
                        "spacing",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",),
                                (ConstraintRule("shape_shape", Decimal("0.205")),),
                            ),
                        ),
                    ),
                )
            ),
        )
        expected = {
            (
                f"constraints.cset[physical:{physical_name}]",
                f"layers[0].{field}",
            )
            for field in physical_fields
        } | {
            (
                f"constraints.cset[spacing:{spacing_name}]",
                "layers[0].shape_shape",
            )
        }

        with temporary_directory() as temporary:
            authored_path = source.write_source(authored, temporary / "authored/board.toml")
            authored_digest = content_digest(authored_path.parent)
            authored_read = source.load(authored_path).value
            converted = convert_board_units(authored_read, target_units)

            self.assertEqual(content_digest(authored_path.parent), authored_digest)
            self.assertEqual(converted.board.units, target_units)
            rows = [row for row in converted.report if row.owner.startswith("constraints.cset[")]
            self.assertEqual(len(rows), 6)
            self.assertEqual({(row.owner, row.field) for row in rows}, expected)
            for row in rows:
                with self.subTest(owner=row.owner, field=row.field):
                    self.assertEqual(
                        (row.observed, row.observed_units),
                        (Decimal("0.205"), source_units),
                    )
                    self.assertEqual(
                        (row.emitted, row.emitted_units),
                        (Decimal("0.20"), target_units),
                    )
                    self.assertEqual(row.difference_mm, Decimal("0.000127"))
                    self.assertEqual(row.count, 1)
                    self.assertTrue(row.quantized)
                    self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                    self.assertEqual(
                        row.quantization_evidence,
                        "footprint/units.adoc#policy-a-half-even",
                    )

            converted_path = source.write_source(
                converted.board, temporary / "converted/board.toml"
            )
            converted_read = source.load(converted_path).value
            actual = {
                (cset.family, cset.name): {
                    (rule.name, layer): rule.value
                    for group in cset.layers
                    for layer in group.names
                    for rule in group.rules
                }
                for cset in converted_read.constraints.csets
            }
            self.assertEqual(
                actual,
                {
                    ("physical", physical_name): {
                        (field, "TOP"): Decimal("0.20") for field in physical_fields
                    },
                    ("spacing", spacing_name): {("shape_shape", "TOP"): Decimal("0.20")},
                },
            )
            self.assertEqual(
                converted_read.logical.nets[0].csets,
                m.NetCSetAssignments(physical=physical_name, spacing=spacing_name),
            )
            self.assertEqual(content_digest(authored_path.parent), authored_digest)

    def test_routes_vias_and_board_padstack_dimensions_convert_as_lengths(self) -> None:
        source = via_board()

        converted = convert_board_units(source, Units("mil", 3))

        self.assertEqual(converted.board.routing.routes[0].width, Decimal("7.874"))
        self.assertEqual(
            converted.board.routing.routes[0].segments[0].geometry.start,
            Point(Decimal("393.701"), Decimal("393.701")),
        )
        self.assertEqual(
            converted.board.routing.vias[0].at,
            Point(Decimal("393.701"), Decimal("393.701")),
        )
        self.assertEqual(converted.board.padstacks[0].drill.width, Decimal("11.811"))
        self.assertTrue(converted.report)

    def test_mil3_to_mil2_pad_hole_via_and_layer_owners_report_each_tie(self) -> None:
        source = unit_conversion_via_board()

        converted = convert_board_units(source, Units("mil", 2))
        board = converted.board
        recipe = next(item for item in board.padstacks if item.name == "BOARD_THROUGH")
        via = next(item for item in board.routing.vias if item.net == "SIG_B")
        top = next(item for item in board.technology.layers if item.name == "TOP")
        pad = next(
            item for item in recipe.pads if item.selector == "TOP" and item.category == "REGULAR"
        )

        self.assertEqual(recipe.drill.width, Decimal(".20"))
        self.assertEqual(recipe.drill.height, Decimal(".20"))
        self.assertEqual(
            (pad.width, pad.height),
            (Decimal(".20"), Decimal(".20")),
        )
        self.assertEqual(via.at, Point(Decimal("30.20"), Decimal("15.12")))
        self.assertEqual(top.thickness, Decimal(".20"))

        owner_fields = {
            ("padstacks.padstack[name=BOARD_THROUGH]", "drill.diameter"): (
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
        rows = {(row.owner, row.field): row for row in converted.report if row.quantized}
        self.assertEqual(set(rows), set(owner_fields))
        for key, expected in owner_fields.items():
            with self.subTest(owner=key[0], field=key[1]):
                row = rows[key]
                self.assertEqual((row.observed, row.emitted), expected)
                self.assertEqual(row.difference_mm, Decimal(".000127"))
                self.assertTrue(row.quantized)
                self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                self.assertEqual(
                    row.quantization_evidence, "footprint/units.adoc#policy-a-half-even"
                )

        report = converted.report_document(source.units, board.units)
        self.assertEqual(report.get("quantized_fields"), 6)

    def test_unit_conversion_converts_owned_embedded_package_extents(self) -> None:
        with temporary_directory() as temporary:
            source = component_board(temporary)
            target = Units("mil", 3)

            converted = convert_board_units(source, target)

        result = converted.board.footprints[0].footprint
        self.assertEqual(result.units, target)
        after = table(result.section("design").require("extents"))
        expected_extents = {
            "min_x": Decimal("-393.701"),
            "min_y": Decimal("-393.701"),
            "max_x": Decimal("393.701"),
            "max_y": Decimal("393.701"),
        }
        for field, expected in expected_extents.items():
            with self.subTest(field=field):
                self.assertEqual(after.require(field), expected)
        self.assertTrue(
            any(
                row.owner == f"footprints[id={source.footprints[0].id.value}].design"
                and row.field.startswith("extents.")
                for row in converted.report
            )
        )

    def test_nested_module_and_via_structure_dimensions_convert_and_roundtrip(self) -> None:
        source_board = replace(
            unit_conversion_via_board(),
            module_definitions=(
                m.ModuleDefinition(
                    EntityId("module:power"),
                    logical=m.BoardLogical(nets=(m.Net("MODULE_NET"),)),
                    routing=m.BoardRouting(
                        routes=(
                            m.Route(
                                "MODULE_NET",
                                "TOP",
                                Decimal(".205"),
                                (
                                    m.RouteSegment(
                                        Line(
                                            Point(Decimal(".205"), Decimal(".405")),
                                            Point(Decimal("1.205"), Decimal(".405")),
                                        )
                                    ),
                                ),
                            ),
                        )
                    ),
                    copper=m.BoardCopper(
                        shapes=(
                            m.CopperShape(
                                "MODULE_NET",
                                "TOP",
                                GeometryPath(
                                    (
                                        Line(
                                            Point(Decimal(".205"), Decimal(".405")),
                                            Point(Decimal("1.205"), Decimal(".405")),
                                        ),
                                        Line(
                                            Point(Decimal("1.205"), Decimal(".405")),
                                            Point(Decimal("1.205"), Decimal("1.405")),
                                        ),
                                        Line(
                                            Point(Decimal("1.205"), Decimal("1.405")),
                                            Point(Decimal(".205"), Decimal("1.405")),
                                        ),
                                        Line(
                                            Point(Decimal(".205"), Decimal("1.405")),
                                            Point(Decimal(".205"), Decimal(".405")),
                                        ),
                                    ),
                                    closed=True,
                                ),
                            ),
                        )
                    ),
                    drawing=m.BoardDrawing(
                        texts=(
                            m.Text(
                                "MOD",
                                Point(Decimal(".205"), Decimal(".405")),
                                "TOP",
                                Decimal(".205"),
                                width=Decimal(".105"),
                            ),
                        )
                    ),
                ),
            ),
            via_structure_definitions=(
                m.ViaStructureDefinition(
                    EntityId("via-structure:transition"),
                    logical=m.BoardLogical(nets=(m.Net("STRUCTURE_NET"),)),
                    routing=m.BoardRouting(
                        vias=(
                            m.Via(
                                "STRUCTURE_NET",
                                Point(Decimal(".205"), Decimal(".405")),
                                "BOARD_THROUGH",
                                "TOP",
                                "BOTTOM",
                            ),
                        )
                    ),
                ),
            ),
        )

        converted = convert_board_units(source_board, Units("mm", 4))

        module = converted.board.module_definitions[0]
        route = module.routing.routes[0]
        self.assertEqual(route.width, Decimal(".0052"))
        self.assertEqual(
            route.segments[0].geometry.start, Point(Decimal(".0052"), Decimal(".0103"))
        )
        self.assertEqual(
            module.copper.shapes[0].boundary.segments[1].start,
            Point(Decimal(".0306"), Decimal(".0103")),
        )
        self.assertEqual(module.drawing.texts[0].height, Decimal(".0052"))
        self.assertEqual(module.drawing.texts[0].width, Decimal(".0027"))
        structure_via = converted.board.via_structure_definitions[0].routing.vias[0]
        self.assertEqual(structure_via.at, Point(Decimal(".0052"), Decimal(".0103")))

        owners = {row.owner for row in converted.report}
        self.assertIn(
            "module_definitions[id=module:power].routing.routes[index=0,net=MODULE_NET]",
            owners,
        )
        self.assertIn(
            "via_structure_definitions[id=via-structure:transition].routing.vias[index=0,net=STRUCTURE_NET]",
            owners,
        )
        baseline = convert_board_units(
            replace(
                source_board,
                module_definitions=(),
                via_structure_definitions=(),
            ),
            Units("mm", 4),
        )

        def shared_rows(rows):
            return tuple(row for row in rows if row.owner.startswith(("technology.", "padstacks.")))

        self.assertEqual(shared_rows(converted.report), shared_rows(baseline.report))

        with temporary_directory() as temporary:
            output = source.write_source(converted.board, temporary / "board.toml")
            reopened = source.load(output).value

        self.assertEqual(source.data(reopened), source.data(converted.board))


if __name__ == "__main__":
    unittest.main()
