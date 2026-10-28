"""Authoring equivalence: library and render-view order do not change a Symbol."""

from plaineda.core.document import Table, canonical_json, sequence, table
from plaineda.symbol.model import Symbol, data


def state(value: Symbol) -> Table:
    document = data(value)
    units: list[Table] = []
    for raw in sequence(document.require("units")):
        unit = table(raw)
        views: list[Table] = []
        for selected in sequence(unit.require("views")):
            view = table(selected)
            for field in ("pins", "graphics", "labels", "images", "groups", "displays"):
                if view.get(field) is not None:
                    view = view.with_field(
                        field, tuple(sorted(sequence(view.get(field)), key=canonical_json))
                    )
            views.append(view)
        units.append(
            unit.with_field(
                "views", tuple(sorted(views, key=lambda row: str(table(row).require("name"))))
            )
        )
    return document.with_field("units", tuple(units))


def collection(symbols: tuple[Symbol, ...], defaults: Table) -> Table:
    return Table(
        (
            ("defaults", defaults),
            (
                "symbols",
                tuple(
                    state(symbol)
                    for symbol in sorted(symbols, key=lambda item: (str(item.role), item.name))
                ),
            ),
        )
    )
