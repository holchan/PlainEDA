"""Bind Symbol semantic keys without confusing pin IDs and native positions."""

from dataclasses import dataclass
from pathlib import Path

from plaineda.core.document import Table, text
from plaineda.core.refactor import Index, rows
from plaineda.core.source_graph import source
from plaineda.symbol.engine import unit_documents
from plaineda.symbol.source import source_views


@dataclass(frozen=True)
class UnitKeys:
    key: int
    pins: dict[str, dict[str, int]]


@dataclass(frozen=True)
class SymbolKeys:
    key: int
    units: dict[str, UnitKeys]


def unit(index: Index, document: Table, scope: str, previous: UnitKeys | None = None) -> UnitKeys:
    identity = text(document.require("id"))
    key = previous.key if previous else index.key(document, "id", "unit", scope)
    if previous:
        index.bind(key, document, "id")
    pins: dict[str, dict[str, int]] = dict(previous.pins) if previous else {}
    for view in source_views(document):
        name = (
            text(view.require("name"))
            if document.get("views") is not None
            else "convert"
            if document.get("convert", False)
            else "normal"
        )
        view_scope = scope + "/" + identity + "/" + name
        view_pins: dict[str, int] = {}
        for pin in rows(view, "pins"):
            pin_id = text(pin.require("id"))
            old_pins = previous.pins.get(name) if previous else None
            pin_key = old_pins[pin_id] if old_pins else index.key(pin, "id", "pin", view_scope)
            if old_pins:
                index.use(pin_key, pin, "id")
            view_pins[pin_id] = pin_key
        pins[name] = view_pins
    return UnitKeys(key, pins)


def symbol(
    index: Index, document: Table, owner: Path, scope: str, previous: SymbolKeys | None = None
) -> SymbolKeys:
    identity = text(document.require("id"))
    key = previous.key if previous else index.key(document, "id", "symbol", scope)
    if previous:
        index.use(key, document, "id")
    units: dict[str, UnitKeys] = {}
    for relationship in rows(document, "units"):
        context = index.graph.owner(relationship, owner)
        documents = unit_documents(relationship, index.graph, context)
        selected = documents[0]
        unit_id = text(selected.require("id"))
        previous_unit = previous.units[unit_id] if previous else None
        if previous_unit is None:
            locations = {index.location(document, "id") for document in documents} - {None}
            previous_unit = next(
                (
                    UnitKeys(token, {})
                    for token, existing in enumerate(index.keys)
                    if existing.kind == "unit" and existing.location in locations
                ),
                None,
            )
        bound = unit(index, selected, scope + "/" + identity, previous_unit)
        index.links(
            bound.key, relationship, context, selected=source(relationship.without("convert_file"))
        )
        for alternate in documents[1:]:
            bound = unit(index, alternate, scope + "/" + identity, bound)
            alternate_path = index.graph.locator(
                text(relationship.require("convert_file")),
                index.graph.field_owner(relationship, "convert_file", context),
            )
            index.links(bound.key, index.graph.document(alternate_path), alternate_path)
        units[unit_id] = bound
    for mapping in rows(document, "mappings"):
        index.use(units[text(mapping.require("unit"))].key, mapping, "unit")
    return SymbolKeys(key, units)


def collect(index: Index, path: Path) -> None:
    document = index.graph.resolve_table(path)
    schema = document.get("schema")
    if schema == "plaineda/symbol-unit/1":
        unit(index, document, "unit")
    elif schema == "plaineda/symbol/1":
        symbol(index, document, path, "symbol")
    else:
        for relationship in rows(document, "symbols"):
            owner = index.graph.owner(relationship, path)
            selected = index.graph.resolve_table(source(relationship), owner=owner)
            bound = symbol(index, selected, owner, "collection")
            index.links(bound.key, relationship, owner)
