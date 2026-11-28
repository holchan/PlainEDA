"""Source-only conversion bounds near an explicit copper opening."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import getcontext
from fractions import Fraction as F
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack


def opening_board(x: str, width: str, net: str, sign: int) -> m.Board:
    origin = Point(D(0), D(0))
    recipe = Padstack(
        EntityId("padstack:land"),
        "LAND",
        "THROUGH_VIA",
        Drill("CIRCLE_DRILL", D(".1"), D(".1"), "PLATED", origin),
        (Pad("TOP", "REGULAR", "CIRCLE", D(width), D(width), origin),),
    )
    return m.Board(
        EntityId("board:opening"),
        "Copper opening",
        Units("mm", 4),
        logical=m.BoardLogical(nets=(m.Net("A"), m.Net("B"))),
        padstacks=(recipe,),
        routing=m.BoardRouting(vias=(m.Via(net, Point(sign * D(x), D(0)), "LAND", "TOP", "TOP"),)),
        copper=m.BoardCopper(
            (
                m.CopperShape(
                    "A",
                    "TOP",
                    Circle(origin, D("3.04")),
                    voids=(Circle(Point(sign * D("-.04"), D(0)), D("1.04")),),
                ),
            )
        ),
    )


def inner_overlap(value: m.Board) -> F:
    """Signed radial overlap; the land is strictly inside the outer circle."""
    via = value.routing.vias[0]
    shape = value.copper.shapes[0]
    outer, hole = shape.boundary, shape.voids[0]
    assert isinstance(outer, Circle) and isinstance(hole, Circle)
    radius = F(value.padstacks[0].pads[0].width) / 2
    assert via.at.y == hole.center.y == outer.center.y == 0
    assert abs(F(hole.center.x) - F(outer.center.x)) + F(hole.radius) < F(outer.radius)
    assert abs(F(via.at.x) - F(outer.center.x)) + radius < F(outer.radius)
    return abs(F(via.at.x) - F(hole.center.x)) + radius - F(hole.radius)


@pytest.mark.parametrize("sign", [-1, 1])
@pytest.mark.parametrize(
    ("x", "width", "net", "before", "after", "diagnostic"),
    [
        (".94", ".34", "A", ".11", ".05", "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"),
        (".84", ".34", "A", ".01", "-.05", "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"),
        (".74", ".34", "A", "-.09", "-.15", None),
        ("1.14", ".34", "A", ".31", ".25", None),
        (".74", ".34", "B", "-.09", "-.15", None),
        (".86", ".24", "B", "-.02", "0", "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"),
    ],
    ids=[
        "preserved-uncertified",
        "real-open",
        "separated",
        "center-witness",
        "cross-net-gap",
        "new-short",
    ],
)
def test_explicit_opening_contact_bounds_and_relocation(
    tmp_path: Path,
    sign: int,
    x: str,
    width: str,
    net: str,
    before: str,
    after: str,
    diagnostic: str | None,
) -> None:
    authored = source.write_source(
        opening_board(x, width, net, sign), tmp_path / "authored" / "board.toml"
    )
    loaded = source.load(authored).value
    assert inner_overlap(loaded) == F(before)
    exact = convert_board_units(loaded, Units("um", 2), source_only=True)
    assert not any(row.quantized for row in exact.report)
    restored = convert_board_units(exact.board, loaded.units, source_only=True).board
    assert source.data(restored) == source.data(loaded)
    origin = Point(D(0), D(0))
    rounded_width = D(width).quantize(D(".1"))
    expected_target = replace(
        loaded,
        units=Units("mm", 1),
        padstacks=(
            replace(
                loaded.padstacks[0],
                pads=(
                    replace(loaded.padstacks[0].pads[0], width=rounded_width, height=rounded_width),
                ),
            ),
        ),
        routing=m.BoardRouting(
            vias=(replace(loaded.routing.vias[0], at=Point(sign * D(x).quantize(D(".1")), D(0))),)
        ),
        copper=m.BoardCopper(
            (m.CopperShape("A", "TOP", Circle(origin, D(3)), voids=(Circle(origin, D(1)),)),)
        ),
    )
    assert inner_overlap(source.from_data(source.data(expected_target))) == F(after)

    shutil.copytree(authored.parent, tmp_path / "relocated")
    shutil.rmtree(authored.parent)
    relocated = source.load(tmp_path / "relocated" / authored.name).value
    assert source.data(relocated) == source.data(loaded)
    for generation, value in enumerate((loaded, relocated)):
        getcontext().clear_flags()
        if diagnostic is not None:
            with pytest.raises(PlainEDAError) as caught:
                convert_board_units(value, Units("mm", 1), source_only=True)
            assert caught.value.diagnostic.code == diagnostic
        else:
            converted = convert_board_units(value, Units("mm", 1), source_only=True)
            assert any(row.quantized for row in converted.report)
            assert inner_overlap(converted.board) == F(after)
            path = source.write_source(
                converted.board, tmp_path / f"converted-{generation}" / "board.toml"
            )
            reloaded = source.load(path).value
            assert source.data(reloaded) == source.data(converted.board)
            assert convert_board_units(reloaded, reloaded.units, source_only=True).report == ()
        assert not any(getcontext().flags.values())
