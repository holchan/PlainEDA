"""Authored polygon/circle copper and holes, including a real route anchor."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.geometry import Circle, Line, Path, Point


def polygon(points):
    points = tuple(Point(D(x), D(y)) for x, y in points)
    return Path(
        tuple(Line(a, b) for a, b in zip(points, (*points[1:], points[0]), strict=True)), True
    )


def copper_board():
    outer = polygon(((0, 0), (10, 0), (10, 10), (0, 10)))
    return replace(
        from_data(blank("Static copper with voids", "static-copper-voids")),
        technology=m.BoardTechnology(layers=(m.Layer("BOTTOM"), m.Layer("TOP"))),
        logical=m.BoardLogical((m.Net("TOP_NET"), m.Net("BOTTOM_NET"))),
        copper=m.BoardCopper(
            (
                m.CopperShape(
                    "TOP_NET",
                    "TOP",
                    outer,
                    voids=(
                        Circle(Point(D(3), D(3)), D(1)),
                        polygon(((6, 6), (8, 6), (7, 8))),
                    ),
                ),
                m.CopperShape(
                    "BOTTOM_NET",
                    "BOTTOM",
                    Circle(Point(D(25), D(25)), D(5)),
                    voids=(polygon(((24, 24), (26, 24), (26, 26), (24, 26))),),
                ),
            )
        ),
        routing=m.BoardRouting(
            (
                m.Route(
                    "TOP_NET",
                    "TOP",
                    D(".2"),
                    (m.RouteSegment(Line(Point(D(1), D(1)), Point(D(15), D(1)))),),
                ),
            )
        ),
    )
