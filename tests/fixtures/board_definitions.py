"""Two distinct embedded packages, shared pad recipe and cross-package routing."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.geometry import Line, Path, Point
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import PadstackRef
from tests.fixtures.board_component import component_sources


def package_sources(name="R0402", *, text_height=D(".5"), shared_pad=True):
    base = component_sources()
    recipe = replace(base.padstacks[0], name="SMD_SHARED" if shared_pad else name + "_PAD")
    positions = (("-.5", ".2"), (".7", "-.1")) if name == "R0402" else (("-1", ".3"), ("1", "-.3"))
    pins = tuple(
        replace(pin, position=Point(D(x), D(y)), padstack=PadstackRef(recipe.name))
        for pin, (x, y) in zip(base.pins, positions, strict=True)
    )
    outline = base.artworks[0].entities[0]
    if name != "R0402":
        points = tuple(
            Point(D(x), D(y))
            for x, y in (("-1.4", "-.6"), ("1.4", "-.6"), ("1.4", ".6"), ("-1.4", ".6"))
        )
        outline = replace(
            outline,
            geometry=Path(
                tuple(Line(a, b) for a, b in zip(points, (*points[1:], points[0]), strict=True)),
                True,
            ),
        )
    block = replace(base.text_blocks[0], id=EntityId("textblock:" + name), height=text_height)
    return replace(
        base,
        id=EntityId(name),
        name=name,
        padstacks=(recipe,),
        pins=pins,
        artworks=(
            replace(
                base.artworks[0],
                id=name + "_PLACE",
                entities=(replace(outline, id=EntityId("outline:" + name)),),
            ),
        ),
        text_blocks=(block,),
        texts=(replace(base.texts[0], block=block.id),),
    )


def definition_board(root):
    definitions = tuple(
        m.FootprintDefinition(
            source.id, source.write(root / "definitions" / source.name, root / "definition-state")
        )
        for source in (package_sources(), package_sources("C0402"))
    )
    return replace(
        from_data(blank("Multiple embedded packages", "multiple-packages")),
        footprints=definitions,
        placement=m.BoardPlacement(
            (
                m.Component("R1", "R0402", Point(D(20), D(20)), D(90)),
                m.Component("R2", "R0402", Point(D(20), D(30)), D(270), m.Side.BOTTOM),
                m.Component("C1", "C0402", Point(D("40.8"), D("19.2"))),
                m.Component("C2", "C0402", Point(D(40), D(30)), D(180), m.Side.BOTTOM),
            )
        ),
        logical=m.BoardLogical(
            (m.Net("NET_A", ("R1.1", "C1.1")), m.Net("NET_B", ("R2.2", "C2.2")))
        ),
        routing=m.BoardRouting(
            (
                m.Route(
                    "NET_A",
                    "TOP",
                    D(".2"),
                    (
                        m.RouteSegment(
                            Line(Point(D("19.8"), D("19.5")), Point(D("39.8"), D("19.5")))
                        ),
                    ),
                ),
            )
        ),
    )
