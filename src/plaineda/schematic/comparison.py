"""Authoring equivalence treats junctions as Page locations and normalizes keyed records."""

from plaineda.core.document import Table, canonical_json, sequence, table
from plaineda.schematic.model import ConnectionRole, Page, Schematic, data, page_data
from plaineda.symbol.comparison import normalize_graphic_rows
from plaineda.symbol.comparison import state as symbol_state
from plaineda.symbol.model import Symbol


def _members(document: Table, field: str) -> Table:
    return document.with_field(
        field, tuple(sorted(sequence(document.require(field)), key=canonical_json))
    )


def _symbol_state(symbol: Symbol) -> Table:
    # Physical mappings are selected by their Unit/device keys. Keep source order
    # intact while comparing the keyed records independently of row order.
    document = symbol_state(symbol)
    return _members(document, "mappings")


def page_state(value: Page) -> Table:
    page = page_data(value)
    wires = tuple(table(item) for item in sequence(page.require("wires")))
    junctions = {
        (wire.require("bus"), point)
        for wire in wires
        for point in sequence(wire.require("junctions"))
    }
    page = page.with_field(
        "wires", tuple(wire.with_field("junctions", ()) for wire in wires)
    ).with_field("wire_junctions", tuple(sorted(junctions, key=canonical_json)))
    page = page.with_field(
        "instances",
        tuple(
            _members(_members(table(raw), "pins"), "displays")
            for raw in sequence(page.require("instances"))
        ),
    )
    # Occurrence TitleBlock selectors use the ordinal among TitleBlocks, not all connections.
    page = page.with_field(
        "titleblock_order",
        tuple(
            _members(table(raw), "displays")
            for raw in sequence(page.require("connections"))
            if table(raw).require("role") == ConnectionRole.TITLEBLOCK
        ),
    )
    for field in ("wires", "connections", "bus_entries"):
        page = page.with_field(
            field,
            tuple(_members(table(raw), "displays") for raw in sequence(page.require(field))),
        )
    for field in ("instances", "wires", "connections", "labels", "bus_entries", "images"):
        page = _members(page, field)
    return page.with_field(
        "graphics", normalize_graphic_rows(sequence(page.require("graphics")))
    ).with_field(
        "symbols", tuple(sorted((_symbol_state(s) for s in value.symbols), key=canonical_json))
    )


def state(value: Schematic) -> Table:
    document = data(value)
    return (
        document.with_field("pages", tuple(page_state(page) for page in value.pages))
        .with_field(
            "symbols",
            tuple(sorted((_symbol_state(symbol) for symbol in value.symbols), key=canonical_json)),
        )
        .with_field(
            "occurrence_overrides",
            tuple(
                sorted(
                    (
                        _members(_members(table(raw), "pins"), "titleblocks")
                        for raw in sequence(document.require("occurrence_overrides"))
                    ),
                    key=canonical_json,
                )
            ),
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
