"""The shipped transformed SMD-to-through-via route with optional assertions."""

from dataclasses import replace
from pathlib import Path

from plaineda.board.model import ViaLocator
from plaineda.board.route_assertions import reversed_line
from plaineda.board.source import load

ROOT = Path(__file__).resolve().parents[2]


def asserted_board(pin=True, via=True, reverse=False):
    board = load(ROOT / "docs/examples/board/native-transformed-component/board.toml").value
    route = board.routing.routes[0]
    locator = ViaLocator(board.routing.vias[0].at, "BOARD_THROUGH", "TOP", "BOTTOM")
    if reverse:
        route = reversed_line(route)
        route = replace(route, end_pin="R1.1" if pin else "", start_via=locator if via else None)
    else:
        route = replace(route, start_pin="R1.1" if pin else "", end_via=locator if via else None)
    return replace(board, routing=replace(board.routing, routes=(route,)))
