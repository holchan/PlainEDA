"""Sparse editing grids with simple spacing or an ordered repeating pattern."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, sequence, table, text
from plaineda.core.values import Units, number


def _spacing(value: Value | None) -> tuple[Decimal, ...] | None:
    if value is None:
        return None
    return tuple(number(item) for item in value) if isinstance(value, tuple) else (number(value),)


@dataclass(frozen=True)
class Grid:
    origin_x: Decimal | None = None
    origin_y: Decimal | None = None
    x_spacing: tuple[Decimal, ...] | None = None
    y_spacing: tuple[Decimal, ...] | None = None

    def __post_init__(self) -> None:
        for spacings in (self.x_spacing, self.y_spacing):
            if spacings is not None and (not spacings or any(item <= 0 for item in spacings)):
                raise PlainEDAError("INVALID_GRID_SPACING", "Grid spacings must be positive.")

    @classmethod
    def read(cls, row: Table) -> Grid:
        x, y = row.get("origin_x"), row.get("origin_y")
        return cls(
            number(x) if x is not None else None,
            number(y) if y is not None else None,
            _spacing(row.get("x_spacing")),
            _spacing(row.get("y_spacing")),
        )

    def document(self) -> Table:
        result = Table()
        for name, value in (("origin_x", self.origin_x), ("origin_y", self.origin_y)):
            if value is not None:
                result = result.with_field(name, value)
        for name, spacings in (("x_spacing", self.x_spacing), ("y_spacing", self.y_spacing)):
            if spacings is not None:
                result = result.with_field(name, spacings[0] if len(spacings) == 1 else spacings)
        return result


@dataclass(frozen=True)
class LayerGrid:
    layer: str
    grid: Grid

    def __post_init__(self) -> None:
        if not self.layer.startswith("ETCH/") or not self.layer.removeprefix("ETCH/"):
            raise PlainEDAError("INVALID_GRID_LAYER", "A layer grid requires an ETCH layer.")

    @classmethod
    def read(cls, row: Table) -> LayerGrid:
        return cls(text(row.require("layer")), Grid.read(row))

    def document(self) -> Table:
        return self.grid.document().with_field("layer", self.layer)


@dataclass(frozen=True)
class Grids:
    non_etch: Grid | None = None
    layers: tuple[LayerGrid, ...] = ()

    def __post_init__(self) -> None:
        if self.non_etch is not None and any(
            item is not None and len(item) != 1
            for item in (self.non_etch.x_spacing, self.non_etch.y_spacing)
        ):
            raise PlainEDAError(
                "INVALID_GRID_PATTERN", "The non-etch grid accepts one spacing per axis."
            )
        if len({row.layer.casefold() for row in self.layers}) != len(self.layers):
            raise PlainEDAError("DUPLICATE_GRID_LAYER", "A layer has more than one grid.")

    @classmethod
    def read(cls, source: Table) -> Grids:
        non_etch = source.get("non_etch")
        return cls(
            Grid.read(table(non_etch)) if non_etch is not None else None,
            tuple(LayerGrid.read(table(row)) for row in sequence(source.get("layers", ()))),
        )

    def document(self) -> Table:
        result = Table()
        if self.non_etch is not None:
            result = result.with_field("non_etch", self.non_etch.document())
        if self.layers:
            result = result.with_field("layers", tuple(row.document() for row in self.layers))
        return result

    def validate_context(self, units: Units, extents: Table, layers: tuple[str, ...]) -> None:
        for owner, grid in (
            ("non_etch", self.non_etch),
            *((row.layer, row.grid) for row in self.layers),
        ):
            if grid is None:
                continue
            if owner != "non_etch" and owner not in layers:
                raise PlainEDAError(
                    "GRID_LAYER_MISSING", "Grid layer is not in the stackup.", owner
                )
            for axis, origin in (("x", grid.origin_x), ("y", grid.origin_y)):
                if (
                    origin is not None
                    and origin != 0
                    and not (
                        number(extents.require("min_" + axis))
                        <= origin
                        <= number(extents.require("max_" + axis))
                    )
                ):
                    raise PlainEDAError(
                        "GRID_ORIGIN_OUTSIDE_EXTENTS",
                        "Grid origin must be inside the extents or zero.",
                        owner + ".origin_" + axis,
                    )
            values = tuple(item for item in (grid.origin_x, grid.origin_y) if item is not None)
            values += tuple(
                item
                for spacings in (grid.x_spacing, grid.y_spacing)
                if spacings is not None
                for item in spacings
            )
            with localcontext() as context:
                context.prec = 160
                for value in values:
                    if value % units.quantum != 0:
                        raise PlainEDAError(
                            "GRID_QUANTUM_INVALID", "Grid value is off the design grid.", owner
                        )
