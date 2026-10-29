"""Asymmetric authored via pads make recipe/placement loss observable."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.geometry import Line, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack


def via_board():
    recipe = Padstack(
        EntityId("adapter:recipe"),
        "BOARD_THROUGH",
        "THROUGH_VIA",
        Drill("CIRCLE_DRILL", D(".3"), D(".3"), "PLATED", Point(D(0), D(0))),
        (
            Pad("TOP", "REGULAR", "RECTANGLE", D("1.2"), D(".8"), Point(D(".1"), D(".05"))),
            Pad("BOTTOM", "REGULAR", "RECTANGLE", D("1.6"), D(".6"), Point(D("-.1"), D(".04"))),
        ),
    )
    a, b = Point(D(10), D(10)), Point(D(20), D(10))
    generic = replace(recipe, id=EntityId("adapter:generic"), name="BOARD_GENERIC", usage="THROUGH")
    pin_recipe = replace(recipe, id=EntityId("adapter:pin"), name="BOARD_PIN", usage="THROUGH_PIN")
    return replace(
        from_data(blank("Through-via board", "through-via-board")),
        technology=m.BoardTechnology(layers=(m.Layer("BOTTOM"), m.Layer("TOP"))),
        logical=m.BoardLogical((m.Net("SIG_A"), m.Net("SIG_B"), m.Net("SIG_C"), m.Net("SIG_D"))),
        padstacks=(recipe, generic, pin_recipe),
        routing=m.BoardRouting(
            routes=(m.Route("SIG_A", "TOP", D(".2"), (m.RouteSegment(Line(a, b)),)),),
            vias=(
                m.Via("SIG_A", a, recipe.name, "TOP", "BOTTOM"),
                m.Via("SIG_B", Point(D(30), D(15)), recipe.name, "TOP", "BOTTOM"),
                m.Via("SIG_C", Point(D(40), D(15)), generic.name, "TOP", "BOTTOM"),
                m.Via("SIG_D", Point(D(50), D(15)), pin_recipe.name, "TOP", "BOTTOM"),
            ),
        ),
    )


def unit_conversion_via_board():
    """Board fixture with independent off-grid pad, drill, via and layer owners."""
    board = via_board()
    recipe = board.padstacks[0]
    target = replace(
        recipe,
        drill=replace(recipe.drill, width=D(".205"), height=D(".205")),
        pads=(
            replace(recipe.pads[0], width=D(".205"), height=D(".205")),
            *recipe.pads[1:],
        ),
    )
    vias = list(board.routing.vias)
    vias[1] = replace(vias[1], at=Point(D("30.205"), D("15.125")))
    return replace(
        board,
        units=Units("mil", 3),
        technology=m.BoardTechnology(
            layers=(m.Layer("TOP", thickness=D(".205")), m.Layer("BOTTOM"))
        ),
        padstacks=(target, *board.padstacks[1:]),
        routing=replace(board.routing, vias=tuple(vias)),
    )
