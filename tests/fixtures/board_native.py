"""Small authored Board geometry; the copper anchor is real source content."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.geometry import Arc, Circle, Line, Point


def connected_board():
    a, b, c, d = (Point(D(x), D(y)) for x, y in ((10, 10), (20, 10), (25, 15), (30, 15)))
    return replace(
        from_data(blank("Connected copper and route", "connected-copper-route")),
        technology=m.BoardTechnology(layers=(m.Layer("BOTTOM"), m.Layer("TOP"))),
        logical=m.BoardLogical((m.Net("SIG_A"), m.Net("SIG_EMPTY"))),
        copper=m.BoardCopper((m.CopperShape("SIG_A", "TOP", Circle(a, D(1))),)),
        routing=m.BoardRouting(
            (
                m.Route(
                    "SIG_A",
                    "TOP",
                    D(".2"),
                    (
                        m.RouteSegment(Line(a, b)),
                        m.RouteSegment(Arc(b, c, Point(D(20), D(15)), False), D(".3")),
                        m.RouteSegment(Line(c, d), D(".4")),
                    ),
                ),
            )
        ),
    )
