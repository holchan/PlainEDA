"""Small authored SHAPE/FLASH sources with off-center registration and a void."""

from decimal import Decimal as D

from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.contacts import Drill, NamedFigure, Pad, Padstack
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.package import blank
from plaineda.footprint.parameters import Settings
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import Technology

DEFAULT_UNITS = Units("mm", 4)


def sources(units: Units = DEFAULT_UNITS) -> Sources:
    # Practical millimeter dimensions expressed exactly in the selected unit.
    factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[units.name]
    center = Point(D("1.25") * factor, D("-0.75") * factor)
    outer = Entity(
        EntityId("entity:shape"), Kind.SHAPE, "ETCH/TOP", Circle(center, D(2) * factor), filled=True
    )
    flash_outer = Entity(
        EntityId("entity:flash"), Kind.SHAPE, "ETCH/TOP", Circle(center, D(3) * factor), filled=True
    )
    hole = Entity(
        EntityId("entity:void"),
        Kind.VOID,
        "ETCH/TOP",
        Circle(center, factor),
        parent=flash_outer.id.value,
    )
    shape = PadMaster("PDM_SHAPE", "SHAPE", Artwork("master:shape", units, (outer,)))
    flash = PadMaster("PDM_FLASH", "FLASH", Artwork("master:flash", units, (flash_outer, hole)))
    zero = Point(D(0), D(0))
    offset = Point(D("0.25") * factor, D("-0.5") * factor)
    recipe = Padstack(
        EntityId("padstack:master"),
        "PDM_PAD",
        "SMD",
        Drill("NONE", D(0), D(0), "", zero),
        (
            Pad("TOP", "REGULAR", "SHAPE", D(0), D(0), offset, NamedFigure(shape.name)),
            Pad(
                "FILMMASKBOTTOM",
                "MASK",
                "FLASH",
                6 * factor,
                6 * factor,
                offset,
                NamedFigure(flash.name),
            ),
        ),
    )
    design = (
        blank("design")
        .without("source")
        .with_field("units", units.name)
        .with_field(
            "accuracy",
            units.accuracy,
        )
        .with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": -10 * factor,
                        "min_y": -10 * factor,
                        "max_x": 10 * factor,
                        "max_y": 10 * factor,
                    }
                )
            ),
        )
    )
    return Sources(
        EntityId("footprint:pad-masters"),
        "Pad masters",
        design,
        Technology.read(blank("technology")),
        (recipe,),
        (),
        (),
        (),
        Settings(),
        (),
        (),
        (),
        (shape, flash),
    )
