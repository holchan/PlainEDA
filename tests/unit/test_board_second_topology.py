from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.board.validation import validate
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Point
from tests.fixtures.board_real_components import repeated_master_multinet_board


def test_repeated_master_multinet_topology_roundtrips_and_compares_semantically(
    tmp_path: Path,
) -> None:
    board = repeated_master_multinet_board(tmp_path / "authored")
    validate(board)

    manifest = write_source(board, tmp_path / "source" / "board.toml")
    reopened = load(manifest).value

    assert compare(board, reopened) == ()
    assert {component.footprint for component in reopened.placement.components} == {
        "R0402",
        "SMC0402",
    }
    assert len(reopened.placement.components) == 4
    assert {net.name: len(net.pins) for net in reopened.logical.nets} == {
        "MAIN": 2,
        "RETURN": 3,
        "CONTROL": 3,
    }
    assert {route.layer for route in reopened.routing.routes} == {"TOP", "BOTTOM"}
    assert len(reopened.routing.vias) == 3
    assert {region.name for region in reopened.constraints.regions} == {
        "POWER_REGION",
        "CONTROL_REGION",
    }


def test_second_topology_comparison_detects_semantic_owner_pose_route_and_rule_changes(
    tmp_path: Path,
) -> None:
    board = repeated_master_multinet_board(tmp_path / "authored")

    components = list(board.placement.components)
    components[0] = replace(components[0], refdes="R9")
    nets = tuple(
        replace(
            net,
            pins=tuple("R9." + pin[3:] if pin.startswith("R1.") else pin for pin in net.pins),
        )
        for net in board.logical.nets
    )
    wrong_refdes = replace(
        board,
        placement=replace(board.placement, components=tuple(components)),
        logical=replace(board.logical, nets=nets),
    )

    components = list(board.placement.components)
    components[0] = replace(components[0], at=Point(Decimal("16"), Decimal("20")))
    wrong_pose = replace(board, placement=replace(board.placement, components=tuple(components)))

    nets = list(board.logical.nets)
    nets[0] = replace(nets[0], pins=("R1.1",))
    nets[1] = replace(nets[1], pins=(*nets[1].pins, "R2.1"))
    wrong_net_owner = replace(board, logical=replace(board.logical, nets=tuple(nets)))

    routes = list(board.routing.routes)
    first_segment = routes[0].segments[0]
    assert isinstance(first_segment.geometry, Line)
    changed_end = Point(
        first_segment.geometry.end.x + Decimal("0.001"), first_segment.geometry.end.y
    )
    routes[0] = replace(
        routes[0],
        segments=(
            replace(first_segment, geometry=Line(first_segment.geometry.start, changed_end)),
        ),
    )
    wrong_route = replace(board, routing=replace(board.routing, routes=tuple(routes)))

    csets = list(board.constraints.csets)
    index = next(i for i, value in enumerate(csets) if value.name == "REGION_POWER")
    csets[index] = replace(
        csets[index],
        rules=(replace(csets[index].rules[0], value=Decimal("0.39")),),
    )
    wrong_rule = replace(
        board, constraints=replace(board.constraints, csets=tuple(csets))
    )

    for changed in (wrong_refdes, wrong_pose, wrong_net_owner, wrong_route, wrong_rule):
        assert compare(board, changed)


def test_second_topology_rejects_dangling_component_and_route_owners(tmp_path: Path) -> None:
    board = repeated_master_multinet_board(tmp_path / "authored")

    components = list(board.placement.components)
    components[0] = replace(components[0], footprint="MISSING_MASTER")
    with pytest.raises(PlainEDAError) as master_error:
        replace(board, placement=replace(board.placement, components=tuple(components)))
    assert master_error.value.diagnostic.code == "BOARD_DANGLING_FOOTPRINT_REFERENCE"

    routes = list(board.routing.routes)
    routes[0] = replace(routes[0], net="MISSING_NET")
    with pytest.raises(PlainEDAError) as route_error:
        replace(board, routing=replace(board.routing, routes=tuple(routes)))
    assert route_error.value.diagnostic.code == "BOARD_DANGLING_NET_REFERENCE"
