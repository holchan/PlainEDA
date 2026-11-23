"""Authoring equivalence: library and render-view order do not change a Symbol."""

from decimal import Decimal

from plaineda.core.document import Table, Value, canonical_json, sequence, table
from plaineda.symbol.model import Symbol, data


def normalize_graphic_rows(rows: tuple[Value, ...]) -> tuple[Table, ...]:
    """Canonicalize circular geometry so Circle and circular Ellipse compare equal."""
    normalized: list[Table] = []
    for raw in rows:
        graphic = table(raw)
        geom = table(graphic.require("geometry"))
        geom_type = geom.get("type")
        if geom_type == "circle":
            radius = geom.require("radius")
            geom = Table(
                (
                    ("center", geom.require("center")),
                    ("radius_x", radius),
                    ("radius_y", radius),
                    ("rotation", Decimal(0)),
                    ("type", "ellipse"),
                )
            )
            graphic = graphic.with_field("geometry", geom)
        elif geom_type == "ellipse":
            center = geom.require("center")
            rx = Decimal(str(geom.require("radius_x")))
            ry = Decimal(str(geom.require("radius_y")))
            rot = Decimal(str(geom.get("rotation", 0))) % Decimal(180)
            if rot < 0:
                rot += Decimal(180)
            if rx == ry:
                rot = Decimal(0)
            elif rx < ry:
                rx, ry = ry, rx
                rot = (rot + Decimal(90)) % Decimal(180)
            geom = Table(
                (
                    ("center", center),
                    ("radius_x", rx),
                    ("radius_y", ry),
                    ("rotation", rot),
                    ("type", "ellipse"),
                )
            )
            graphic = graphic.with_field("geometry", geom)
        normalized.append(graphic)
    return tuple(sorted(normalized, key=canonical_json))


def state(value: Symbol) -> Table:
    document = data(value)
    units: list[Table] = []
    for raw in sequence(document.require("units")):
        unit = table(raw)
        views: list[Table] = []
        for selected in sequence(unit.require("views")):
            view = table(selected)
            if view.get("graphics") is not None:
                view = view.with_field(
                    "graphics", normalize_graphic_rows(sequence(view.get("graphics")))
                )
            for field in ("pins", "labels", "images", "groups", "displays"):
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
