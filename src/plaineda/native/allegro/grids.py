"""Public grid setters and independent decoding of spacing patterns and origins."""

from decimal import Decimal, localcontext

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.grids import Grid, Grids, LayerGrid
from plaineda.native.allegro.contacts import coordinate, numeric
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.skill import string

FIELDS = {
    "objType",
    "readOnly",
    "name",
    "xOrigin",
    "yOrigin",
    "xGrids",
    "yGrids",
    "xMajor",
    "yMajor",
}


def read(observed: Observation, units: Units) -> Grids:
    rows = dict(observed.inventory).get("grids")
    if not isinstance(rows, tuple):
        raise PlainEDAError("NATIVE_GRIDS_UNAVAILABLE", "The native grid inventory is absent.")
    non_etch: Grid | None = None
    layers: list[LayerGrid] = []
    names: set[str] = set()
    for row in rows:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or not isinstance(row[0], str)
            or not isinstance(row[1], tuple)
            or not row[1]
            or row[1][0] is not None
        ):
            raise PlainEDAError("NATIVE_GRID_UNCLASSIFIED", "Invalid native grid record.")
        name, fields = row[0], Fields.from_native(row[1][1:])
        if (
            name in names
            or {key for key, _ in fields.entries} != FIELDS
            or fields.get("objType") != "grids"
            or fields.get("name") != name
            or fields.get("readOnly") is not None
        ):
            raise PlainEDAError(
                "NATIVE_GRID_UNCLASSIFIED", "Unknown or duplicated grid state.", name
            )
        names.add(name)
        spacings: list[tuple[Decimal, ...]] = []
        for axis in ("x", "y"):
            values = fields.get(axis + "Grids")
            if not isinstance(values, tuple) or not values:
                raise PlainEDAError(
                    "NATIVE_GRID_UNCLASSIFIED", "Grid spacings must be a list.", name
                )
            decoded = tuple(numeric(item, units) for item in values)
            with localcontext() as context:
                context.prec = 160
                if sum(decoded) != numeric(fields.get(axis + "Major"), units):
                    raise PlainEDAError(
                        "NATIVE_GRID_MAJOR_MISMATCH",
                        "Major spacing differs from its pattern.",
                        name,
                    )
            spacings.append(decoded)
        grid = Grid(
            numeric(fields.get("xOrigin"), units),
            numeric(fields.get("yOrigin"), units),
            spacings[0],
            spacings[1],
        )
        if name == "non-etch":
            non_etch = grid
        else:
            layers.append(LayerGrid("ETCH/" + name, grid))
    if non_etch is None:
        raise PlainEDAError("NATIVE_GRIDS_UNAVAILABLE", "The non-etch grid is missing.")
    return Grids(non_etch, tuple(layers))


def _literal(value: Decimal, units: Units) -> str:
    encoded = coordinate(value, units)
    return encoded if "." in encoded else encoded + ".0"


def plan(value: Grids | None, units: Units) -> list[str]:
    if value is None:
        return []
    lines: list[str] = []
    for name, grid in (
        ("non-etch", value.non_etch),
        *((row.layer.removeprefix("ETCH/"), row.grid) for row in value.layers),
    ):
        if grid is None or not grid.document().entries:
            continue
        lines.extend(
            [
                f"(setq pedaGrid (axlDBGridGet {string(name)}))",
                f'(unless pedaGrid (pedaFail "GRID_LAYER_MISSING" {string(name)}',
                ' "The native editor has no grid for this layer."))',
                "(setq pedaGridDirty nil)",
            ]
        )
        for field, amount in (("xOrigin", grid.origin_x), ("yOrigin", grid.origin_y)):
            if amount is not None:
                encoded = _literal(amount, units)
                lines.extend(
                    [
                        f"(unless (equal pedaGrid->{field} {encoded})",
                        f" pedaGrid->{field} = {encoded}",
                        " (setq pedaGridDirty t))",
                    ]
                )
        for field, spacings in (("xGrids", grid.x_spacing), ("yGrids", grid.y_spacing)):
            if spacings is not None:
                encoded = "(list " + " ".join(_literal(item, units) for item in spacings) + ")"
                lines.extend(
                    [
                        f"(unless (equal pedaGrid->{field} {encoded})",
                        f" pedaGrid->{field} = {encoded}",
                        " (setq pedaGridDirty t))",
                    ]
                )
        lines.extend(
            [
                "(when pedaGridDirty (unless (axlDBGridSet pedaGrid)",
                ' (error "GRID_WRITE_FAILED")))',
            ]
        )
    return lines


def verify(value: Grids | None, observed: Observation, units: Units) -> None:
    if value is None:
        return
    decoded = read(observed, units)
    actual = {"non-etch": decoded.non_etch, **{row.layer: row.grid for row in decoded.layers}}
    for name, grid in (
        ("non-etch", value.non_etch),
        *((row.layer, row.grid) for row in value.layers),
    ):
        if grid is None:
            continue
        live = actual.get(name)
        if live is None:
            raise PlainEDAError(
                "NATIVE_GRID_MISSING", "Requested grid is missing after reopen.", name
            )
        for field, requested in grid.document().entries:
            if requested != live.document().get(field):
                raise PlainEDAError(
                    "NATIVE_GRID_MISMATCH", "Persisted grid differs.", name + "." + field
                )
