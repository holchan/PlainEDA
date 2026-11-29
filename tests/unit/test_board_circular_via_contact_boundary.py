"""Exact circular via land contacts across source-only Board unit conversion."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from fractions import Fraction as F
from hashlib import sha256

import pytest

from plaineda.board import model as m
from plaineda.board.source import load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Line, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack


def point(x: str, y: str = "0") -> Point:
    return Point(D(x), D(y))


def board(root, kind: str, control: str) -> m.Board:
    offset_y = D(".0149")
    route_y = D("-.0149")
    land_radius = D(".014")
    width = D(".01")
    geometry = (
        Line(point(-1, route_y), point(1, route_y))
        if kind == "line"
        else Arc(point(-1, ".9851"), point(1, ".9851"), point(0, ".9851"))
    )
    net = "A" if control == "same_net" else "B"
    via = m.Via("A", point(0), "CIRCULAR", "TOP", "BOTTOM")
    if control == "preexisting":
        route_y = D(".0149")
        geometry = (
            Line(point(-1, route_y), point(1, route_y))
            if kind == "line"
            else Arc(point(-1, "1.0149"), point(1, "1.0149"), point(0, "1.0149"))
        )
    if control == "safe":
        route_y = D("-.0449")
        geometry = (
            Line(point(-1, route_y), point(1, route_y))
            if kind == "line"
            else Arc(point(-1, ".9551"), point(1, ".9551"), point(0, ".9551"))
        )
    if control == "false_refusal":
        offset_y = D("-.0249")
        via = m.Via("A", point(0, ".0249"), "CIRCULAR", "TOP", "BOTTOM")
        geometry = (
            Line(point(-1), point(1))
            if kind == "line"
            else Arc(point(-1, 1), point(1, 1), point(0, 1))
        )
    recipe = Padstack(
        EntityId("padstack:circular"),
        "CIRCULAR",
        "THROUGH_VIA",
        Drill("CIRCLE_DRILL", D(".006"), D(".006"), "PLATED", point(0, offset_y)),
        (
            Pad("TOP", "REGULAR", "CIRCLE", land_radius * 2, land_radius * 2, point(0, offset_y)),
            Pad(
                "BOTTOM", "REGULAR", "CIRCLE", land_radius * 2, land_radius * 2, point(0, offset_y)
            ),
        ),
    )
    value = m.Board(
        EntityId("board:circular-via-contact"),
        "Circular via contact",
        Units("mm", 4),
        technology=m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")),),
        ),
        logical=m.BoardLogical(nets=(m.Net("A"), m.Net("B"))),
        padstacks=(recipe,),
        routing=m.BoardRouting(
            routes=(m.Route(net, "TOP", width, (m.RouteSegment(geometry),)),),
            vias=(via,),
        ),
    )
    return load(write_source(value, root / "board.toml")).value


def hashes(root):
    return {
        path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*.toml")
    }


@pytest.mark.parametrize("kind", ["line", "arc"])
@pytest.mark.parametrize(
    "control", ["new_contact", "safe", "preexisting", "same_net", "false_refusal"]
)
def test_circular_via_offset_contact_boundary(tmp_path, kind, control):
    target = Units("mm", 2)
    source_root = tmp_path / "original"
    original = board(source_root, kind, control)
    before = hashes(source_root)
    relocated = tmp_path / "relocated"
    shutil.copytree(source_root, relocated)
    shutil.rmtree(source_root)
    original = load(relocated / "board.toml").value

    if control == "new_contact":
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(original, target, source_only=True)
        assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
    else:
        result = convert_board_units(original, target, source_only=True)
        assert any(row.quantized for row in result.report)
        output = tmp_path / "converted" / "board.toml"
        restored = load(write_source(result.board, output)).value
        assert restored.logical == original.logical
        recipe = restored.padstacks[0]
        assert recipe.drill.kind == "CIRCLE_DRILL"
        assert recipe.drill.plating == "PLATED"
        assert recipe.drill.width == recipe.drill.height == D(".01")
        assert recipe.drill.width < recipe.pads[0].width == D(".03")
        assert recipe.drill.offset == recipe.pads[0].offset
        assert restored.routing.vias[0].from_layer == "TOP"
        assert restored.routing.vias[0].to_layer == "BOTTOM"
        assert not convert_board_units(restored, target, source_only=True).report
    assert hashes(relocated) == before


@pytest.mark.parametrize("kind", ["line", "arc"])
def test_circular_via_offset_contact_oracles(kind):
    source_offset = F(".0149")
    source_route = F("-.0149")
    source_gap = source_offset - source_route
    source_clearance = F(".014") + F(".01") / 2
    target_gap = F(".01") - F("-.01")
    assert source_gap == F(".0298") > source_clearance == F(".019")
    assert target_gap == F(".03") / 2 + F(".01") / 2 == F(".02")


@pytest.mark.parametrize("unsupported", ["noncircular", "flash", "managed"])
def test_uncertified_via_or_route_still_refuses(tmp_path, unsupported):
    original = board(tmp_path / "source", "line", "same_net")
    if unsupported == "managed":
        route = original.routing.routes[0]
        segment = replace(route.segments[0], static_fillet=m.StaticFillet(D(".02")))
        original = replace(
            original,
            routing=replace(original.routing, routes=(replace(route, segments=(segment,)),)),
        )
    else:
        recipe = original.padstacks[0]
        changes = {"shape": "OBLONG_X"} if unsupported == "noncircular" else {"flash": "TEST"}
        original = replace(
            original,
            padstacks=(
                replace(recipe, pads=tuple(replace(pad, **changes) for pad in recipe.pads)),
            ),
        )
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(original, Units("mm", 2), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
