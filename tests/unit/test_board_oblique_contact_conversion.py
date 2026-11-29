"""Finite exact frames preserve oblique round-stroke contact certificates."""

from dataclasses import replace
from decimal import Decimal as D
from fractions import Fraction as F

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Line, Point
from plaineda.core.values import EntityId, Units, decimal_from_fraction


def point(x: str | int, y: str | int) -> Point:
    return Point(D(x), D(y))


def oblique_board(*, opening: bool = False, excluded: bool = False, net: str = "A") -> m.Board:
    # u=(3/5,4/5), n=(-4/5,3/5). Only the arc interior reaches the line.
    start, end = (
        (point("3.024", "4.032"), point("-3.024", "-4.032"))
        if opening
        else (point(3, 4), point(-3, -4))
    )
    left, right = (
        (point("-7.864", "-.352"), point("-1.864", "7.648"))
        if opening
        else (point("-7.832", "-.376"), point("-1.832", "7.624"))
    )
    width = D(1) if net == "B" else D("1.04")
    return source.from_data(
        source.data(
            m.Board(
                EntityId("board:oblique-contact"),
                "Oblique contact",
                Units("mm", 4),
                logical=m.BoardLogical(nets=(m.Net("A"), m.Net("B"))),
                routing=m.BoardRouting(
                    (
                        m.Route(
                            "A",
                            "TOP",
                            width,
                            (m.RouteSegment(Arc(start, end, point(0, 0), excluded)),),
                        ),
                        m.Route(net, "TOP", width, (m.RouteSegment(Line(left, right)),)),
                    )
                ),
            )
        )
    )


def test_literal_oblique_interior_contact() -> None:
    value = oblique_board()
    # Exact source and target normal distances, independently of the predicate.
    assert F("6.04") - 5 == F("1.04")
    assert -F(4, 5) * F("-1.8") + F(3, 5) * F("7.6") - 5 == 1
    converted = convert_board_units(value, Units("mm", 1), source_only=True)
    assert converted.board.units == Units("mm", 1)


@pytest.mark.parametrize("control", ["opening", "excluded", "distinct-net"])
def test_literal_controls(control: str) -> None:
    value = oblique_board(
        opening=control == "opening",
        excluded=control == "excluded",
        net="B" if control == "distinct-net" else "A",
    )
    if control == "excluded":
        assert convert_board_units(value, Units("mm", 1), source_only=True).board.units == Units(
            "mm", 1
        )
    else:
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(value, Units("mm", 1), source_only=True)
        assert caught.value.diagnostic.code == (
            "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
            if control == "distinct-net"
            else "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
        )


def transformed(
    value: m.Board,
    *,
    sign: int,
    reflected: bool,
    reverse_arc: bool,
    reverse_line: bool,
    order: bool,
    displaced: bool,
) -> m.Board:
    def move(p: Point) -> Point:
        return Point(
            decimal_from_fraction(sign * F(p.x) + (F("12.3") if displaced else 0)),
            decimal_from_fraction(
                sign * (-1 if reflected else 1) * F(p.y) + (F("-7.1") if displaced else 0)
            ),
        )

    arc_route, line_route = value.routing.routes
    arc, line = arc_route.segments[0].geometry, line_route.segments[0].geometry
    assert isinstance(arc, Arc) and isinstance(line, Line)
    start, end = (arc.end, arc.start) if reverse_arc else (arc.start, arc.end)
    arc = Arc(move(start), move(end), move(arc.center), arc.clockwise ^ reflected ^ reverse_arc)
    start, end = (line.end, line.start) if reverse_line else (line.start, line.end)
    routes = (
        replace(arc_route, segments=(m.RouteSegment(arc),)),
        replace(line_route, segments=(m.RouteSegment(Line(move(start), move(end))),)),
    )
    return source.from_data(
        source.data(replace(value, routing=m.BoardRouting(routes[::-1] if order else routes)))
    )


@pytest.mark.parametrize("sign", [-1, 1])
@pytest.mark.parametrize("reflected", [False, True])
@pytest.mark.parametrize("reverse_arc", [False, True])
@pytest.mark.parametrize("reverse_line", [False, True])
@pytest.mark.parametrize("order", [False, True])
@pytest.mark.parametrize("displaced", [False, True])
@pytest.mark.parametrize("opening", [False, True])
def test_public_orientation_and_displaced_sweep(
    sign: int,
    reflected: bool,
    reverse_arc: bool,
    reverse_line: bool,
    order: bool,
    displaced: bool,
    opening: bool,
) -> None:
    from decimal import getcontext

    value = transformed(
        oblique_board(opening=opening),
        sign=sign,
        reflected=reflected,
        reverse_arc=reverse_arc,
        reverse_line=reverse_line,
        order=order,
        displaced=displaced,
    )
    before = source.data(value)
    getcontext().clear_flags()
    if opening:
        # Radius 5.04 + allowance 1.04 = 6.08; target 5 + 1 < 6.08.
        with pytest.raises(PlainEDAError, match="physical same-net partition"):
            convert_board_units(value, Units("mm", 1), source_only=True)
    else:
        result = convert_board_units(value, Units("mm", 1), source_only=True)
        assert result.board.logical == value.logical
        assert any(row.quantized for row in result.report)
    assert source.data(value) == before
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize(
    ("x1", "y", "x2", "width_a", "width_b", "expected"),
    [
        ("-3", "6", "3", "1", "1", True),
        ("-3", "6.0001", "3", "1", "1", False),
        ("-3", "6", "3", ".4", "1.6", True),
        ("-3", "6", "3", ".4", "1.5998", False),
        ("5.8", "-.6", "7.8", "1", "1", True),
        ("5.8001", "-.6", "7.8001", "1", "1", False),
        ("-3", "5", "3", "0", "0", True),
        ("-3", "5.0001", "3", "0", "0", False),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_exact_width_and_round_cap_boundaries(
    x1: str,
    y: str,
    x2: str,
    width_a: str,
    width_b: str,
    expected: bool,
    reverse: bool,
) -> None:
    from plaineda.board.conversion_contacts import exact_arc_line_contact

    def rotate(x: str, y: str) -> Point:
        return Point(
            decimal_from_fraction(F(3, 5) * F(x) - F(4, 5) * F(y)),
            decimal_from_fraction(F(4, 5) * F(x) + F(3, 5) * F(y)),
        )

    arc = Arc(point(3, 4), point(-3, -4), point(0, 0))
    line = Line(rotate(x1, y), rotate(x2, y))
    if reverse:
        line = Line(line.end, line.start)
    assert exact_arc_line_contact(arc, D(width_a), line, D(width_b)) is expected


@pytest.mark.parametrize(
    ("end", "kind"),
    [
        (point(1, 1), "irrational"),
        (point(5, 12), "nonterminating"),
        (point(".6", ".8"), "finite"),
    ],
)
def test_uncertified_frames_return_unknown(end: Point, kind: str) -> None:
    from decimal import localcontext

    from plaineda.board.conversion_contacts import exact_arc_line_contact

    arc = Arc(point(3, 4), point(-3, -4), point(0, 0))
    with localcontext() as context:
        context.prec = 2
        context.clear_flags()
        result = exact_arc_line_contact(arc, D(1), Line(point(0, 0), end), D(1))
        assert result is (False if kind == "finite" else None)
        assert not any(context.flags.values())


@pytest.mark.parametrize("bad", ["zero", "unequal"])
def test_uncertified_arc_radii_remain_unknown(bad: str) -> None:
    from plaineda.board.conversion_contacts import exact_arc_line_contact

    if bad == "zero":
        with pytest.raises(PlainEDAError) as caught:
            Arc(point(0, 0), point(-6, -8), point(0, 0))
        assert caught.value.diagnostic.code == "INVALID_ARC"
        return
    arc = Arc(point(3, 4), point(-6, -8), point(0, 0))
    assert exact_arc_line_contact(arc, D(1), Line(point(-3, 4), point(3, 12)), D(1)) is None


@pytest.mark.parametrize("managed", ["dynamic", "static", "taper"])
def test_managed_route_exclusions(managed: str) -> None:
    value = oblique_board()
    route, other = value.routing.routes
    if managed == "dynamic":
        route = replace(route, dynamic_fillet=m.DynamicFilletPolicy())
    elif managed == "static":
        route = replace(
            route, segments=(replace(route.segments[0], static_fillet=m.StaticFillet(D(".2"))),)
        )
    else:
        route = replace(route, segments=(replace(route.segments[0], taper=m.Taper(D("1.04"))),))
    with pytest.raises(PlainEDAError):
        convert_board_units(
            replace(value, routing=m.BoardRouting((route, other))), Units("mm", 1), source_only=True
        )


def test_uncertified_target_does_not_certify_preservation() -> None:
    value = oblique_board()
    route, line = value.routing.routes
    line = replace(
        line, segments=(m.RouteSegment(Line(point("-4.862", "3.584"), point("-4.802", "3.664"))),)
    )
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(
            source.from_data(source.data(replace(value, routing=m.BoardRouting((route, line))))),
            Units("mm", 1),
            source_only=True,
        )


@pytest.mark.parametrize("target", [Units("um", 2), Units("mm", 1)])
def test_relocated_source_only_reconstruction(tmp_path, target: Units) -> None:
    import shutil

    value = oblique_board()
    authored = source.write_source(value, tmp_path / "authored" / "board.toml")
    loaded = source.load(authored).value
    result = convert_board_units(loaded, target, source_only=True)
    assert any(row.quantized for row in result.report) == (target.name == "mm")
    if target.name == "um":
        restored = convert_board_units(result.board, value.units, source_only=True).board
        assert source.data(restored) == source.data(value)
    output = source.write_source(result.board, tmp_path / "converted" / "board.toml")
    shutil.copytree(output.parent, tmp_path / "relocated")
    shutil.rmtree(authored.parent)
    shutil.rmtree(output.parent)
    reloaded = source.load(tmp_path / "relocated" / "board.toml").value
    assert source.data(reloaded) == source.data(result.board)
    second = source.write_source(reloaded, tmp_path / "second" / "board.toml")
    assert source.data(source.load(second).value) == source.data(reloaded)
    assert convert_board_units(reloaded, target, source_only=True).report == ()


def test_uncertified_source_does_not_certify_separation() -> None:
    value = oblique_board(excluded=True)
    arc, route = value.routing.routes
    # Quantization restores a 3-4-5 target line; the source frame is irrational.
    route = replace(
        route, segments=(m.RouteSegment(Line(point("-7.832", "-.376"), point("-1.8321", "7.624"))),)
    )
    value = source.from_data(source.data(replace(value, routing=m.BoardRouting((arc, route)))))
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(value, Units("mm", 1), source_only=True)


@pytest.mark.parametrize("control", ["excluded", "distinct-net"])
@pytest.mark.parametrize("reflected", [False, True])
@pytest.mark.parametrize("order", [False, True])
def test_oriented_separation_controls(control: str, reflected: bool, order: bool) -> None:
    value = transformed(
        oblique_board(
            excluded=control == "excluded", net="B" if control == "distinct-net" else "A"
        ),
        sign=-1,
        reflected=reflected,
        reverse_arc=True,
        reverse_line=True,
        order=order,
        displaced=True,
    )
    if control == "excluded":
        assert convert_board_units(value, Units("mm", 1), source_only=True).board.units == Units(
            "mm", 1
        )
    else:
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(value, Units("mm", 1), source_only=True)
        assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
