"""Unit tests for Capture Symbol polyline/polygon Dbo drawing field generation."""

import unittest
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import DrawingPolyline, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.drawing_fields import fields, polylines
from plaineda.symbol.model import Graphic, Stroke, View


class CaptureDrawingFieldsTests(unittest.TestCase):
    def test_converts_line_paths_and_emits_open_and_closed_dbo_commands(self):
        view = View(
            "normal",
            graphics=(
                Graphic(
                    GeometryPath(
                        (
                            Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),
                            Line(Point(D("10"), D("0")), Point(D("10"), D("10"))),
                        ),
                        closed=False,
                    ),
                    Stroke(style="solid", width=D("1")),
                ),
                Graphic(
                    DrawingPolyline(
                        (Point(D("0"), D("0")), Point(D("5"), D("0")), Point(D("5"), D("5"))),
                        closed=True,
                    ),
                    Stroke(style="solid", width=D("2"), fill="solid", hatch=0),
                ),
            ),
        )
        extracted = polylines(view)
        self.assertEqual(len(extracted), 2)
        commands = fields(view, lambda pt: f"{pt.x} {pt.y}")
        joined = "\n".join(commands)
        self.assertIn("NewPolyline", joined)
        self.assertIn("NewPolygon", joined)
        self.assertIn("SetFillStyle", joined)
        self.assertIn("NewPoint 10 10", joined)

    def test_refuses_fill_or_hatch_on_open_polyline(self):
        view = View(
            "normal",
            graphics=(
                Graphic(
                    DrawingPolyline((Point(D("0"), D("0")), Point(D("10"), D("0"))), closed=False),
                    Stroke(fill="solid"),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as ctx:
            fields(view, lambda pt: f"{pt.x} {pt.y}")
        self.assertIn("An open polyline owns stroke only.", str(ctx.exception))
