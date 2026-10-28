"""Four semantic package definitions, twelve occurrences and shared native recipes."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import PadstackRef
from plaineda.footprint.sources import Sources
from tests.fixtures.board_definitions import package_sources
from tests.fixtures.board_vias import via_board


def scale_board(root):
    definitions, components = [], []
    for index, prefix in enumerate(("R", "C", "U", "J")):
        name = prefix + "0402"
        sources = package_sources(name)
        recipe = replace(
            sources.padstacks[0],
            name="SMD_SHARED" if index < 2 else "SMD_SECOND",
            pads=tuple(
                replace(pad, width=D(".5") if index < 2 else D(".7"))
                for pad in sources.padstacks[0].pads
            ),
        )
        pins = tuple(replace(pin, padstack=PadstackRef(recipe.name)) for pin in sources.pins)
        recipes = (recipe,)
        if prefix == "J":
            distinct = replace(
                recipe,
                id=EntityId("legacy-local-single"),
                name="SMD_SINGLE",
                pads=tuple(replace(pad, width=D(".9")) for pad in recipe.pads),
            )
            recipes = (*recipes, distinct)
            pins = (pins[0], replace(pins[1], padstack=PadstackRef(distinct.name)))
        sources = replace(sources, padstacks=recipes, pins=pins)
        footprint = sources.write(root / "definitions" / name, root / "definition-state")
        definitions.append(m.FootprintDefinition(footprint.id, footprint))
        for occurrence in range(3):
            components.append(
                m.Component(
                    prefix + str(occurrence + 1),
                    name,
                    Point(D(20 + index * 15), D(20 + occurrence * 12)),
                    D((index + occurrence) % 4 * 90),
                    m.Side.BOTTOM if (index + occurrence) % 2 else m.Side.TOP,
                    fixed=prefix == "J" and occurrence == 2,
                )
            )
    return replace(
        from_data(blank("Repeated packages", "repeated-packages")),
        footprints=tuple(definitions),
        placement=m.BoardPlacement(tuple(components)),
        logical=m.BoardLogical(
            (
                m.Net("NET_A", ("R1.1", "C1.1")),
                m.Net("NET_B", ("U1.2", "J1.2")),
                m.Net("NET_C", ("R2.2", "U2.1")),
            )
        ),
    )


def occurrence_closure_board(root):
    """Combine independently supported occurrence owners on the 4/12 package fixture."""
    board = scale_board(root)
    local_source = Sources.resolved(board.footprints[0].footprint).padstacks[0]
    local_recipe = replace(
        local_source,
        id=EntityId("board-local:R1-pad"),
        name="LOCAL_R1_PAD",
        pads=tuple(
            replace(pad, width=D(".9"), height=D(".8")) for pad in local_source.pads
        ),
    )
    via_fixture = via_board()
    via_recipe = via_fixture.padstacks[0]
    via_at = Point(D(15), D("20.2"))
    definitions = (
        m.PropertyDefinition("BOARD_OCC_NOTE", "STRING", ("symbols",)),
        m.PropertyDefinition("BOARD_OCC_COUNT", "INTEGER", ("symbols",)),
        m.PropertyDefinition("BOARD_OCC_UNUSED", "STRING", ("symbols",)),
        m.PropertyDefinition("BOARD_PIN_NOTE", "STRING", ("pins",)),
        m.PropertyDefinition("BOARD_PIN_UNUSED", "STRING", ("pins",)),
    )
    components = list(board.placement.components)
    first = components[0]
    components[0] = replace(
        first,
        fixed=True,
        properties=(
            m.Property("BOARD_OCC_NOTE", "source-value"),
            m.Property("BOARD_OCC_COUNT", 7),
        ),
        pin_overrides=(
            m.PinOverride(
                "2",
                properties=(m.Property("BOARD_PIN_NOTE", "source-pin"),),
                padstack=local_recipe.name,
            ),
        ),
    )
    net_a_route = m.Route(
        "NET_A",
        "TOP",
        D(".2"),
        (m.RouteSegment(Line(Point(D("19.5"), D("20.2")), via_at)),),
    )
    return replace(
        board,
        properties=m.BoardProperties(definitions=definitions),
        placement=m.BoardPlacement(tuple(components)),
        padstacks=(via_recipe, local_recipe),
        routing=m.BoardRouting(
            routes=(net_a_route,),
            vias=(m.Via("NET_A", via_at, via_recipe.name, "TOP", "BOTTOM"),),
        ),
        copper=m.BoardCopper((m.CopperShape("NET_A", "TOP", Circle(via_at, D(1))),)),
    )
