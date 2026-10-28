"""Public Dbo construction for complete Symbol vertex collections."""

from __future__ import annotations

from collections.abc import Callable

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import DrawingPolyline, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.symbols import FILLS, line_style_code
from plaineda.symbol.model import Stroke, View


def polylines(view: View) -> tuple[tuple[DrawingPolyline, Stroke], ...]:
    result: list[tuple[DrawingPolyline, Stroke]] = []
    for graphic in view.graphics:
        geometry = graphic.geometry
        if (
            isinstance(geometry, GeometryPath)
            and (geometry.closed or len(geometry.segments) > 1)
            and all(isinstance(segment, Line) for segment in geometry.segments)
        ):
            geometry = DrawingPolyline(
                (geometry.segments[0].start, *(segment.end for segment in geometry.segments)),
                geometry.closed,
            )
        if isinstance(geometry, DrawingPolyline):
            result.append((geometry, graphic.stroke))
    return tuple(result)


def fields(view: View, point: Callable[[Point], str]) -> list[str]:
    """XMATIC omits short polylines; Dbo preserves zero, one and repeated points."""
    result: list[str] = []
    for geometry, stroke in polylines(view):
        if not geometry.closed and (stroke.fill != "hollow" or stroke.hatch):
            raise PlainEDAError(
                "CAPTURE_POLYLINE_FILL_UNSUPPORTED", "An open polyline owns stroke only."
            )
        constructor = "NewPolygon" if geometry.closed else "NewPolyline"
        result.extend(
            (
                f"set drawing [$symbol {constructor} $status]",
                'if {$drawing eq "NULL" || [$status Failed]} {error SYMBOL_DRAWING_CREATE_FAILED}',
                f"$drawing SetLineStyle {line_style_code(stroke.style)}",
                f"$drawing SetLineWidth {stroke.width}",
            )
        )
        if geometry.closed:
            result.extend(
                (
                    f"$drawing SetFillStyle {FILLS.index(stroke.fill)}",
                    f"$drawing SetHatchStyle {stroke.hatch}",
                )
            )
        for vertex in geometry.points:
            result.extend(
                (
                    f"set changed [$drawing NewPoint {point(vertex)}]",
                    "if {[$changed Failed]} {error SYMBOL_DRAWING_POINT_FAILED}",
                )
            )
    return result
