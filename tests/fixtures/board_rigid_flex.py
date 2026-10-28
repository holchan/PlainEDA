"""A small named-stackup polygon Zone with authored copper and layer overrides."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.geometry import Line, Path, Point
from tests.fixtures.board_native import connected_board


def rigid_flex_board():
    a, b, c = (Point(D(x), D(y)) for x, y in ((10, 10), (40, 10), (20, 30)))
    return replace(
        connected_board(),
        technology=m.BoardTechnology(
            layers=(
                m.Layer("TOP", thickness=D(".04"), si_ignore=True),
                m.Layer("BOTTOM", width=D(".2")),
            ),
            stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")), m.Stackup("FLEX", ("TOP",))),
            zones=(
                m.Zone(
                    "FLEX",
                    Path((Line(a, b), Line(b, c), Line(c, a)), True),
                    name="FLEX_TAIL",
                ),
            ),
        ),
    )
