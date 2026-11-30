"""Correspondence between Board model rows and their inspected selectors."""

from collections import defaultdict, deque
from dataclasses import replace

from plaineda.board import model, source
from plaineda.board._codec import encode, physical_route
from plaineda.core.document import Table, Value, canonical_json, sequence, table


def _positions(source_rows: tuple[Value, ...], inspected_rows: tuple[Value, ...]) -> dict[int, int]:
    inspected: dict[str, deque[int]] = defaultdict(deque)
    for index, row in enumerate(inspected_rows):
        inspected[canonical_json(row)].append(index)
    result: dict[int, int] = {}
    for index, row in enumerate(source_rows):
        positions = inspected.get(canonical_json(row))
        if positions:
            result[index] = positions.popleft()
    return result


def _canonical_section(name: str, value: object) -> Table:
    encoded = source.section_data(name, value).without("schema")
    return table(source.canonical_value(encoded))


def _shape_document(shape: model.CopperShape) -> Table:
    rows = sequence(_canonical_section("copper", model.BoardCopper((shape,))).require("shapes"))
    return table(rows[0])


def route_positions(board: model.Board) -> dict[int, int]:
    """Map unchanged model routes to their normalized Board inspection rows."""
    visible = sequence(_canonical_section("routing", board.routing).get("routes", ()))
    source_rows = tuple(encode(physical_route(route)) for route in board.routing.routes)
    return _positions(source_rows, visible)


def inspected_routing(
    board: model.Board,
) -> tuple[tuple[tuple[model.Route, str], ...], tuple[tuple[model.Via, str], ...]]:
    """Return normalized physical conductors in the order exposed by Board inspection."""
    routing = source.inspected_routing(board.routing)
    routes = routing.routes
    inspected_routes = tuple(
        (route, f"routing.routes[index={index}]") for index, route in enumerate(routes)
    )

    inspected_vias = tuple(
        (via, f"routing.vias[index={index}]") for index, via in enumerate(routing.vias)
    )
    return inspected_routes, inspected_vias


def copper_positions(board: model.Board) -> dict[int, int]:
    """Map copper model rows to the canonical order shown by Board inspection."""
    visible = sequence(_canonical_section("copper", board.copper).get("shapes", ()))
    source_rows = tuple(
        sequence(_canonical_section("copper", model.BoardCopper((shape,))).get("shapes", ()))[0]
        for shape in board.copper.shapes
    )
    return _positions(source_rows, visible)


def void_positions(board: model.Board, shape_index: int) -> dict[int, int]:
    """Map void rows within one copper shape to their inspected order."""
    shape = board.copper.shapes[shape_index]
    visible_shape = _shape_document(shape)
    visible = sequence(visible_shape.get("voids", ()))
    source_rows = tuple(
        sequence(_shape_document(replace(shape, voids=(void,))).get("voids", ()))[0]
        for void in shape.voids
    )
    return _positions(source_rows, visible)
