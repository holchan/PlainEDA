"""Unequal slots and an explicit backdrill independent of global seed defaults."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.drilling import Backdrill, DrillSymbol, Manufacturing
from plaineda.footprint.sources import Sources
from tests.fixtures.pad_masters import sources as base_sources


def sources() -> Sources:
    zero = Point(D(0), D(0))
    recipes: list[Padstack] = []
    pins: list[Pin] = []
    for index, (name, kind, width, height, manufacturing) in enumerate(
        (
            ("HDI_OVAL", "OVAL_SLOT", D(".5"), D("1.4"), Manufacturing()),
            ("HDI_RECT", "RECTANGLE_SLOT", D(".6"), D("1.7"), Manufacturing()),
            (
                "HDI_BACK",
                "CIRCLE_DRILL",
                D(".5"),
                D(".5"),
                Manufacturing(
                    backdrill=Backdrill(D(".8"), DrillSymbol("CIRCLE", D(".9"), D(".9"), "BD"))
                ),
            ),
        )
    ):
        recipes.append(
            Padstack(
                EntityId("padstack:" + name),
                name,
                "THROUGH",
                Drill(kind, width, height, "PLATED", zero, manufacturing),
                tuple(
                    Pad(layer, "REGULAR", "CIRCLE", D(3), D(3), zero) for layer in ("BOTTOM", "TOP")
                ),
            )
        )
        pins.append(
            Pin(
                EntityId("pin:" + name),
                index,
                "NUMBERED",
                str(index + 1),
                "",
                PadstackRef(name),
                Point(D(index * 4), D(0)),
                D(0),
                False,
                PinText(1, zero, D(0), False, "CENTER"),
            )
        )
    return replace(
        base_sources(Units("mm", 4)), masters=(), padstacks=tuple(recipes), pins=tuple(pins)
    )
