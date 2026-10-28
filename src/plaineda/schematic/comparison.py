"""Authoring equivalence preserves Page/vertex order and normalizes keyed scene records."""

from plaineda.core.document import Table, canonical_json, sequence, table
from plaineda.schematic.model import Schematic, data
from plaineda.symbol.comparison import state as symbol_state


def state(value: Schematic) -> Table:
    document = data(value)
    pages: list[Table] = []
    for raw in sequence(document.require("pages")):
        page = table(raw)
        for field in (
            "instances",
            "wires",
            "connections",
            "graphics",
            "labels",
            "bus_entries",
            "images",
        ):
            page = page.with_field(
                field, tuple(sorted(sequence(page.require(field)), key=canonical_json))
            )
        page = page.without("symbols")
        pages.append(page)
    return (
        document.with_field("pages", tuple(pages))
        .with_field(
            "symbols",
            tuple(
                sorted((symbol_state(symbol) for symbol in value.definitions), key=canonical_json)
            ),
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
