"""Public accepted-source conversion preserves physical connected partitions."""

from dataclasses import replace
from decimal import Decimal as D
from decimal import getcontext
from fractions import Fraction
from unittest.mock import patch

import pytest

from plaineda.board import conversion_contacts as contacts
from plaineda.board import model as m
from plaineda.board.source import data, from_data
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Cubic, Line, Path, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack


def point(x: str | int, y: str | int) -> Point:
    return Point(D(x), D(y))


def track(y: str, *, width: str = "1.04", net: str = "A") -> m.Route:
    return m.Route(net, "TOP", D(width), (m.RouteSegment(Line(point(-10, y), point(10, y))),))


def board(*routes: m.Route) -> m.Board:
    return m.Board(
        EntityId("board:continuity"),
        "Continuity",
        Units("mm", 4),
        logical=m.BoardLogical(nets=(m.Net("A"), m.Net("B"))),
        routing=m.BoardRouting(routes=routes),
    )


def accepted(value: m.Board) -> m.Board:
    return from_data(data(value))


@pytest.mark.parametrize("unit", ["mm", "um", "mil"])
@pytest.mark.parametrize("width", ["1.04", "1.05"])
@pytest.mark.parametrize("reverse", [False, True])
def test_public_tangent_and_overlap_open_is_refused(unit: str, width: str, reverse: bool) -> None:
    routes = (track("0.04", width=width), track("1.08", width=width))
    authored = accepted(
        replace(board(*(routes[::-1] if reverse else routes)), units=Units(unit, 4))
    )
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(authored, Units(unit, 1))
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("bridge", ["line", "via", "copper", "bottom-vias"])
def test_lost_redundant_direct_contact_keeps_partition(bridge: str) -> None:
    authored = board(track("0.04"), track("1.08"))
    if bridge == "line":
        route = m.Route("A", "TOP", D(".2"), (m.RouteSegment(Line(point(0, -1), point(0, 2))),))
        authored = replace(
            authored, routing=replace(authored.routing, routes=(*authored.routing.routes, route))
        )
    elif bridge == "copper":
        authored = replace(
            authored,
            copper=m.BoardCopper((m.CopperShape("A", "TOP", Circle(point(0, ".5"), D(1))),)),
        )
    else:
        recipe = Padstack(
            EntityId("padstack:via"),
            "VIA",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D(".2"), D(".2"), "PLATED", point(0, 0)),
            tuple(
                Pad(layer, "REGULAR", "CIRCLE", D("1.2"), D("1.2"), point(0, 0))
                for layer in ("TOP", "BOTTOM")
            ),
        )
        vias = (m.Via("A", point(0, ".5"), "VIA", "TOP", "BOTTOM"),)
        routes = authored.routing.routes
        if bridge == "bottom-vias":
            vias = tuple(replace(vias[0], at=point(0, y)) for y in ("-.5", "1.6"))
            routes += (
                m.Route(
                    "A",
                    "BOTTOM",
                    D(".2"),
                    (m.RouteSegment(Line(point(0, "-.5"), point(0, "1.6"))),),
                ),
            )
        authored = replace(authored, padstacks=(recipe,), routing=m.BoardRouting(routes, vias))
    converted = convert_board_units(accepted(authored), Units("mm", 1)).board
    assert converted.units == Units("mm", 1)


def test_disconnected_same_net_islands_and_existing_short_are_allowed() -> None:
    authored = accepted(board(track(".04"), track("20.04"), track(".04", net="B")))
    convert_board_units(authored, Units("mm", 1))


def test_new_cross_net_short_keeps_existing_diagnostic() -> None:
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(
            accepted(board(track("0", width="1"), track("1.04", width="1", net="B"))),
            Units("mm", 1),
        )
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"


@pytest.mark.parametrize("nested", ["module", "via-structure"])
def test_nested_public_conversion_refuses_open(nested: str) -> None:
    payload = board(track(".04"), track("1.08"))
    if nested == "module":
        authored = replace(
            board(),
            module_definitions=(
                m.ModuleDefinition(
                    EntityId("module:branch"), logical=payload.logical, routing=payload.routing
                ),
            ),
        )
    else:
        authored = replace(
            board(),
            via_structure_definitions=(
                m.ViaStructureDefinition(
                    EntityId("via-structure:branch"),
                    logical=payload.logical,
                    routing=payload.routing,
                ),
            ),
        )
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(accepted(authored), Units("mm", 1), source_only=True)


@pytest.mark.parametrize("kind", ["arc", "copper", "via"])
def test_non_line_public_contacts_fail_closed_when_opened(kind: str) -> None:
    authored = board(track(".04"))
    if kind == "arc":
        arc = m.Route(
            "A",
            "TOP",
            D("1.04"),
            (m.RouteSegment(Arc(point(-1, "2.08"), point(1, "2.08"), point(0, "2.08"), False)),),
        )
        authored = replace(authored, routing=m.BoardRouting(routes=(*authored.routing.routes, arc)))
    elif kind == "copper":
        authored = replace(
            authored,
            copper=m.BoardCopper((m.CopperShape("A", "TOP", Circle(point(0, "1.08"), D(".52"))),)),
        )
    else:
        recipe = Padstack(
            EntityId("padstack:via"),
            "VIA",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D(".2"), D(".2"), "PLATED", point(0, 0)),
            (Pad("TOP", "REGULAR", "CIRCLE", D("1.04"), D("1.04"), point(0, 0)),),
        )
        authored = replace(
            authored,
            padstacks=(recipe,),
            routing=replace(
                authored.routing, vias=(m.Via("A", point(0, "1.08"), "VIA", "TOP", "TOP"),)
            ),
        )
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(accepted(authored), Units("mm", 1))


def test_void_retains_disconnected_island() -> None:
    authored = board(
        m.Route("A", "TOP", D(".2"), (m.RouteSegment(Line(point(-1, ".04"), point(1, ".04"))),))
    )
    authored = replace(
        authored,
        copper=m.BoardCopper(
            (
                m.CopperShape(
                    "A", "TOP", Circle(point(0, 0), D(10)), voids=(Circle(point(0, 0), D(5)),)
                ),
            )
        ),
    )
    convert_board_units(accepted(authored), Units("mm", 1))


def test_public_cross_unit_open_with_segment_widths_is_refused() -> None:
    routes = tuple(
        replace(
            track(y),
            width=D(".1"),
            fixed=True,
            segments=tuple(replace(segment, width=D(".0264")) for segment in track(y).segments),
        )
        for y in (".0010", ".0274")
    )
    authored = accepted(board(*routes))
    assert len(authored.routing.routes) == 2
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(authored, Units("mil", 1))
    exact = convert_board_units(authored, Units("um", 2)).board
    assert len(exact.routing.routes) == 2
    assert all(route.fixed for route in exact.routing.routes)


def test_sparse_partition_discovery_does_not_compare_every_pair() -> None:
    authored = accepted(
        board(
            *(
                replace(
                    track(str(i * 100)),
                    segments=(
                        m.RouteSegment(Line(point(i * 100, i * 100), point(i * 100 + 10, i * 100))),
                    ),
                )
                for i in range(300)
            )
        )
    )
    with patch.object(
        contacts, "exact_track_contact", wraps=contacts.exact_track_contact
    ) as contact:
        convert_board_units(authored, Units("mil", 1))
    assert contact.call_count == 0


@pytest.mark.parametrize("exponent", [60, 100])
@pytest.mark.parametrize("axis", ["x", "y"])
def test_large_via_offset_cannot_hide_public_partition_open(exponent: int, axis: str) -> None:
    base = "1" + "0" * exponent
    shifted = "1" + "0" * (exponent - 1) + "1.08"
    at = point(base, 0) if axis == "x" else point(0, base)
    offset = point(".04", 0) if axis == "x" else point(0, ".04")
    line = (
        Line(point(shifted, -10), point(shifted, 10))
        if axis == "x"
        else Line(point(-10, shifted), point(10, shifted))
    )
    recipe = Padstack(
        EntityId("padstack:via"),
        "VIA",
        "THROUGH_VIA",
        Drill("CIRCLE_DRILL", D(".2"), D(".2"), "PLATED", point(0, 0)),
        (Pad("TOP", "REGULAR", "CIRCLE", D("1.04"), D("1.04"), offset),),
    )
    authored = accepted(
        replace(
            board(m.Route("A", "TOP", D("1.04"), (m.RouteSegment(line),))),
            padstacks=(recipe,),
            routing=m.BoardRouting(
                (m.Route("A", "TOP", D("1.04"), (m.RouteSegment(line),)),),
                (m.Via("A", at, "VIA", "TOP", "TOP"),),
            ),
        )
    )
    assert Fraction(shifted) - Fraction(base) - Fraction(".04") == Fraction("1.04")
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(authored, Units("mm", 1))


def test_cubic_copper_bounds_cannot_hide_public_partition_open() -> None:
    boundary = Path(
        (
            Cubic(point(-1, 0), point(-1, "4.08"), point(1, "4.08"), point(1, 0)),
            Line(point(1, 0), point(-1, 0)),
        ),
        closed=True,
    )
    authored = accepted(
        replace(
            board(track("3.58")),
            copper=m.BoardCopper((m.CopperShape("A", "TOP", boundary),)),
        )
    )
    assert Fraction("3.58") - Fraction("1.04") / 2 == Fraction("4.08") * 3 / 4
    assert Fraction("3.6") - Fraction(1) / 2 > Fraction("4.1") * 3 / 4
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(authored, Units("mm", 1))
