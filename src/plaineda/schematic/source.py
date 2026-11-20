"""Write sparse authored scenes while retaining explicit instance and occurrence overrides."""

from pathlib import Path

from plaineda.core.document import Table, sequence, table
from plaineda.core.package_layout import PackageLayout
from plaineda.core.source_encoding import omit
from plaineda.schematic.model import Page, Schematic, data, page_data
from plaineda.symbol.model import data as symbol_data
from plaineda.symbol.source import document as symbol_document
from plaineda.symbol.source import presentation, unit_document


def layout(path: Path) -> PackageLayout:
    return PackageLayout.source(path)


def page_document(value: Table) -> Table:
    instances: list[Table] = []
    for raw in sequence(value.get("instances", ())):
        row = presentation(table(raw))
        definition = row.require("definition")
        if isinstance(definition, Table) and definition.get("views") is not None:
            row = row.with_field("definition", unit_document(definition))
        # Do not prune explicit false/empty pin overrides: absence means inheritance.
        row = omit(
            row,
            view="normal",
            mirror=False,
            primitive=True,
            contents="",
            device="",
            pins=(),
            power_pins_visible=False,
            name="",
            reference_fixed=False,
        )
        instances.append(row)
    value = value.with_field("instances", tuple(instances))
    wires: list[Table] = []
    for raw in sequence(value.get("wires", ())):
        row = presentation(table(raw))
        row = omit(row, bus=False, name="", aliases=(), junctions=(), style="default", width=3)
        wires.append(row)
    value = value.with_field("wires", tuple(wires))
    for collection in ("graphics", "labels", "bus_entries", "connections"):
        rows = tuple(presentation(table(row)) for row in sequence(value.get(collection, ())))
        if collection == "connections":
            rows = tuple(
                omit(
                    row,
                    mirror=False,
                    electrical="passive",
                    keep_lower_right=False,
                    page_count=0,
                    page_number=0,
                    detail="",
                    error="",
                    strlocation="",
                )
                for row in rows
            )
        value = value.with_field(collection, rows)
    if value.get("symbols"):
        value = value.with_field(
            "symbols", tuple(symbol_document(table(row)) for row in sequence(value.get("symbols")))
        )
    return omit(
        value,
        instances=(),
        wires=(),
        connections=(),
        graphics=(),
        labels=(),
        bus_entries=(),
        settings=Table(),
        properties=Table(),
        symbols=(),
        images=(),
    )


def document(value: Table) -> Table:
    value = value.with_field(
        "pages", tuple(page_document(table(row)) for row in sequence(value.require("pages")))
    )
    if value.get("symbols"):
        value = value.with_field(
            "symbols", tuple(symbol_document(table(row)) for row in sequence(value.get("symbols")))
        )
    if value.get("occurrence_overrides"):
        overrides = tuple(
            omit(table(row), titleblocks=())
            for row in sequence(value.get("occurrence_overrides"))
        )
        value = value.with_field("occurrence_overrides", overrides)
    # Explicit occurrence values and selectors are kept, including false, zero and empty strings.
    return omit(
        value,
        root="main",
        defaults=Table(),
        properties=Table(),
        symbols=(),
        occurrence_overrides=(),
    )


def source_data(value: Schematic) -> Table:
    result = document(data(value))
    result = result.with_field(
        "pages", tuple(table(row).without("symbols") for row in sequence(result.require("pages")))
    )
    definitions = tuple(symbol_document(symbol_data(symbol)) for symbol in value.definitions)
    result = result.with_field("symbols", definitions if definitions else None)
    if not value.scenes:
        result = result.without("scenes")
    return result


def page_source_data(value: Page) -> Table:
    return page_document(page_data(value))
