"""Adjacent routed CLINEs sharing a net and copper anchor."""

from dataclasses import replace
from decimal import Decimal

from plaineda.board.model import Board, Route, RouteSegment
from plaineda.core.geometry import Line, Point
from tests.fixtures.board_native import connected_board


def fixed_route_board() -> Board:
    board = connected_board()
    (route,) = board.routing.routes
    at = route.segments[0].geometry.start
    ordinary = Route(
        route.net,
        route.layer,
        route.width,
        (RouteSegment(Line(Point(at.x - Decimal("5"), at.y), at)),),
    )
    return replace(
        board,
        routing=replace(board.routing, routes=(replace(route, fixed=True), ordinary)),
    )
