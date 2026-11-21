"""Native rectangle identity survives degenerate bounds and exact source encoding."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import (
    Arc,
    DrawingArc,
    DrawingLine,
    DrawingPolyline,
    Ellipse,
    Line,
    Point,
    Rectangle,
    drawing_data,
    drawing_from_data,
)
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.page_graphics import read as read_page_graphic
from plaineda.native.capture.page_graphics import write as write_page_graphic
from plaineda.native.capture.semantics import schematic_state, symbol_state
from plaineda.native.capture.symbols import read_graphic, write_graphic
from plaineda.native.capture.xml import element
from plaineda.schematic.model import Page, Schematic
from plaineda.symbol.model import (
    Graphic,
    Stroke,
    Symbol,
    Unit,
    View,
    graphic_data,
    graphic_from_data,
)


class CaptureGraphicsTests(unittest.TestCase):
    def test_unspecified_default_and_solid_styles_remain_distinct(self):
        for style, code in (("unspecified", -1), ("solid", 0), ("default", 5)):
            value = Graphic(Rectangle(Point(0, 0), Point(10, 10)), Stroke(style))
            self.assertEqual(graphic_from_data(graphic_data(value)), value)
            native = ET.Element("NormalView")
            write_graphic(native, value)
            definition = native[0].find("Defn")
            self.assertEqual(definition.attrib["lineStyle"], str(code))
            self.assertEqual(read_graphic(native[0]), value)
            for invalid in (-2, 6):
                definition.set("lineStyle", str(invalid))
                with self.assertRaises(PlainEDAError) as refused:
                    read_graphic(native[0])
                self.assertEqual(refused.exception.diagnostic.code, "CAPTURE_UNSUPPORTED_ENUM")

    def test_vertex_collections_preserve_empty_single_repeated_and_ordered_points(self):
        for closed in (False, True):
            for points in ((), (Point(3, 4),), (Point(3, 4), Point(3, 4))):
                value = Graphic(DrawingPolyline(points, closed))
                self.assertEqual(graphic_from_data(graphic_data(value)), value)
                native = ET.Element("NormalView")
                write_graphic(native, value)
                self.assertEqual(read_graphic(native[0]), value)

        def state(points):
            graphic = Graphic(DrawingPolyline(points))
            return symbol_state(
                Symbol("s", "S", (Unit("main", (View("normal", graphics=(graphic,)),)),))
            )

        first, second = Point(0, 0), Point(10, 10)
        self.assertNotEqual(state((first, second)), state((second, first)))
        self.assertNotEqual(state((first, second)), state((first, first, second)))
        self.assertNotEqual(state(()), state((first,)))
        for closed in (False, True):
            for points in ((), (first,)):
                with self.assertRaises(PlainEDAError) as refused:
                    write_page_graphic(
                        ET.Element("Page"), Graphic(DrawingPolyline(points, closed)), 1
                    )
                self.assertEqual(
                    refused.exception.diagnostic.code, "CAPTURE_PAGE_SHORT_POLYLINE_UNSUPPORTED"
                )

    def test_arc_frame_and_direction_points_are_exact_not_fitted_to_a_circle(self):
        for frame, start, end in (
            ((Point(0, 0), Point(20, 10)), Point(20, 5), Point(10, 10)),
            ((Point(0, 29), Point(28, 1)), Point(28, 15), Point(28, 15)),
            ((Point(0, 0), Point(0, 0)), Point(0, 0), Point(0, 0)),
        ):
            value = Graphic(DrawingArc(start, end, frame), Stroke(width=2))
            self.assertEqual(graphic_from_data(graphic_data(value)), value)
            native = ET.Element("NormalView")
            write_graphic(native, value)
            self.assertEqual(read_graphic(native[0]), value)
            page = ET.Element("Page")
            write_page_graphic(page, value, 10)
            self.assertEqual(read_page_graphic(page[0]), value)
        with self.assertRaises(PlainEDAError):
            Arc(Point(0, 0), Point(0, 0), Point(1, 1))

    def test_circular_path_arc_and_drawing_frame_have_one_native_projection(self):
        start, end, center = Point(10, 0), Point(0, 10), Point(0, 0)
        path = Graphic(GeometryPath((Arc(start, end, center),)))
        drawing = replace(path, geometry=DrawingArc(start, end, (Point(-10, -10), Point(10, 10))))

        def state(graphic):
            return symbol_state(
                Symbol("s", "S", (Unit("main", (View("normal", graphics=(graphic,)),)),))
            )

        self.assertEqual(state(path), state(drawing))
        clockwise = replace(drawing, geometry=replace(drawing.geometry, clockwise=True))
        reverse = replace(drawing, geometry=DrawingArc(end, start, drawing.geometry.frame))
        self.assertEqual(state(clockwise), state(reverse))
        self.assertNotEqual(state(drawing), state(reverse))
        changed_frame = replace(
            drawing, geometry=DrawingArc(start, end, (Point(-11, -10), Point(10, 10)))
        )
        self.assertNotEqual(state(drawing), state(changed_frame))
        self.assertNotEqual(state(drawing), state(replace(drawing, stroke=Stroke(width=1))))

    def test_page_drawing_placement_presentation_and_unknown_fields_are_owned(self):
        value = Graphic(
            DrawingLine(Point(1, 2), Point(3, 4)),
            at=Point(10, 20),
            rotation=90,
            name="named",
            color=7,
            locked=True,
        )
        self.assertEqual(graphic_from_data(graphic_data(value)), value)
        root = ET.Element("Page")
        self.assertEqual(write_page_graphic(root, value, 42), 43)
        self.assertEqual(root[0].tag, "GraphicLineInst")
        self.assertEqual(read_page_graphic(root[0]), value)
        with self.assertRaises(PlainEDAError):
            write_graphic(ET.Element("NormalView"), value)
        root[0].find("Defn").set("foreign_authored_state", "unknown")
        with self.assertRaises(PlainEDAError):
            read_page_graphic(root[0])

    def test_native_line_forms_preserve_endpoints_and_presentation_in_both_domains(self):
        start, end = Point(0, 0), Point(20, 10)
        path = Graphic(GeometryPath((Line(start, end),)))
        stroke = replace(path, geometry=DrawingLine(start, end))

        def symbol(graphic):
            view = View("normal", graphics=(graphic,))
            return symbol_state(Symbol("s", "S", (Unit("main", (view,)),)))

        def schematic(graphic):
            return schematic_state(Schematic("s", "S", (Page("p", "P", graphics=(graphic,)),)))

        for state in (symbol, schematic):
            self.assertEqual(state(path), state(stroke))
            reversed_line = replace(stroke, geometry=DrawingLine(end, start))
            self.assertNotEqual(state(path), state(reversed_line))
            self.assertNotEqual(state(path), state(replace(stroke, stroke=Stroke(width=2))))

    def test_drawing_collection_order_preserves_multiplicity_and_every_object(self):
        first = Graphic(DrawingLine(Point(0, 0), Point(10, 0)))
        second = Graphic(Rectangle(Point(0, 0), Point(20, 20)))

        def state(graphics):
            view = View("normal", graphics=graphics)
            return symbol_state(Symbol("s", "S", (Unit("main", (view,)),)))

        self.assertEqual(state((first, second)), state((second, first)))
        self.assertNotEqual(state((first, second)), state((first,)))
        self.assertNotEqual(state((first, second)), state((first, second, second)))

    def test_drawing_lines_preserve_point_strokes_without_weakening_path_segments(self):
        for start, end in ((Point(0, 0), Point(0, 0)), (Point(2, 3), Point(-4, -5))):
            with self.subTest(start=start, end=end):
                native = ET.Element("NormalView")
                element(native, "Line", x1=start.x, y1=start.y, x2=end.x, y2=end.y)
                value = read_graphic(native[0])
                self.assertEqual(value.geometry, DrawingLine(start, end))
                self.assertEqual(drawing_from_data(drawing_data(value.geometry)), value.geometry)
                rebuilt = ET.Element("NormalView")
                write_graphic(rebuilt, value)
                self.assertEqual(rebuilt[0].tag, "Line")
                self.assertEqual(read_graphic(rebuilt[0]), value)
        with self.assertRaises(PlainEDAError):
            Line(Point(0, 0), Point(0, 0))

    def test_zero_width_height_and_point_remain_exact_native_rectangles(self):
        for x, y in ((1, 0), (0, 1), (0, 0)):
            with self.subTest(x=x, y=y):
                root = ET.Element("NormalView")
                native = element(root, "Rect", x1=0, y1=0, x2=x, y2=y)
                value = read_graphic(native)
                self.assertIsInstance(value.geometry, Rectangle)
                self.assertEqual(drawing_from_data(drawing_data(value.geometry)), value.geometry)
                rebuilt = ET.Element("NormalView")
                write_graphic(rebuilt, value)
                self.assertEqual(rebuilt[0].tag, "Rect")
                self.assertEqual(read_graphic(rebuilt[0]), value)
        for x, y in ((-1, 0), (0, -1), (-1, -1)):
            with self.subTest(x=x, y=y), self.assertRaises(PlainEDAError):
                Rectangle(Point(0, 0), Point(x, y))

    def test_degenerate_ellipses_preserve_their_native_bounds_and_identity(self):
        for x, y in ((10, 0), (0, 10), (0, 0)):
            root = ET.Element("NormalView")
            native = element(root, "Ellipse", x1=0, y1=0, x2=x, y2=y)
            value = read_graphic(native)
            self.assertIsInstance(value.geometry, Ellipse)
            self.assertEqual(drawing_from_data(drawing_data(value.geometry)), value.geometry)
            rebuilt = ET.Element("NormalView")
            write_graphic(rebuilt, value)
            self.assertEqual(rebuilt[0].tag, "Ellipse")
            self.assertEqual(read_graphic(rebuilt[0]), value)
        with self.assertRaises(PlainEDAError):
            Ellipse(Point(0, 0), -1, 0)

    def test_circle_compares_equal_to_planned_ellipse_and_unsupported_shapes_refuse(self):
        from dataclasses import replace
        from decimal import Decimal

        from plaineda.core.geometry import Circle
        from plaineda.core.geometry import Path as GPath
        from plaineda.native.capture.semantics import symbol_state
        from plaineda.native.capture.symbols import read_library, write_library
        from plaineda.symbol.model import Library, Role, Stroke
        from tests.support import temporary_directory

        circle_graphic = Graphic(Circle(Point(5, 7), Decimal(3)))
        circled = Symbol(
            "s",
            "S",
            (Unit("main", (View("normal", graphics=(circle_graphic,)),)),),
        )
        with temporary_directory() as root:
            path = root / "lib.xml"
            write_library(Library((circled,)), path)
            planned = read_library(path).symbols[0]
        self.assertEqual(symbol_state(circled), symbol_state(planned, expected=circled))

        mixed = Graphic(
            GPath((Line(Point(0, 0), Point(1, 0)), Arc(Point(1, 0), Point(0, 1), Point(0, 0))))
        )
        with self.assertRaises(PlainEDAError) as caught:
            write_graphic(ET.Element("NormalView"), mixed)
        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_MIXED_PATH_UNSUPPORTED")

        filled_line = Graphic(
            DrawingLine(Point(0, 0), Point(1, 0)), stroke=Stroke(fill="solid")
        )
        with self.assertRaises(PlainEDAError) as caught:
            write_graphic(ET.Element("NormalView"), filled_line)
        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_OPEN_FILL_UNSUPPORTED")

        special = Symbol(
            "port",
            "Port",
            (Unit("main", (replace(View("normal"), color=7),)),),
            role=Role.PORT,
        )
        with temporary_directory() as root, self.assertRaises(PlainEDAError) as caught:
            write_library(Library((special,)), root / "special.xml")
        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_SPECIAL_VIEW_UNSUPPORTED")


if __name__ == "__main__":
    unittest.main()
