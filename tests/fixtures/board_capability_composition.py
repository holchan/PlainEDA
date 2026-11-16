"""A single Board source composing characterized static copper and DiffPair profiles."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.geometry import Arc, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from tests.fixtures.board_copper import copper_board


def static_arc_policy_diff_pair_board() -> m.Board:
    """Compose native-proven area, arc-copper and directed DiffPair source profiles."""

    def point(x: int, y: int) -> Point:
        return Point(D(x), D(y))

    boundary = GeometryPath(
        (
            Line(point(4, 18), point(16, 18)),
            Arc(point(16, 18), point(18, 16), point(16, 16), clockwise=True),
            Line(point(18, 16), point(18, 4)),
            Arc(point(18, 4), point(16, 2), point(16, 4), clockwise=True),
            Line(point(16, 2), point(4, 2)),
            Arc(point(4, 2), point(2, 4), point(4, 4), clockwise=True),
            Line(point(2, 4), point(2, 16)),
            Arc(point(2, 16), point(4, 18), point(4, 16), clockwise=True),
        ),
        closed=True,
    )
    left, right = point(8, 10), point(12, 10)
    void = GeometryPath(
        (Arc(left, right, point(10, 10), clockwise=True), Line(right, left)),
        closed=True,
    )

    base = copper_board()
    technology = m.BoardTechnology(
        layers=(m.Layer("INNER1"),),
        stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        shape_static=m.ShapePolicy(minimum_island_area=D("0.25")),
    )
    logical = replace(
        base.logical,
        nets=(m.Net("NET_A"), m.Net("NET_B"), m.Net("NET_OTHER")),
        diff_pairs=(m.DiffPair("DP_AB", "NET_A", "NET_B"),),
    )
    copper = replace(
        base.copper,
        shapes=(
            *(
                replace(shape, net="NET_A" if shape.layer == "TOP" else "NET_B")
                for shape in base.copper.shapes
            ),
            m.CopperShape("NET_A", "INNER1", boundary, voids=(void,)),
        ),
    )
    routing = replace(
        base.routing,
        routes=tuple(replace(route, net="NET_A") for route in base.routing.routes),
    )
    return replace(
        base,
        technology=technology,
        logical=logical,
        routing=routing,
        copper=copper,
    )
