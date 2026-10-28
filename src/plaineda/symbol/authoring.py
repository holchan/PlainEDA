"""Small deterministic sources shared by creation and the blank reference."""

from plaineda.core.document import Table
from plaineda.symbol.model import Symbol, Unit
from plaineda.symbol.source import source_data, unit_source_data


def blank_unit(identity: str = "main") -> Table:
    return unit_source_data(Unit(identity))


def blank(identity: str = "symbol", name: str = "Symbol") -> Table:
    return source_data(Symbol(identity, name))
