"""Off-axis contacts distinguish mirror/rotation order without computed expectations."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.core.geometry import Circle, Line, Point
from plaineda.footprint.sources import Sources
from tests.fixtures.board_component import component_board, component_sources
from tests.fixtures.board_vias import via_board

# Independent hand-calculated offsets for pin 1=(-.5,.2), pin 2=(.7,-.1).
PIN_OFFSETS = {
    (m.Side.TOP, 0): (("-.5", ".2"), (".7", "-.1")),
    (m.Side.TOP, 90): (("-.2", "-.5"), (".1", ".7")),
    (m.Side.TOP, 180): ((".5", "-.2"), ("-.7", ".1")),
    (m.Side.TOP, 270): ((".2", ".5"), ("-.1", "-.7")),
    (m.Side.BOTTOM, 0): ((".5", ".2"), ("-.7", "-.1")),
    (m.Side.BOTTOM, 90): (("-.2", ".5"), (".1", "-.7")),
    (m.Side.BOTTOM, 180): (("-.5", "-.2"), (".7", ".1")),
    (m.Side.BOTTOM, 270): ((".2", "-.5"), ("-.1", ".7")),
}


def transform_board(root, angle=0, side=m.Side.TOP, count=1, routed=False):
    base = component_board(root, count)
    sources = component_sources()
    sources = replace(
        sources,
        pins=tuple(
            replace(pin, position=Point(D(x), D(y)))
            for pin, (x, y) in zip(sources.pins, PIN_OFFSETS[m.Side.TOP, 0], strict=True)
        ),
    )
    footprint = sources.write(root / "asymmetric-definition", root / "asymmetric-state")
    components = tuple(
        replace(component, rotation=D(angle), side=side if index == 0 else m.Side.BOTTOM)
        for index, component in enumerate(base.placement.components)
    )
    board = replace(
        base,
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement(components),
        logical=m.BoardLogical(
            tuple(
                m.Net(net, tuple(component.refdes + "." + number for component in components))
                for net, number in (("NET_A", "1"), ("NET_B", "2"))
            )
        ),
    )
    if not routed:
        return board
    if (side, angle) in PIN_OFFSETS:
        first, second = PIN_OFFSETS[side, angle]
        origin = components[0].at
        terminal = Point(origin.x + D(first[0]), origin.y + D(first[1]))
        via_x = terminal.x + (D(-5) if D(first[0]) < D(second[0]) else D(5))
    else:
        footprint = board.footprints[0].footprint
        pin = Sources.resolved(footprint).pins[0]
        terminal = component_pin_position(board, components[0], footprint, pin)
        if terminal is None:
            raise AssertionError("Fixture angle does not resolve to the characterized native grid.")
        via_x = terminal.x + D(5)
    via = Point(via_x, terminal.y)
    recipe = via_board().padstacks[0]
    return replace(
        board,
        padstacks=(recipe,),
        routing=m.BoardRouting(
            routes=(
                m.Route(
                    "NET_A", side.value.upper(), D(".2"), (m.RouteSegment(Line(terminal, via)),)
                ),
            ),
            vias=(m.Via("NET_A", via, recipe.name, "TOP", "BOTTOM"),),
        ),
        copper=m.BoardCopper((m.CopperShape("NET_A", side.value.upper(), Circle(via, D(1))),)),
    )
