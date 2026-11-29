"""Exact axis-aligned stroke contacts preserve source-only Board partitions."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction as F
from hashlib import sha256

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.conversion_contacts import exact_arc_line_contact
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Line, Point
from plaineda.core.values import EntityId, Units


def point(x, y):
    return Point(D(str(x)), D(str(y)))


def transform(p, turns, mirrored):
    x, y = (-p.x if mirrored else p.x), p.y
    for _ in range(turns):
        x, y = -y, x
    return Point(x + D(4), y - D(3))


def fixture(control, turns, mirrored, override):
    def pose(p):
        return transform(p, turns, mirrored)

    y = "2.08" if control == "open" else "2.2" if control == "gap" else "2.04"
    if control == "new_short":
        y = "2.049"
    width = D(1) if control == "new_short" else D("1.04")
    arc = Arc(
        pose(point(1, ".04")),
        pose(point(-1, ".04")),
        pose(point(0, ".04")),
        (control == "excluded") != mirrored,
    )
    line = Line(pose(point(-3, y)), pose(point(3, y)))
    if control == "oblique":
        line = replace(line, end=pose(point(3, "2.149")))
    routes = tuple(
        m.Route(
            "B" if i and control in ("new_short", "existing_short") else "A",
            "TOP",
            D(".2") if override else width,
            (m.RouteSegment(g, width=width if override else None),),
            dynamic_fillet=m.DynamicFilletPolicy() if control == "managed" else None,
        )
        for i, g in enumerate((arc, line))
    )
    return m.Board(
        EntityId("board:arc-line"),
        "Arc line contact",
        Units("mm", 4),
        logical=m.BoardLogical((m.Net("A"), m.Net("B"))),
        routing=m.BoardRouting(routes),
    )


def hashes(root):
    return {
        p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*.toml")
    }


@pytest.mark.parametrize(
    "start,end,clockwise,line_start,line_end,width,expected",
    (
        ((1, 0), (-1, 0), False, (-3, "1.2"), (3, "1.2"), ".2", True),
        ((1, 0), (-1, 0), False, (-3, "1.2001"), (3, "1.2001"), ".2", False),
        ((1, 0), (-1, 0), True, (-3, "1.2"), (3, "1.2"), ".2", False),
        ((1, 0), (-1, 0), True, ("1.12", ".16"), (2, ".16"), ".2", True),
        ((1, 0), (-1, 0), True, ("1.1201", ".16"), (2, ".16"), ".2", False),
        ((1, 0), (-1, 0), False, (-3, 1), (3, 1), "0", True),
        ((1, 0), (-1, 0), False, (2, 1), (3, 1), "0", False),
        ((1, 0), (-1, 0), False, (-2, ".6"), (2, ".6"), "0", True),
        ((1, 1), (-1, 1), False, (-3, "1.414"), (3, "1.414"), "0", True),
        ((1, 1), (-1, 1), False, (-3, "1.415"), (3, "1.415"), "0", False),
        ((1, 0), (0, 1), True, (-2, -1), (2, -1), "0", True),
        ((1, 0), (0, 1), False, (-2, -1), (2, -1), "0", False),
        ((1, 0), (-1, 0), False, (0, 1), (0, 2), "0", True),
        ((1, 0), (0, 2), False, (-3, 1), (3, 1), ".2", None),
        ((1, 0), (-1, 0), False, (-3, 1), (3, 2), ".2", None),
    ),
)
@pytest.mark.parametrize("turns,mirrored", [(t, m) for t in range(4) for m in (False, True)])
def test_literal_axis_line_distances(
    start, end, clockwise, line_start, line_end, width, expected, turns, mirrored
):
    def pose(p):
        return transform(point(*p), turns, mirrored)

    arc = Arc(pose(start), pose(end), pose((0, 0)), clockwise != mirrored)
    line = Line(pose(line_start), pose(line_end))
    widths = ((D(width), D(width)), (D(0), D(width) * 2), (D(width) * 2, D(0)))
    for precision in (2, 28):
        with localcontext() as context:
            context.prec = precision
            for signal in context.traps:
                context.traps[signal] = True
            context.clear_flags()
            for arc_width, line_width in widths:
                for sweep in (arc, Arc(arc.end, arc.start, arc.center, not arc.clockwise)):
                    for segment in (line, Line(line.end, line.start)):
                        assert (
                            exact_arc_line_contact(sweep, arc_width, segment, line_width)
                            is expected
                        )
            assert not any(context.flags.values())


@pytest.mark.parametrize(
    "control",
    (
        "preserved",
        "open",
        "gap",
        "new_short",
        "existing_short",
        "excluded",
        "exact",
        "no_op",
        "oblique",
        "managed",
    ),
)
@pytest.mark.parametrize("turns,mirrored", [(t, m) for t in range(4) for m in (False, True)])
@pytest.mark.parametrize("override", (False, True))
def test_public_axis_line_contact_controls(tmp_path, control, turns, mirrored, override):
    value = fixture(control, turns, mirrored, override)
    authored = source.write_source(value, tmp_path / "authored/board.toml")
    value = source.load(authored).value
    before = hashes(authored.parent)
    target = Units("um", 2) if control == "exact" else Units("mm", 4 if control == "no_op" else 1)
    expected = (
        "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
        if control == "new_short"
        else "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
        if control in ("open", "oblique", "managed")
        else None
    )
    # The interior gap is 1 mm at the target tangent; both endpoint caps miss.
    assert F("2.04") - F(".04") - 1 < F("1.04")
    assert F("2.08") - F(".04") - 1 == F("1.04")
    assert F("2.1") - 1 > 1
    assert F("2.04") - F(".04") > F("1.04")

    def convert(board):
        with localcontext() as context:
            context.prec = 2
            context.clear_flags()
            if expected:
                with pytest.raises(PlainEDAError) as error:
                    convert_board_units(board, target, source_only=True)
                assert error.value.diagnostic.code == expected
                result = None
            else:
                result = convert_board_units(board, target, source_only=True)
                assert result.board.logical == board.logical
                assert tuple(
                    segment.width is not None
                    for route in result.board.routing.routes
                    for segment in route.segments
                ) == tuple(
                    segment.width is not None
                    for route in board.routing.routes
                    for segment in route.segments
                )
                if control == "exact":
                    assert not any(row.quantized for row in result.report)
            assert not any(context.flags.values())
            return result

    result = convert(value)
    assert hashes(authored.parent) == before
    shutil.copytree(authored.parent, tmp_path / "relocated")
    shutil.rmtree(authored.parent)
    relocated = source.load(tmp_path / "relocated/board.toml").value
    repeated = convert(relocated)
    assert hashes(tmp_path / "relocated") == before
    if result is not None and repeated is not None:
        assert source.data(repeated.board) == source.data(result.board)
        written = source.write_source(result.board, tmp_path / "converted/board.toml")
        loaded = source.load(written).value
        assert source.data(loaded) == source.data(result.board)
        assert convert_board_units(loaded, target, source_only=True).report == ()
