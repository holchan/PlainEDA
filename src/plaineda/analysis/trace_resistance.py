"""Drawn uniform-strip estimates, independent of rail connectivity and current sharing."""

from decimal import Decimal
from fractions import Fraction
from math import isqrt
from pathlib import Path

from plaineda.analysis.quantities import decimal_from_rational
from plaineda.board.model import Board, Route, RouteSegment
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, table
from plaineda.core.geometry import Line
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import number


def _document(value: object) -> Table:
    return table(freeze(value))


def _reading(squared: Fraction) -> Table | None:
    """Round a positive square root once, using exact integer midpoint comparisons."""
    if not Fraction(1, 10**200) <= squared < Fraction(10**202):
        return None
    numerator, denominator = squared.numerator, squared.denominator
    root_n, root_d = isqrt(numerator), isqrt(denominator)
    if root_n * root_n == numerator and root_d * root_d == denominator:
        try:
            value, rounded = decimal_from_rational(
                Fraction(root_n, root_d), round_terminating_over_limit=True
            )
        except PlainEDAError as error:
            if error.diagnostic.code != "INVALID_NUMBER":
                raise
            return None
    else:
        exponent = (len(str(numerator)) - len(str(denominator))) // 2
        if squared < Fraction(10) ** (2 * exponent):
            exponent -= 1
        shift = 49 - exponent
        scaled = squared * Fraction(10) ** (2 * shift)
        floor = isqrt(scaled.numerator // scaled.denominator)
        midpoint = scaled.denominator * (2 * floor + 1) ** 2
        comparison = 4 * scaled.numerator - midpoint
        if comparison > 0 or comparison == 0 and floor % 2:
            floor += 1
        value = Decimal((0, tuple(map(int, str(floor))), -shift))
        rounded = True
    try:
        value = number(value)
    except PlainEDAError:
        return None
    return _document({"value": value, "rounded": rounded})


def _geometry_limitation(board: Board, route: Route, segment: RouteSegment) -> tuple[str, str]:
    width = segment.width if segment.width is not None else route.width
    if not isinstance(segment.geometry, Line):
        return "arc", "kind"
    if segment.taper is not None and segment.taper.end_width != width:
        return "variable-width", "taper"
    if segment.route_tab is not None:
        return "route-tab", "route_tab"
    if segment.static_fillet is not None:
        return "active-fillet", "static_fillet"
    policy = route.dynamic_fillet or board.technology.dynamic_fillet
    if policy is not None and policy.enabled:
        return "active-fillet", "dynamic_fillet"
    return "", ""


def _limitation(reason: str, field: str, board_path: Path, graph: SourceGraph) -> Table:
    origins = explain(graph, graph.document(board_path), field_path(field), board_path)
    origin = origins[-1]
    return _document(
        {"reason": reason, "field": field, "location": f"{origin.source}:{'.'.join(origin.field)}"}
    )


def inspection(
    board: Board,
    board_path: Path,
    graph: SourceGraph,
    layer: Table,
    conductivity: Fraction | None,
) -> tuple[Table, ...]:
    """List every top-level segment on one explicitly bound conducting layer."""
    layer_name = str(layer.require("name"))
    declaration = next(item for item in board.technology.layers if item.name == layer_name)
    layer_field = f"technology.layers[name={canonical_json(layer_name)}]"
    assigned = {"PRIMARY", *(zone.stackup for zone in board.technology.zones)}
    stackups = {item.name: item for item in board.technology.stackups}
    covered = all(name in stackups and layer_name in stackups[name].layers for name in assigned)
    rows: list[Table] = []
    for route_index, route in enumerate(board.routing.routes):
        if route.layer != layer_name:
            continue
        route_field = f"routing.routes[index={route_index}]"
        for segment_index, segment in enumerate(route.segments):
            segment_field = f"{route_field}.segments[index={segment_index}]"
            geometry = segment.geometry
            width = segment.width if segment.width is not None else route.width
            row = _document(
                {
                    "net": route.net,
                    "from": (geometry.start.x, geometry.start.y),
                    "to": (geometry.end.x, geometry.end.y),
                    "width": width,
                    "unit": board.units.name,
                }
            )
            reason, field = _geometry_limitation(board, route, segment)
            if reason:
                if field == "dynamic_fillet":
                    field = (
                        route_field + ".dynamic_fillet"
                        if route.dynamic_fillet is not None
                        else "technology.dynamic_fillet"
                    )
                else:
                    field = segment_field + "." + field
                rows.append(
                    row.with_field(
                        "geometry_limitation", _limitation(reason, field, board_path, graph)
                    )
                )
                continue
            dx = Fraction(geometry.end.x) - Fraction(geometry.start.x)
            dy = Fraction(geometry.end.y) - Fraction(geometry.start.y)
            squared = (dx * dx + dy * dy) / Fraction(width) ** 2
            squares = _reading(squared)
            if squares is not None:
                row = row.with_field("squares", squares)
            else:
                row = row.with_field(
                    "squares_limitation", _document({"reason": "product-number-bounds"})
                )
            if not covered:
                limitation = _limitation(
                    "stackup-coverage-unverified", "technology", board_path, graph
                )
            elif declaration.thickness is None or declaration.thickness == 0:
                limitation = _limitation(
                    "missing-thickness" if declaration.thickness is None else "zero-thickness",
                    layer_field if declaration.thickness is None else layer_field + ".thickness",
                    board_path,
                    graph,
                )
            elif layer.require("disposition") != "bound" or conductivity is None:
                limitation = _limitation(
                    str(layer.require("disposition")), layer_field, board_path, graph
                )
            else:
                thickness_m = (
                    Fraction(declaration.thickness) * Fraction(board.units.millimeters) / 1000
                )
                resistance = _reading(squared / (conductivity * thickness_m) ** 2)
                if resistance is not None:
                    rows.append(row.with_field("resistance", resistance.with_field("unit", "ohm")))
                    continue
                limitation = _document({"reason": "product-number-bounds"})
            rows.append(row.with_field("resistance_limitation", limitation))
    return tuple(rows)


def provenance(
    board: Board,
    board_path: Path,
    graph: SourceGraph,
    layer_name: str,
    index: int,
    *,
    resistance: bool,
) -> tuple[Provenance, ...]:
    """Follow the two authored endpoints and the effective width of a displayed row."""
    segments = (
        (route_index, segment_index, segment)
        for route_index, route in enumerate(board.routing.routes)
        if route.layer == layer_name
        for segment_index, segment in enumerate(route.segments)
    )
    for row_index, (route_index, segment_index, segment) in enumerate(segments):
        if row_index != index:
            continue
        route_field = f"routing.routes[index={route_index}]"
        segment_field = f"{route_field}.segments[index={segment_index}]"
        fields = [
            route_field + ".start"
            if segment_index == 0
            else f"{route_field}.segments[index={segment_index - 1}].to",
            segment_field + ".to",
            segment_field + ".width" if segment.width is not None else route_field + ".width",
        ]
        if resistance:
            fields.append(route_field + ".layer")
        return tuple(
            dict.fromkeys(
                origin
                for field in fields
                for origin in explain(
                    graph, graph.document(board_path), field_path(field), board_path
                )
            )
        )
    return ()
