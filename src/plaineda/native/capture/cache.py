"""Transient native cache locators select owned Symbol snapshots, never dependencies."""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.native.capture.xml import require_definition
from plaineda.symbol.model import Symbol


def source(symbol: Symbol) -> str:
    """Construct a private cache namespace from the resolved source identity."""
    return "PLAINEDA_" + hashlib.sha256(symbol.id.encode("utf-8")).hexdigest() + ".OLB"


def locator(value: str) -> str:
    return value.replace("/", "\\").upper()


def signature(symbol: Symbol) -> str:
    from plaineda.native.capture.semantics import symbol_state

    return canonical_json(symbol_state(symbol))


@dataclass(frozen=True)
class Entry:
    source: str
    symbol: Symbol


@dataclass(frozen=True)
class Cache:
    entries: tuple[Entry, ...]

    @property
    def symbols(self) -> tuple[Symbol, ...]:
        return tuple({entry.symbol.id: entry.symbol for entry in self.entries}.values())

    def select(self, name: str, role: str, library: str) -> Symbol:
        candidates = tuple(
            entry
            for entry in self.entries
            if entry.symbol.name == name and str(entry.symbol.role) == role
        )
        selected = {
            entry.symbol.id: entry.symbol
            for entry in candidates
            if locator(entry.source) == locator(library)
        }
        if not selected:
            selected = {entry.symbol.id: entry.symbol for entry in candidates}
        if len(selected) != 1:
            raise PlainEDAError(
                "REFERENCE_AMBIGUOUS" if selected else "REFERENCE_NOT_FOUND",
                "Native cache selection does not identify one owned Symbol snapshot.",
                name,
            )
        return next(iter(selected.values()))


def read(nodes: tuple[ET.Element, ...]) -> Cache:
    from plaineda.native.capture.symbols import read_symbol

    rows: list[tuple[str, Symbol, str]] = []
    groups: dict[tuple[str, str], set[str]] = {}
    locators: dict[tuple[str, str, str], str] = {}
    for node in nodes:
        definition = require_definition(node)
        library = definition.get("sourceLibName", "")
        symbol = read_symbol(node)
        state = signature(symbol)
        key = str(symbol.role), symbol.name
        native = *key, locator(library)
        previous = locators.get(native)
        if previous is not None and previous != state:
            raise PlainEDAError(
                "REFERENCE_AMBIGUOUS",
                "One native cache locator has conflicting definitions.",
                symbol.name,
            )
        locators[native] = state
        groups.setdefault(key, set()).add(state)
        rows.append((library, symbol, state))
    entries: list[Entry] = []
    for library, symbol, state in rows:
        prefix = symbol.name if str(symbol.role) == "normal" else f"{symbol.role}/{symbol.name}"
        identity = prefix
        if len(groups[str(symbol.role), symbol.name]) > 1:
            identity += "/" + hashlib.sha256(state.encode("utf-8")).hexdigest()[:16]
        entries.append(Entry(library, replace(symbol, id=identity)))
    return Cache(tuple(entries))
