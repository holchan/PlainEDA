"""Exact curved contacts certify bounded Board partition preservation."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import getcontext
from fractions import Fraction as F
from pathlib import Path as FilePath

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Path, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack


def point(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


def arc_route(*, clockwise: bool = False, reverse: bool = False) -> m.Route:
    start, end = point(1, ".04"), point(-1, ".04")
    if reverse:
        start, end = end, start
    return m.Route(
        "A",
        "TOP",
        D("1.04"),
        (m.RouteSegment(Arc(start, end, point(0, ".04"), clockwise)),),
    )


def board(*routes: m.Route) -> m.Board:
    return m.Board(
        EntityId("board:curved-contacts"),
        "Curved contacts",
        Units("mm", 4),
        logical=m.BoardLogical(nets=(m.Net("A"), m.Net("B"))),
        routing=m.BoardRouting(routes),
    )


def public(value: m.Board) -> m.Board:
    return source.from_data(source.data(value))


def endpoint_board(
    kind: str,
    x: str,
    *,
    clockwise: bool = False,
    reverse: bool = False,
    order: bool = False,
    net: str = "A",
) -> m.Board:
    arc = arc_route(clockwise=clockwise, reverse=reverse)
    value = board(arc)
    if kind == "line":
        track = m.Route(
            net,
            "TOP",
            D("1.04"),
            (m.RouteSegment(Line(point(x, -3), point(x, 3))),),
        )
        return public(
            replace(value, routing=m.BoardRouting((track, arc) if order else (arc, track)))
        )
    if kind == "copper":
        return public(
            replace(
                value,
                copper=m.BoardCopper(
                    (m.CopperShape(net, "TOP", Circle(point(x, ".04"), D(".52"))),)
                ),
            )
        )
    recipe = Padstack(
        EntityId("padstack:disk"),
        "DISK",
        "THROUGH_VIA",
        Drill("CIRCLE_DRILL", D(".2"), D(".2"), "PLATED", point(0)),
        (Pad("TOP", "REGULAR", "CIRCLE", D("1.04"), D("1.04"), point(0)),),
    )
    return public(
        replace(
            value,
            padstacks=(recipe,),
            routing=m.BoardRouting((arc,), (m.Via(net, point(x, ".04"), "DISK", "TOP", "TOP"),)),
        )
    )


@pytest.mark.parametrize("kind", ["line", "via", "copper"])
@pytest.mark.parametrize("side", [-1, 1])
@pytest.mark.parametrize("clockwise", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("order", [False, True])
def test_endpoint_tangent_to_stroke_interior_or_disk_is_certified(
    kind: str,
    side: int,
    clockwise: bool,
    reverse: bool,
    order: bool,
) -> None:
    x = str(D(side) * D("2.04"))
    value = endpoint_board(kind, x, clockwise=clockwise, reverse=reverse, order=order)
    assert abs(F(x)) - 1 == F("1.04")
    assert F(2) - 1 == (F(1) + F(1)) / 2
    getcontext().clear_flags()
    result = convert_board_units(value, Units("mm", 1)).board
    assert result.units == Units("mm", 1)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("kind", ["line", "via", "copper"])
@pytest.mark.parametrize("side", [-1, 1])
def test_disconnected_same_net_islands_remain_admitted(kind: str, side: int) -> None:
    # Every arc point has |x| <= 1, and the endpoint attains the bound.
    x = str(D(side) * D("2.08"))
    value = endpoint_board(kind, x)
    assert abs(F(x)) - 1 > F("1.04")
    assert F("2.1") - 1 > F(1)
    getcontext().clear_flags()
    assert convert_board_units(value, Units("mm", 1)).board.units == Units("mm", 1)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("kind", ["line", "via", "copper"])
def test_real_endpoint_tangent_opens_after_radius_rounding(kind: str) -> None:
    value = endpoint_board(kind, "2.08")
    arc = replace(
        value.routing.routes[0],
        segments=(
            m.RouteSegment(
                Arc(point("1.04", ".04"), point("-1.04", ".04"), point(0, ".04")),
            ),
        ),
    )
    value = replace(value, routing=replace(value.routing, routes=(arc, *value.routing.routes[1:])))
    assert F("2.08") - F("1.04") == F("1.04")
    assert F("2.1") - 1 > 1
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(public(value), Units("mm", 1))


@pytest.mark.parametrize("kind", ["line", "via", "copper"])
def test_new_cross_net_endpoint_collision_is_still_refused(kind: str) -> None:
    value = endpoint_board(kind, "2.04", net="B")
    route = replace(value.routing.routes[0], width=D(1))
    if kind == "line":
        routes = (route, replace(value.routing.routes[1], width=D(1)))
        value = replace(value, routing=m.BoardRouting(routes))
    elif kind == "copper":
        value = replace(
            value,
            routing=m.BoardRouting((route,)),
            copper=m.BoardCopper(
                (m.CopperShape("B", "TOP", Circle(point("2.04", ".04"), D(".5"))),)
            ),
        )
    else:
        recipe = value.padstacks[0]
        pad = replace(recipe.pads[0], width=D(1), height=D(1))
        value = replace(
            value,
            padstacks=(replace(recipe, pads=(pad,)),),
            routing=replace(value.routing, routes=(route,)),
        )
    assert F("2.04") - 1 > 1
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(public(value), Units("mm", 1))
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"


@pytest.mark.parametrize("bridge", [False, True])
@pytest.mark.parametrize("y", ["2.04", "2.08"])
def test_curved_interior_axis_line_preserves_or_opens_partition(bridge: bool, y: str) -> None:
    arc = arc_route()
    tangent = m.Route("A", "TOP", D("1.04"), (m.RouteSegment(Line(point(-3, y), point(3, y))),))
    routes = (arc, tangent)
    if bridge:
        routes += (
            m.Route("A", "TOP", D(".2"), (m.RouteSegment(Line(point(1, ".04"), point(1, 3))),)),
        )
    value = public(board(*routes))
    assert F(y) - (F(".04") + 1) <= F("1.04")
    getcontext().clear_flags()
    if bridge or y == "2.04":
        assert convert_board_units(value, Units("mm", 1)).board.units == Units("mm", 1)
    else:
        with pytest.raises(PlainEDAError, match="physical same-net partition"):
            convert_board_units(value, Units("mm", 1))
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("kind", ["via", "copper"])
@pytest.mark.parametrize("y", ["2.04", "2.08"])
@pytest.mark.parametrize("bridge", [False, True])
def test_curved_interior_disk_contact_is_certified_at_exact_arc_sweep(
    kind: str,
    y: str,
    bridge: bool,
) -> None:
    value = endpoint_board(kind, "0")
    if kind == "via":
        via = replace(value.routing.vias[0], at=point(0, y))
        value = replace(value, routing=replace(value.routing, vias=(via,)))
    else:
        shape = replace(value.copper.shapes[0], boundary=Circle(point(0, y), D(".52")))
        value = replace(value, copper=m.BoardCopper((shape,)))
    if bridge:
        route = m.Route("A", "TOP", D(".2"), (m.RouteSegment(Line(point(1, ".04"), point(0, y))),))
        value = replace(
            value, routing=replace(value.routing, routes=(*value.routing.routes, route))
        )
    assert F(y) - F(".04") - 1 <= F("1.04")
    # Both endpoint distances exceed the summed radii: only the interior contacts.
    assert 1 + (F(y) - F(".04")) ** 2 > F("1.04") ** 2
    getcontext().clear_flags()
    if bridge or y == "2.04":
        assert convert_board_units(public(value), Units("mm", 1)).board.units == Units("mm", 1)
    else:
        with pytest.raises(PlainEDAError, match="physical same-net partition"):
            convert_board_units(public(value), Units("mm", 1))
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("kind", ["void", "rectangle", "managed"])
def test_curved_contact_certificate_boundaries(kind: str) -> None:
    value = endpoint_board("copper", "2.04")
    shape = value.copper.shapes[0]
    if kind == "void":
        shape = replace(shape, voids=(Circle(point("2.04", ".04"), D(".1")),))
    elif kind == "rectangle":
        corners = (point("1.52", -3), point(3, -3), point(3, 3), point("1.52", 3))
        shape = replace(
            shape,
            boundary=Path(
                tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)), closed=True
            ),
        )
    else:
        route = replace(value.routing.routes[0], dynamic_fillet=m.DynamicFilletPolicy())
        value = replace(value, routing=m.BoardRouting((route,)))
    value = public(replace(value, copper=m.BoardCopper((shape,))))
    if kind == "rectangle":
        # Source and target rectangles are exactly tangent to the endpoint cap.
        assert F("1.52") - 1 == F("1.04") / 2
        converted = convert_board_units(value, Units("mm", 1))
        route = converted.board.routing.routes[0]
        boundary = converted.board.copper.shapes[0].boundary
        assert route.width == D(1)
        assert isinstance(boundary, Path)
        assert min(edge.start.x for edge in boundary.segments) == D("1.5")
        assert F("1.5") - 1 == F(route.width) / 2
        assert converted.board.logical == value.logical
        return
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(value, Units("mm", 1))
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"


@pytest.mark.parametrize("kind", ["line", "via", "copper"])
def test_source_only_relocated_exact_and_quantized_fixed_points(
    tmp_path: FilePath, kind: str
) -> None:
    value = endpoint_board(kind, "2.04")
    path = source.write_source(value, tmp_path / "authored" / "board.toml")
    loaded = source.load(path).value
    getcontext().clear_flags()
    exact = convert_board_units(loaded, Units("um", 2), source_only=True)
    assert not any(row.quantized for row in exact.report)
    converted = convert_board_units(loaded, Units("mm", 1), source_only=True)
    path = source.write_source(converted.board, tmp_path / "converted" / "board.toml")
    shutil.copytree(path.parent, tmp_path / "relocated")
    shutil.rmtree(tmp_path / "authored")
    shutil.rmtree(tmp_path / "converted")
    reloaded = source.load(tmp_path / "relocated" / path.name).value
    assert source.data(reloaded) == source.data(converted.board)
    second = source.write_source(reloaded, tmp_path / "second" / "board.toml")
    assert source.data(source.load(second).value) == source.data(reloaded)
    assert not any(getcontext().flags.values())
