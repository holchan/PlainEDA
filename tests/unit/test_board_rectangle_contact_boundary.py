"""Exact unequal rectangular land contacts across source-only Board grids."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from fractions import Fraction as F
from hashlib import sha256

import pytest

from plaineda.board import model as m
from plaineda.board.conversion_topology import component_contact_items
from plaineda.board.source import load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Line, Point
from plaineda.core.values import EntityId, Units, decimal_from_fraction
from plaineda.footprint.contacts import Drill, Pad, Padstack
from tests.unit.test_board_square_contact_conversion import footprint, pin


def point(x, y=0):
    return Point(D(str(x)), D(str(y)))


def hashes(root):
    return {
        p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*.toml")
    }


def rectangle_board(root, kind, control, target, *, net="B", offset=False, vertical=False):
    quantum = F(target.millimeters) / F(".001") / 10**target.accuracy

    def value(n):
        return decimal_from_fraction(F(str(n)) * quantum)

    def pose(x, y):
        return point(value(y), value(x)) if vertical else point(value(x), value(y))

    separation = {"new_contact": "3.1", "safe": "11.1", "preexisting": "2.9", "opening": "4.8"}[
        control
    ]
    # Opening: 2.7 + 2.2 > 4.8 before rounding; 2.5 + 2 < 5 after.
    height, width = ("5.4", "4.4") if control == "opening" else ("4", "2")
    at = pose(0, separation if kind == "line" else F(100) + F(separation))
    pad_offset = pose(2, 1) if offset else point(0)
    at = point(at.x - pad_offset.x, at.y - pad_offset.y)
    pad = Pad(
        "TOP",
        "REGULAR",
        "RECTANGLE",
        value(height if vertical else 20),
        value(20 if vertical else height),
        pad_offset,
    )
    recipe = Padstack(
        EntityId("padstack:rectangle"),
        "RECT",
        "THROUGH_VIA",
        Drill("CIRCLE_DRILL", value(2), value(2), "PLATED", point(0)),
        (pad, replace(pad, selector="BOTTOM")),
    )
    geometry = (
        Line(pose(-100, 0), pose(100, 0))
        if kind == "line"
        else Arc(pose(100, 0), pose(-100, 0), pose(0, 0), vertical)
    )
    board = m.Board(
        EntityId("board:rectangle"),
        "Rectangle contact",
        Units("um", 4),
        logical=m.BoardLogical(nets=(m.Net("A"), *((m.Net(net),) if net != "A" else ()))),
        padstacks=(recipe,),
        routing=m.BoardRouting(
            (m.Route(net, "TOP", value(width), (m.RouteSegment(geometry),)),),
            (m.Via("A", at, "RECT"),),
        ),
    )
    return load(write_source(board, root / "board.toml")).value


@pytest.mark.parametrize("kind", ["line", "arc"])
@pytest.mark.parametrize(
    "target", [Units("mm", 2), Units("mil", 2), Units("in", 4), Units("um", 0)]
)
@pytest.mark.parametrize("control", ["new_contact", "safe", "preexisting", "opening"])
@pytest.mark.parametrize("offset,vertical", [(False, False), (True, True)])
def test_rectangle_via_contact_boundary(tmp_path, kind, target, control, offset, vertical):
    net = "A" if control == "opening" else "B"
    board = rectangle_board(
        tmp_path / "original", kind, control, target, net=net, offset=offset, vertical=vertical
    )
    before = hashes(tmp_path / "original")
    relocated = tmp_path / "relocated"
    shutil.copytree(tmp_path / "original", relocated)
    shutil.rmtree(tmp_path / "original")
    board = load(relocated / "board.toml").value
    if control in {"new_contact", "opening"}:
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(board, target, source_only=True)
        expected = (
            "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
            if control == "new_contact"
            else "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
        )
        assert caught.value.diagnostic.code == expected
    else:
        result = convert_board_units(board, target, source_only=True)
        assert any(row.quantized for row in result.report)
        restored = load(write_source(result.board, tmp_path / "target/board.toml")).value
        assert restored.logical == board.logical
        assert restored.routing.vias[0].padstack == "RECT"
        assert restored.padstacks[0].pads[0].width != restored.padstacks[0].pads[0].height
        again = convert_board_units(restored, target, source_only=True)
        assert not again.report
    assert hashes(relocated) == before


@pytest.mark.parametrize("kind", ["line", "arc"])
@pytest.mark.parametrize("control", ["new_contact", "safe", "preexisting"])
def test_rectangle_same_net_partitions_remain_accepted(tmp_path, kind, control):
    target = Units("mm", 2)
    board = rectangle_board(tmp_path / "source", kind, control, target, net="A")
    assert convert_board_units(board, target, source_only=True).board.units == target


@pytest.mark.parametrize(
    "declared", [Units("mm", 6), Units("mil", 6), Units("in", 6), Units("um", 4)]
)
@pytest.mark.parametrize("kind", ["line", "arc"])
def test_unequal_smd_declaring_units_exact_reconstruction(tmp_path, declared, kind):
    scale = F(declared.millimeters)
    recipe = Padstack(
        EntityId("padstack:smd"),
        "SMD",
        "SMD",
        Drill("NONE", D(0), D(0), "NON_PLATED", point(0)),
        (
            Pad(
                "TOP",
                "REGULAR",
                "RECTANGLE",
                decimal_from_fraction(F(".254") / scale),
                decimal_from_fraction(F(".0508") / scale),
                point(0),
            ),
        ),
    )
    package = footprint(tmp_path, "package", declared, recipe, (pin("1", "SMD"),))
    geometry = (
        Line(point(-1, 0), point(1, 0))
        if kind == "line"
        else Arc(point(1, 0), point(-1, 0), point(0, 0))
    )
    board = m.Board(
        EntityId("board:smd"),
        "Unequal SMD",
        Units("mm", 6),
        footprints=(package,),
        placement=m.BoardPlacement(
            (
                m.Component(
                    "U1", package.id.value, point(0, ".03556" if kind == "line" else "1.03556")
                ),
            )
        ),
        logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1",)),)),
        routing=m.BoardRouting((m.Route("A", "TOP", D(".02032"), (m.RouteSegment(geometry),)),)),
    )
    path = write_source(board, tmp_path / "source/board.toml")
    board = load(path).value
    before = hashes(path.parent)
    contact = component_contact_items(board, 0)[0][2]
    assert isinstance(contact, m.CopperShape)
    result = convert_board_units(board, Units("um", 4), source_only=True)
    assert not any(row.quantized for row in result.report)
    converted = load(write_source(result.board, tmp_path / "target/board.toml")).value
    assert converted.logical == board.logical
    assert hashes(path.parent) == before


@pytest.mark.parametrize(
    "declared", [Units("mm", 6), Units("mil", 6), Units("in", 6), Units("um", 4)]
)
@pytest.mark.parametrize("kind", ["line", "arc"])
@pytest.mark.parametrize("control", ["new_contact", "safe", "preexisting", "opening"])
def test_unequal_smd_quantization_uses_declared_recipe_units(tmp_path, declared, kind, control):
    target = Units("mil", 2)
    net = "A" if control == "opening" else "B"
    via_board = rectangle_board(
        tmp_path / "via", kind, control, target, net=net, offset=True, vertical=True
    )
    factor = F(via_board.units.millimeters) / F(declared.millimeters)
    pad = via_board.padstacks[0].pads[0]
    pad = replace(
        pad,
        selector="TOP",
        width=decimal_from_fraction(F(pad.width) * factor),
        height=decimal_from_fraction(F(pad.height) * factor),
        offset=point(
            decimal_from_fraction(F(pad.offset.x) * factor),
            decimal_from_fraction(F(pad.offset.y) * factor),
        ),
    )
    recipe = replace(
        via_board.padstacks[0],
        usage="SMD",
        pads=(pad,),
        drill=Drill("NONE", D(0), D(0), "NON_PLATED", point(0)),
    )
    package = footprint(tmp_path, "package", declared, recipe, (pin("1", "RECT"),))
    board = replace(
        via_board,
        padstacks=(),
        footprints=(package,),
        placement=m.BoardPlacement(
            (m.Component("U1", package.id.value, via_board.routing.vias[0].at),)
        ),
        logical=m.BoardLogical(
            nets=(m.Net("A", pins=("U1.1",)), *((m.Net(net),) if net != "A" else ()))
        ),
        routing=replace(via_board.routing, vias=()),
    )
    path = write_source(board, tmp_path / "source/board.toml")
    board = load(path).value
    before = hashes(path.parent)
    if control in {"new_contact", "opening"}:
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(board, target, source_only=True)
        assert caught.value.diagnostic.code == (
            "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
            if control == "new_contact"
            else "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
        )
    else:
        result = convert_board_units(board, target, source_only=True)
        restored = load(write_source(result.board, tmp_path / "target/board.toml")).value
        assert restored.logical == board.logical
        assert not convert_board_units(restored, target, source_only=True).report
    assert hashes(path.parent) == before


def test_unsupported_via_land_still_refuses_quantized_partition(tmp_path):
    target = Units("mm", 2)
    board = rectangle_board(tmp_path / "source", "line", "preexisting", target, net="A")
    recipe = board.padstacks[0]
    board = replace(
        board,
        padstacks=(
            replace(recipe, pads=tuple(replace(pad, shape="OBLONG_X") for pad in recipe.pads)),
        ),
    )
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, target, source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"


@pytest.mark.parametrize(
    "separation,height,width,target_separation,target_height,target_width,source_touch,target_touch",
    [
        ("3.1", "4", "2", "3", "4", "2", False, True),
        ("11.1", "4", "2", "11", "4", "2", False, False),
        ("2.9", "4", "2", "3", "4", "2", True, True),
        ("4.8", "5.4", "4.4", "5", "5", "4", True, False),
    ],
)
def test_literal_cardinal_and_straight_boundary_oracles(
    separation,
    height,
    width,
    target_separation,
    target_height,
    target_width,
    source_touch,
    target_touch,
):
    assert (F(separation) <= (F(height) + F(width)) / 2) is source_touch
    assert (F(target_separation) <= (F(target_height) + F(target_width)) / 2) is target_touch
