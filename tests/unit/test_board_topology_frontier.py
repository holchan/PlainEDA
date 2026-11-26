"""Explicit via endpoints must reach their route's conductor layer."""

from dataclasses import replace
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from tests.fixtures.board_vias import via_board


def endpoint_board(layer="INNER", *, span=("TOP", "DEEP"), end=False):
    base = via_board()
    via = replace(base.routing.vias[0], from_layer=span[0], to_layer=span[1])
    route = base.routing.routes[0]
    if end:
        via = replace(via, at=route.segments[-1].geometry.end)
    locator = m.ViaLocator(via.at, via.padstack, *span)
    route = replace(
        route,
        layer=layer,
        start_via=None if end else locator,
        end_via=locator if end else None,
    )
    return replace(
        base,
        technology=m.BoardTechnology(
            layers=(m.Layer("INNER"), m.Layer("DEEP")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER", "DEEP", "BOTTOM")),),
        ),
        routing=m.BoardRouting(routes=(route,), vias=(via,)),
    )


@pytest.mark.parametrize("end", [False, True])
@pytest.mark.parametrize("span", [("TOP", "DEEP"), ("DEEP", "TOP")])
def test_explicit_via_endpoint_refuses_layer_outside_span(end, span):
    with pytest.raises(PlainEDAError) as caught:
        endpoint_board("BOTTOM", span=span, end=end)
    assert caught.value.diagnostic.code == "BOARD_INVALID_ROUTE_ENDPOINT"
    assert "span" in caught.value.diagnostic.message


@pytest.mark.parametrize("end", [False, True])
@pytest.mark.parametrize("layer", ["TOP", "INNER", "DEEP"])
@pytest.mark.parametrize("span", [("TOP", "DEEP"), ("DEEP", "TOP")])
def test_span_endpoints_and_interior_layers_survive_source_roundtrip(layer, span, end):
    board = endpoint_board(layer, span=span, end=end)
    assert compare(board, source.from_data(source.data(board))) == ()


def test_implicit_through_span_and_unasserted_geometry_keep_existing_meaning():
    board = endpoint_board("BOTTOM", span=("", ""))
    assert compare(board, source.from_data(source.data(board))) == ()
    board = endpoint_board()
    route = replace(board.routing.routes[0], layer="BOTTOM", start_via=None)
    unasserted = replace(board, routing=replace(board.routing, routes=(route,)))
    assert source.from_data(source.data(unasserted)).routing.routes[0].start_via is None


def test_endpoint_locator_net_position_and_ambiguity_refusals_remain():
    board = endpoint_board()
    via = board.routing.vias[0]
    for vias, code in (
        ((via, via), "BOARD_INVALID_VIA_LOCATOR"),
        ((replace(via, net="SIG_B"),), "BOARD_INVALID_VIA_LOCATOR"),
        ((replace(via, padstack="BOARD_GENERIC"),), "BOARD_INVALID_VIA_LOCATOR"),
    ):
        with pytest.raises(PlainEDAError) as caught:
            replace(board, routing=replace(board.routing, vias=vias))
        assert caught.value.diagnostic.code == code
    route = replace(board.routing.routes[0], end_via=board.routing.routes[0].start_via)
    with pytest.raises(PlainEDAError) as caught:
        replace(board, routing=replace(board.routing, routes=(route,)))
    assert caught.value.diagnostic.code == "BOARD_INVALID_ROUTE_ENDPOINT"


def test_public_source_edit_refuses_disconnected_span_and_relocates(tmp_path: Path):
    board = endpoint_board()
    first = source.write_source(board, tmp_path / "first" / "board.toml")
    loaded = source.load(first).value
    second = source.write_source(loaded, tmp_path / "relocated" / "board.toml")
    restored = source.load(second).value
    assert compare(board, restored) == ()
    assert source.data(restored) == source.data(loaded)
    for relative in ("board.toml", "board.sources/routing.toml", "board.sources/technology.toml"):
        assert (first.parent / relative).read_bytes() == (second.parent / relative).read_bytes()
    routing = first.parent / "board.sources" / "routing.toml"
    text = routing.read_text(encoding="utf-8")
    routing.write_text(text.replace('layer = "INNER"', 'layer = "BOTTOM"'), encoding="utf-8")
    with pytest.raises(PlainEDAError) as caught:
        source.load(first)
    assert caught.value.diagnostic.code == "BOARD_INVALID_ROUTE_ENDPOINT"


def test_span_must_be_resolved_within_one_stackup():
    board = endpoint_board()
    technology = replace(
        board.technology,
        stackups=(
            m.Stackup("PRIMARY", ("TOP", "BOTTOM")),
            m.Stackup("UPPER", ("TOP", "INNER")),
            m.Stackup("LOWER", ("INNER", "DEEP", "BOTTOM")),
        ),
    )
    with pytest.raises(PlainEDAError) as caught:
        replace(board, technology=technology)
    assert caught.value.diagnostic.code == "BOARD_INVALID_ROUTE_ENDPOINT"
