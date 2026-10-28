"""Explicit terminal membership uses the existing public Board logical model."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.geometry import Circle, Line, Point
from tests.fixtures.board_component import component_board
from tests.fixtures.board_vias import via_board


def connected_component_board(root):
    return replace(
        component_board(root),
        logical=m.BoardLogical((m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))),
    )


def routed_component_board(root):
    board = connected_component_board(root)
    terminal, via = Point(D("19.5"), D(20)), Point(D(15), D(20))
    recipe = via_board().padstacks[0]
    return replace(
        board,
        padstacks=(recipe,),
        routing=m.BoardRouting(
            routes=(m.Route("NET_A", "TOP", D(".2"), (m.RouteSegment(Line(terminal, via)),)),),
            vias=(m.Via("NET_A", via, recipe.name, "TOP", "BOTTOM"),),
        ),
        copper=m.BoardCopper((m.CopperShape("NET_A", "TOP", Circle(via, D(1))),)),
    )
