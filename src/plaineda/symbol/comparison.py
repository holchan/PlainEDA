"""Authoring equivalence: library and render-view order do not change a Symbol."""

from decimal import Context, Decimal, localcontext

from plaineda.core.document import Table, Value, canonical_json, sequence, table
from plaineda.symbol.images import state as image_state
from plaineda.symbol.model import Symbol, data, unit_data, view_data


def normalize_graphic_rows(rows: tuple[Value, ...]) -> tuple[Table, ...]:
    """Canonicalize ellipses with exact comparison-only text for derived angles."""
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
                    ("rotation", "0"),
                    ("type", "ellipse"),
                )
            )
            graphic = graphic.with_field("geometry", geom)
        elif geom_type == "ellipse":
            center = geom.require("center")
            rx = Decimal(str(geom.require("radius_x")))
            ry = Decimal(str(geom.require("radius_y")))
            rot = Decimal(str(geom.get("rotation", 0)))
            # Retain every fractional digit and enough integer places for a half turn.
            precision = max(3, rot.adjusted() + 1) + max(
                0, len(rot.as_tuple().digits) - rot.adjusted() - 1
            )
            with localcontext(Context(prec=precision + 1)):
                rot %= Decimal(180)
                if rot < 0:
                    rot += Decimal(180)
                if rx == ry:
                    rot = Decimal(0)
                elif rx < ry:
                    rx, ry = ry, rx
                    rot = (rot + Decimal(90)) % Decimal(180)
            # Derived coefficients can exceed authored bounds; never revalidate or round them.
            rotation = format(rot, "f")
            if "." in rotation:
                rotation = rotation.rstrip("0").rstrip(".")
            geom = Table(
                (
                    ("center", center),
                    ("radius_x", rx),
                    ("radius_y", ry),
                    ("rotation", "0" if rot.is_zero() else rotation),
                    ("type", "ellipse"),
                )
            )
            graphic = graphic.with_field("geometry", geom)
        normalized.append(graphic)
    return tuple(sorted(normalized, key=canonical_json))


def unit_state(document: Table) -> Table:
    """Compare each authored scene with the same rules inside and outside groups."""
    views: list[Table] = []
    for selected in sequence(document.require("views")):
        view = table(selected)
        if view.get("graphics") is not None:
            view = view.with_field(
                "graphics", normalize_graphic_rows(sequence(view.get("graphics")))
            )
        if view.get("groups") is not None:
            groups: list[Table] = []
            for raw in sequence(view.get("groups")):
                group = table(raw)
                group = group.with_field(
                    "graphics", normalize_graphic_rows(sequence(group.require("graphics")))
                )
                if group.get("labels") is not None:
                    group = group.with_field(
                        "labels", tuple(sorted(sequence(group.get("labels")), key=canonical_json))
                    )
                groups.append(group)
            view = view.with_field("groups", tuple(groups))
        for field in ("pins", "labels", "images", "groups", "displays"):
            if view.get(field) is not None:
                view = view.with_field(
                    field, tuple(sorted(sequence(view.get(field)), key=canonical_json))
                )
        views.append(view)
    return document.with_field(
        "views", tuple(sorted(views, key=lambda row: str(table(row).require("name"))))
    )


def state(value: Symbol, *, published: bool = False) -> Table:
    document = data(value)
    # Omitted device designators can acquire meaning from declaration order.
    if all(mapping.designator for mapping in value.mappings):
        document = document.with_field(
            "mappings", tuple(sorted(sequence(document.require("mappings")), key=canonical_json))
        )
    return document.with_field(
        "units",
        tuple(
            unit_state(
                unit_data(unit).with_field(
                    "views",
                    tuple(
                        view_data(view).with_field(
                            "images",
                            tuple(image_state(image, published=published) for image in view.images),
                        )
                        for view in unit.views
                    ),
                )
            )
            for unit in value.units
        ),
    )


def collection(symbols: tuple[Symbol, ...], defaults: Table, *, published: bool = False) -> Table:
    return Table(
        (
            ("defaults", defaults),
            (
                "symbols",
                tuple(
                    state(symbol, published=published)
                    for symbol in sorted(symbols, key=lambda item: (str(item.role), item.name))
                ),
            ),
        )
    )
