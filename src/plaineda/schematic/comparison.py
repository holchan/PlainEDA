"""Authoring equivalence treats junctions as Page locations and normalizes keyed records."""

from plaineda.core.document import Table, canonical_json, sequence, table
from plaineda.schematic.model import Schematic, data
from plaineda.symbol.comparison import normalize_graphic_rows
from plaineda.symbol.comparison import state as symbol_state


def state(value: Schematic) -> Table:
    document = data(value)
    pages: list[Table] = []
    for raw, model_page in zip(sequence(document.require("pages")), value.pages, strict=True):
        page = table(raw)
        wires = tuple(table(item) for item in sequence(page.require("wires")))
        junctions = {
            (wire.require("bus"), point)
            for wire in wires
            for point in sequence(wire.require("junctions"))
        }
        page = page.with_field(
            "wires",
            tuple(wire.with_field("junctions", ()) for wire in wires),
        ).with_field("wire_junctions", tuple(sorted(junctions, key=canonical_json)))
        for field in (
            "instances",
            "wires",
            "connections",
            "labels",
            "bus_entries",
            "images",
        ):
            page = page.with_field(
                field, tuple(sorted(sequence(page.require(field)), key=canonical_json))
            )
        page = page.with_field(
            "graphics", normalize_graphic_rows(sequence(page.require("graphics")))
        )
        page = page.with_field(
            "symbols",
            tuple(
                sorted((symbol_state(symbol) for symbol in model_page.symbols), key=canonical_json)
            ),
        )
        pages.append(page)
    return (
        document.with_field("pages", tuple(pages))
        .with_field(
            "symbols",
            tuple(sorted((symbol_state(symbol) for symbol in value.symbols), key=canonical_json)),
        )
        .with_field(
            "occurrence_overrides",
            tuple(sorted(sequence(document.require("occurrence_overrides")), key=canonical_json)),
        )
        .with_field(
            "scenes",
            tuple(
                sorted(
                    sequence(document.require("scenes")),
                    key=lambda row: str(table(row).require("name")),
                )
            ),
        )
    )
