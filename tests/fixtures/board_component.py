"""A minimal local two-pin SMD package, without source-history dependencies."""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath

from plaineda.core.geometry import Line, Path, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Entity, Kind
from plaineda.footprint.contacts import Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.package import read
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text

ROOT = FilePath(__file__).resolve().parents[2]


def component_sources():
    base = Sources.empty(EntityId("R0402"), "R0402", Units("mm", 4))
    recipe = Padstack.read(read(ROOT / "docs/examples/footprint/smd-pair").padstacks[0].document)
    recipe = replace(
        recipe,
        name="R0402_PAD",
        pads=tuple(replace(pad, width=D(".5"), height=D(".6")) for pad in recipe.pads),
    )
    pins = tuple(
        Pin(
            EntityId("pin:" + str(index + 1)),
            index,
            "NUMBERED",
            str(index + 1),
            "",
            PadstackRef(recipe.name),
            Point(x, D(0)),
            D(0),
            False,
            PinText(1, Point(D(0), D(0)), D(0), False, "LEFT"),
        )
        for index, x in enumerate((D("-.5"), D(".5")))
    )
    points = tuple(
        Point(D(x), D(y)) for x, y in (("-.8", "-.4"), (".8", "-.4"), (".8", ".4"), ("-.8", ".4"))
    )
    bound = Path(
        tuple(Line(a, b) for a, b in zip(points, (*points[1:], points[0]), strict=True)), True
    )
    art = Artwork(
        "R0402_PLACE",
        base.units,
        (
            Entity(
                EntityId("outline:R0402"),
                Kind.SHAPE,
                "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
                bound,
                filled=True,
            ),
        ),
        "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
    )
    block = TextBlock(EntityId("textblock:reference"), 16, D(".5"), D(".5"), D(".1"), D(".1"), D(1))
    reference = Text(
        EntityId("text:reference"),
        0,
        "REF*",
        Point(D(0), D(-1)),
        D(0),
        False,
        "REF DES/ASSEMBLY_TOP",
        block.id,
    )
    return replace(
        base,
        padstacks=(recipe,),
        pins=pins,
        artworks=(art,),
        text_blocks=(block,),
        texts=(reference,),
    )


def component_board(root, count=1):
    from plaineda.board import model as m
    from plaineda.board.source import blank, from_data

    footprint = component_sources().write(root / "definition-source", root / "source-state")
    return replace(
        from_data(blank("Local SMD components", "local-components")),
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement(
            components=tuple(
                m.Component(
                    "R" + str(index + 1),
                    footprint.id.value,
                    Point(D(20 + index * 10), D(20 + index * 5)),
                )
                for index in range(count)
            )
        ),
    )
