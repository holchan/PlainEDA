"""Literal swept-Arc/filled-rectangle contact and conversion oracles."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from hashlib import sha256

import pytest

from plaineda.board import model as m
from plaineda.board.conversion_contacts import exact_arc_rectangle_contact
from plaineda.board.source import load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Line, Path, Point
from plaineda.core.values import EntityId, Units
from tests.unit.test_board_pad_net_separation import fixture


def point(x, y):
    return Point(D(str(x)), D(str(y)))


# Each row gives start, end, clockwise, rectangle bounds, stroke width and contact.
CASES = (
    ((1, 0), (-1, 0), False, ("-.1", ".1", ".9", "1.2"), ".2", True),
    ((1, 0), (-1, 0), True, ("-.1", ".1", ".9", "1.2"), ".2", False),
    ((1, 0), (-1, 0), False, ("-.1", ".1", "1.1", "1.2"), ".2", True),
    ((1, 0), (-1, 0), False, ("-.1", ".1", "1.1001", "1.2"), ".2", False),
    ((1, 0), (-1, 0), False, ("-.1", ".1", "1.0999", "1.2"), ".2", True),
    ((1, 0), (-1, 0), False, (-2, 2, -2, 2), "0", True),
    ((1, 0), (-1, 0), False, ("-.1", ".1", ".1", ".2"), ".2", False),
    ((1, 0), (-1, 0), False, ("1.1", "1.2", "-.01", ".01"), ".2", True),
    ((1, 0), (-1, 0), False, ("1.1001", "1.2", "-.01", ".01"), ".2", False),
    ((1, 0), (-1, 0), True, ("1.08", "1.2", ".06", ".2"), ".2", True),
    ((1, 0), (-1, 0), True, ("1.08008", "1.2", ".06006", ".2"), ".2", False),
    ((1, 0), (-1, 0), False, (".66", ".8", ".88", "1.1"), ".2", True),
    ((1, 0), (-1, 0), False, (".66006", ".8", ".88008", "1.1"), ".2", False),
    ((1, 0), (0, 1), True, ("-1.01", "-.99", "-.01", ".01"), "0", True),
    ((1, 0), (0, 1), False, ("-1.01", "-.99", "-.01", ".01"), ".2", False),
    ((1, 0), (0, 1), False, (".59", ".61", ".79", ".81"), "0", True),
    ((1, 0), (0, 1), True, (".59", ".61", ".79", ".81"), ".2", False),
    ((1, 1), (-1, 1), False, ("-.1", ".1", "1.4", "1.5"), "0", True),
    ((1, 1), (-1, 1), False, ("-.1", ".1", "1.415", "1.5"), "0", False),
    ((1, 1), (-1, 1), False, (".65", ".67", "1.25", "1.26"), "0", True),
    ((1, 0), (-1, 0), False, ("-.1", ".1", 1, "1.2"), "0", True),
    ((1, 0), (-1, 0), False, ("-.1", ".1", "1.0001", "1.2"), "0", False),
)


def transformed(p, turns, mirrored, translated=False):
    x, y = (-p.x if mirrored else p.x), p.y
    for _ in range(turns):
        x, y = -y, x
    return Point(x + (D("2.5") if translated else D(0)), y - (D("3.25") if translated else D(0)))


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(
    "turns,mirrored", [(turn, mirror) for turn in range(4) for mirror in (False, True)]
)
def test_literal_contact_cases(case, turns, mirrored):
    start, end, clockwise, bounds, width, expected = case

    def transform(p):
        return transformed(p, turns, mirrored, True)

    arc = Arc(
        transform(point(*start)),
        transform(point(*end)),
        transform(point(0, 0)),
        clockwise != mirrored,
    )
    xmin, xmax, ymin, ymax = bounds
    vertices = tuple(
        transform(point(x, y)) for x, y in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax))
    )
    edges = tuple(Line(vertices[i], vertices[(i + 1) % 4]) for i in range(4))
    for precision in (2, 28):
        with localcontext() as context:
            context.prec = precision
            for signal in context.traps:
                context.traps[signal] = True
            context.clear_flags()
            assert exact_arc_rectangle_contact(arc, D(width), edges) is expected
            assert not any(context.flags.values())


def test_unequal_endpoint_radii_remain_uncertified():
    arc = Arc(point(1, 0), point(0, 2), point(0, 0))
    vertices = (point(-3, -3), point(3, -3), point(3, 3), point(-3, 3))
    edges = tuple(Line(vertices[i], vertices[(i + 1) % 4]) for i in range(4))
    assert exact_arc_rectangle_contact(arc, D(".2"), edges) is None


def hashes(root):
    return {
        p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*.toml")
    }


@pytest.mark.parametrize(
    "control",
    ("new_contact", "preexisting", "same_net", "safe", "excluded_sweep", "exact", "no_op"),
)
@pytest.mark.parametrize("side,turns", [(side, turn) for side in m.Side for turn in range(4)])
def test_public_rectangular_pin_arc_contacts(tmp_path, control, side, turns):
    board = fixture(tmp_path / "fixture", shape="RECTANGLE", local="90")
    y = (
        "1.049"
        if control in ("preexisting", "same_net")
        else "1.249"
        if control == "safe"
        else "1.149"
    )

    def transform(p):
        return transformed(p, turns, side == m.Side.BOTTOM)

    component = replace(
        board.placement.components[0], at=transform(point(0, y)), side=side, rotation=D(turns * 90)
    )
    arc = Arc(
        transform(point(1, 0)),
        transform(point(-1, 0)),
        transform(point(0, 0)),
        (control == "excluded_sweep") != (side == m.Side.BOTTOM),
    )
    board = replace(
        board,
        placement=m.BoardPlacement((component,)),
        routing=m.BoardRouting(
            (
                m.Route(
                    "A" if control == "same_net" else "B",
                    side.value.upper(),
                    D(".06"),
                    (m.RouteSegment(arc),),
                ),
            )
        ),
    )
    path = write_source(board, tmp_path / "original/board.toml")
    board = load(path).value
    before = hashes(path.parent)
    # At the upper cardinal, source separation .149 exceeds .03+.03;
    # mm/1 creates exact .1=.05+.05 tangency. Existing .049 contacts persist.
    assert D(".149") > D(".06") and D(".1") == D(".05") + D(".05")
    target = Units("um", 2) if control == "exact" else Units("mm", 4 if control == "no_op" else 1)
    with localcontext() as context:
        context.prec = 2
        context.clear_flags()
        if control == "new_contact":
            with pytest.raises(PlainEDAError) as error:
                convert_board_units(board, target, source_only=True)
            assert error.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
        else:
            result = convert_board_units(board, target, source_only=True)
            assert result.board.units == target
        assert not any(context.flags.values())
    assert hashes(path.parent) == before
    relocated = tmp_path / "relocated"
    shutil.copytree(path.parent, relocated)
    shutil.rmtree(path.parent)
    restored = load(relocated / "board.toml").value
    if control == "new_contact":
        with pytest.raises(PlainEDAError) as error:
            convert_board_units(restored, target, source_only=True)
        assert error.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
    else:
        converted = convert_board_units(restored, target, source_only=True)
        reloaded = load(write_source(converted.board, tmp_path / "converted/board.toml")).value
        assert reloaded.logical == board.logical
        again = convert_board_units(reloaded, target, source_only=True)
        assert not any(row.quantized for row in again.report)
    assert hashes(relocated) == before


@pytest.mark.parametrize("clockwise", (False, True))
def test_public_copper_rectangle_interior_contact_or_excluded_sweep(tmp_path, clockwise):
    arc = Arc(point(1, 0), point(-1, 0), point(0, 0), clockwise)
    vertices = (point("-.1", 1), point(".1", 1), point(".1", "1.249"), point("-.1", "1.249"))
    rectangle = Path(tuple(Line(vertices[i], vertices[(i + 1) % 4]) for i in range(4)), closed=True)
    board = m.Board(
        EntityId("board:arc-rectangle"),
        "Arc rectangle",
        Units("mm", 4),
        logical=m.BoardLogical((m.Net("A"),)),
        routing=m.BoardRouting((m.Route("A", "TOP", D(".2"), (m.RouteSegment(arc),)),)),
        copper=m.BoardCopper((m.CopperShape("A", "TOP", rectangle),)),
    )
    path = write_source(board, tmp_path / "original/board.toml")
    source = load(path).value
    before = hashes(path.parent)
    canonical_arc = Arc(point(-1, 0), point(1, 0), point(0, 0), not clockwise)
    assert source.routing.routes[0].segments[0].geometry == canonical_arc
    converted = convert_board_units(source, Units("mm", 1), source_only=True)
    assert converted.board.routing.routes[0].segments[0].geometry == canonical_arc
    target = load(write_source(converted.board, tmp_path / "target/board.toml")).value
    boundary = target.copper.shapes[0].boundary
    assert isinstance(boundary, Path) and boundary.closed and len(boundary.segments) == 4
    assert {frozenset((edge.start, edge.end)) for edge in boundary.segments} == {
        frozenset((point("-.1", 1), point(".1", 1))),
        frozenset((point(".1", 1), point(".1", "1.2"))),
        frozenset((point(".1", "1.2"), point("-.1", "1.2"))),
        frozenset((point("-.1", "1.2"), point("-.1", 1))),
    }
    assert hashes(path.parent) == before
