"""Extent-independent candidate discovery retains exact topology checks."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import builtins
from dataclasses import replace
from decimal import Decimal as D
from itertools import combinations
from unittest.mock import patch

import pytest

from plaineda.board import conversion_contacts as contacts
from plaineda.board import conversion_topology as topology
from plaineda.board import model as m
from plaineda.board.source import data, from_data
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Path, Point
from plaineda.core.values import EntityId, Units
from tests.fixtures.board_vias import via_board


def point(x: str | int, y: str | int) -> Point:
    return Point(D(x), D(y))


def route(net: str, x: str | int, y: str | int, end: str | int = 10) -> m.Route:
    return m.Route(net, "TOP", D(1), (m.RouteSegment(Line(point(x, y), point(end, y))),))


def board(*routes: m.Route) -> m.Board:
    return m.Board(
        EntityId("board:topology-index"),
        "Topology index",
        Units("mm", 4),
        technology=m.BoardTechnology(layers=(m.Layer("TOP"), m.Layer("BOTTOM"))),
        logical=m.BoardLogical(nets=(m.Net("A"), m.Net("B"))),
        routing=m.BoardRouting(routes=routes),
    )


def bounded_range(*args: int) -> range:
    result = builtins.range(*args)
    if len(result) > 1000:
        raise AssertionError(f"Extent-dependent enumeration: {args}, count={len(result)}")
    return result


@pytest.mark.parametrize("target", [Units("mm", 3), Units("um", 1), Units("mil", 4)])
def test_huge_sparse_bounds_do_not_enumerate_cells(target: Units) -> None:
    authored = board(route("A", -1000000000, -1000000000, 1000000000), route("B", -10, 20))
    assert from_data(data(authored)).routing == authored.routing
    with patch.object(topology, "range", bounded_range, create=True):
        converted = convert_board_units(authored, target).board
    assert converted.units == target


def test_empty_path_is_refused_before_topology() -> None:
    with pytest.raises(PlainEDAError, match="requires geometry"):
        Path(())
    with pytest.raises(PlainEDAError, match="requires geometry"):
        m.Route("A", "TOP", D(1), ())


def test_huge_two_dimensional_bounds_do_not_allocate_area() -> None:
    authored = board()
    shapes = (
        m.CopperShape("A", "TOP", Circle(point(0, 0), D("1e12"))),
        m.CopperShape("B", "TOP", Circle(point("3e12", "-3e12"), D(1))),
    )
    authored = replace(authored, copper=m.BoardCopper(shapes))
    assert from_data(data(authored)).copper == authored.copper
    with patch.object(topology, "range", bounded_range, create=True):
        convert_board_units(authored, Units("um", 1))


def test_public_quantization_short_and_same_net_control() -> None:
    first = route("A", -10, 0)
    second = route("B", -10, "1.04")
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board(first, second), Units("mm", 1))
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
    convert_board_units(board(first, replace(second, net="A")), Units("mm", 1))


def test_arc_cardinal_boundary_remains_a_candidate() -> None:
    arc = m.Route(
        "A", "TOP", D(1), (m.RouteSegment(Arc(point(-5, 0), point(5, 0), point(0, 0), True)),)
    )
    original = board(arc, route("B", -2, 7, 2))
    changed = replace(original, routing=m.BoardRouting(routes=(arc, route("B", -2, 6, 2))))
    with pytest.raises(PlainEDAError) as caught:
        topology.verify_no_new_shorts(original, changed)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"


def test_layers_and_via_span_exclude_unrelated_contacts() -> None:
    base = via_board()
    first = route("A", 0, 0)
    original = replace(board(first), padstacks=base.padstacks)
    via = m.Via("B", point(5, 2), base.padstacks[0].name, "BOTTOM", "BOTTOM")
    original = replace(original, routing=m.BoardRouting(routes=(first,), vias=(via,)))
    changed = replace(
        original,
        routing=m.BoardRouting(
            routes=(first,),
            vias=(replace(via, at=point(5, 0)),),
        ),
    )
    topology.verify_no_new_shorts(original, changed)
    other_layer = board(first, replace(route("B", 0, 0), layer="BOTTOM"))
    topology.verify_no_new_shorts(other_layer, other_layer)


@pytest.mark.parametrize("offset", [-100, -5, 0, 5, 100])
@pytest.mark.parametrize("same_net", [False, True])
def test_boundary_short_mutation_and_existing_contact_controls(offset: int, same_net: bool) -> None:
    first = route("A", offset, offset, offset + 10)
    second = route("A" if same_net else "B", offset, offset + 2, offset + 10)
    original = board(first, second)
    changed = replace(
        original,
        routing=m.BoardRouting(
            routes=(
                first,
                route(second.net, offset, offset + 1, offset + 10),
            )
        ),
    )
    if same_net:
        topology.verify_no_new_shorts(original, changed)
    else:
        with pytest.raises(PlainEDAError, match="Unit quantization caused distinct-net tracks"):
            topology.verify_no_new_shorts(original, changed)
    topology.verify_no_new_shorts(changed, changed)
    topology.verify_no_new_shorts(original, original)


@pytest.mark.parametrize("reverse", [False, True])
def test_candidates_match_exhaustive_closed_bbox_filter(reverse: bool) -> None:
    routes = tuple(
        route("A" if i % 2 else "B", x, y, x + length)
        for i, (x, y, length) in enumerate(
            (x, y, length) for x in (-11, -5, 0, 5) for y in (-5, 0, 1, 6) for length in (1, 8)
        )
    )
    if reverse:
        routes = routes[::-1]
    authored = board(*routes)
    expected: set[frozenset[Line | Arc]] = set()
    for a, b in combinations(routes, 2):
        ga, gb = a.segments[0].geometry, b.segments[0].geometry
        ba, bb = contacts.element_bounds(ga, a.width), contacts.element_bounds(gb, b.width)
        if a.net != b.net and not (
            bb[1] < ba[0] or bb[0] > ba[1] or bb[3] < ba[2] or bb[2] > ba[3]
        ):
            expected.add(frozenset((ga, gb)))
    with patch.object(contacts, "item_touches", return_value=False) as touches:
        topology.verify_no_new_shorts(authored, authored)
    actual = [frozenset((call.args[0], call.args[2])) for call in touches.call_args_list]
    assert set(actual) == expected
    assert len(actual) == len(expected)


@pytest.mark.parametrize("kind", ["route", "via", "copper", "void"])
def test_copper_via_and_void_short_mutations(kind: str) -> None:
    base = via_board()
    recipe = replace(
        base.padstacks[0],
        pads=tuple(
            replace(pad, shape="CIRCLE", width=D(1), height=D(1), offset=point(0, 0))
            for pad in base.padstacks[0].pads
        ),
    )
    shell = m.CopperShape("A", "TOP", Circle(point(0, 0), D(10)))
    original = replace(board(), padstacks=(recipe,))
    if kind == "route":
        original = replace(
            original,
            copper=m.BoardCopper((shell,)),
            routing=m.BoardRouting(routes=(route("B", -2, 12, 2),)),
        )
        changed = replace(original, routing=m.BoardRouting(routes=(route("B", -2, 10, 2),)))
    elif kind == "via":
        via = m.Via("B", point(0, 12), recipe.name, "TOP", "BOTTOM")
        original = replace(
            original, copper=m.BoardCopper((shell,)), routing=m.BoardRouting(vias=(via,))
        )
        changed = replace(original, routing=m.BoardRouting(vias=(replace(via, at=point(0, 10)),)))
    elif kind == "copper":
        other = m.CopperShape("B", "TOP", Circle(point(0, 12), D(1)))
        original = replace(original, copper=m.BoardCopper((shell, other)))
        changed = replace(
            original,
            copper=m.BoardCopper((shell, replace(other, boundary=Circle(point(0, 11), D(1))))),
        )
    else:
        original = replace(
            original,
            copper=m.BoardCopper((replace(shell, voids=(Circle(point(0, 0), D(5)),)),)),
            routing=m.BoardRouting(routes=(route("B", -1, 0, 1),)),
        )
        changed = replace(original, copper=m.BoardCopper((shell,)))
    topology.verify_no_new_shorts(original, original)
    with pytest.raises(PlainEDAError, match="Unit quantization caused distinct-net tracks"):
        topology.verify_no_new_shorts(original, changed)
    topology.verify_no_new_shorts(changed, changed)


def test_route_open_mutation_is_refused_by_model() -> None:
    first = m.RouteSegment(Line(point(-10, 0), point(0, 0)))
    second = m.RouteSegment(Line(point(0, 0), point(10, 0)))
    authored = board(m.Route("A", "TOP", D(1), (first, second)))
    converted = convert_board_units(authored, Units("um", 1)).board
    assert converted.routing.routes[0].segments[0].geometry.end == point(0, 0)
    with pytest.raises(PlainEDAError, match="Adjacent path segments"):
        replace(
            authored.routing.routes[0],
            segments=(
                first,
                replace(second, geometry=Line(point(1, 0), point(10, 0))),
            ),
        )
