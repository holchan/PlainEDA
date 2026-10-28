"""Typed shape-editing preferences; omitted controls retain the native preset."""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table, text
from plaineda.core.values import integer, number
from plaineda.footprint.artwork import Point


def _number(document: Table, key: str) -> Decimal | None:
    value = document.get(key)
    return number(value) if value is not None else None


def _text(document: Table, key: str) -> str | None:
    value = document.get(key)
    return text(value) if value is not None else None


def _bool(document: Table, key: str) -> bool | None:
    value = document.get(key)
    if value is not None and type(value) is not bool:
        raise PlainEDAError(
            "INVALID_BOOLEAN",
            "Use true or false for a Boolean field.",
            "shapes." + key,
            "Replace the value with true or false, or omit the field to use its default.",
        )
    return value


def _int(document: Table, key: str) -> int | None:
    value = document.get(key)
    return integer(value) if value is not None else None


def _scalars(value: ShapeConnection | ThermalWidth) -> Table:
    return table(
        freeze(
            {
                field.name: item
                for field in fields(value)
                if (item := getattr(value, field.name)) is not None
            }
        )
    )


@dataclass(frozen=True)
class Hatch:
    border_width: Decimal | None = None
    line_width_1: Decimal | None = None
    line_spacing_1: Decimal | None = None
    line_angle_1: Decimal | None = None
    line_width_2: Decimal | None = None
    line_spacing_2: Decimal | None = None
    line_angle_2: Decimal | None = None
    origin: Point | None = None
    snap_voids: bool | None = None

    def __post_init__(self) -> None:
        if self.border_width is not None and any(
            width is not None and width > self.border_width
            for width in (self.line_width_1, self.line_width_2)
        ):
            raise PlainEDAError(
                "INVALID_SHAPE_HATCH", "Hatch lines cannot exceed the border width."
            )

    @classmethod
    def read(cls, document: Table) -> Hatch:
        origin = document.get("origin")
        point = table(origin) if origin is not None else None
        return cls(
            _number(document, "border_width"),
            _number(document, "line_width_1"),
            _number(document, "line_spacing_1"),
            _number(document, "line_angle_1"),
            _number(document, "line_width_2"),
            _number(document, "line_spacing_2"),
            _number(document, "line_angle_2"),
            Point(number(point.require("x")), number(point.require("y")))
            if point is not None
            else None,
            _bool(document, "snap_voids"),
        )

    def document(self) -> Table:
        values = {
            field.name: value
            for field in fields(self)
            if field.name != "origin" and (value := getattr(self, field.name)) is not None
        }
        result = table(freeze(values))
        if self.origin is not None:
            result = result.with_field(
                "origin", table(freeze({"x": self.origin.x, "y": self.origin.y}))
            )
        return result


@dataclass(frozen=True)
class ShapeConnection:
    clearance: str | None = None
    extra_clearance: Decimal | None = None
    thermal: str | None = None
    best_fit: bool | None = None
    minimum_connections: int | None = None
    maximum_connections: int | None = None

    def __post_init__(self) -> None:
        low, high = self.minimum_connections, self.maximum_connections
        if low is not None and high is not None and low > high:
            raise PlainEDAError("INVALID_SHAPE_THERMALS", "Minimum thermal count exceeds maximum.")
        limit = 8 if self.thermal == "EIGHT_WAY" else 4 if self.thermal is not None else 8
        if any(count is not None and not 1 <= count <= limit for count in (low, high)):
            raise PlainEDAError(
                "INVALID_SHAPE_THERMALS", "Thermal count exceeds the pattern's range."
            )

    @classmethod
    def read(cls, document: Table) -> ShapeConnection:
        return cls(
            _text(document, "clearance"),
            _number(document, "extra_clearance"),
            _text(document, "thermal"),
            _bool(document, "best_fit"),
            _int(document, "minimum_connections"),
            _int(document, "maximum_connections"),
        )

    def document(self) -> Table:
        return _scalars(self)


@dataclass(frozen=True)
class ThermalWidth:
    use_hatch_width: bool | None = None
    use_fixed_width: bool | None = None
    fixed_width: Decimal | None = None
    extra_width: Decimal | None = None

    @classmethod
    def read(cls, document: Table) -> ThermalWidth:
        return cls(
            _bool(document, "use_hatch_width"),
            _bool(document, "use_fixed_width"),
            _number(document, "fixed_width"),
            _number(document, "extra_width"),
        )

    def document(self) -> Table:
        return _scalars(self)


@dataclass(frozen=True)
class DynamicShapes:
    artwork_format: str | None = None
    minimum_aperture: Decimal | None = None
    suppress_below_length: Decimal | None = None
    combine_pin_voids_distance: Decimal | None = None
    acute_corners: str | None = None
    delete_antenna_shapes: bool | None = None
    delete_isolated_shapes: bool | None = None
    combine_return_path_voids: bool | None = None
    fill_style: str | None = None
    pad_void_corners: str | None = None
    void_suppressed_pads: bool | None = None
    line_extra_clearance: Decimal | None = None
    text_extra_clearance: Decimal | None = None
    shape_extra_clearance: Decimal | None = None
    hatch: Hatch | None = None
    pins: ShapeConnection | None = None
    smd: ShapeConnection | None = None
    vias: ShapeConnection | None = None
    thermal_width: ThermalWidth | None = None

    def __post_init__(self) -> None:
        if self.delete_antenna_shapes is True and self.delete_isolated_shapes is False:
            raise PlainEDAError(
                "INVALID_SHAPE_DELETION",
                "Automatic antenna deletion requires isolated-shape deletion.",
            )

    @classmethod
    def read(cls, document: Table) -> DynamicShapes:
        hatch, width = document.get("hatch"), document.get("thermal_width")
        pins, smd, vias = (document.get(key) for key in ("pins", "smd", "vias"))
        return cls(
            _text(document, "artwork_format"),
            _number(document, "minimum_aperture"),
            _number(document, "suppress_below_length"),
            _number(document, "combine_pin_voids_distance"),
            _text(document, "acute_corners"),
            _bool(document, "delete_antenna_shapes"),
            _bool(document, "delete_isolated_shapes"),
            _bool(document, "combine_return_path_voids"),
            _text(document, "fill_style"),
            _text(document, "pad_void_corners"),
            _bool(document, "void_suppressed_pads"),
            _number(document, "line_extra_clearance"),
            _number(document, "text_extra_clearance"),
            _number(document, "shape_extra_clearance"),
            Hatch.read(table(hatch)) if hatch is not None else None,
            ShapeConnection.read(table(pins)) if pins is not None else None,
            ShapeConnection.read(table(smd)) if smd is not None else None,
            ShapeConnection.read(table(vias)) if vias is not None else None,
            ThermalWidth.read(table(width)) if width is not None else None,
        )

    def document(self) -> Table:
        children = {"hatch", "pins", "smd", "vias", "thermal_width"}
        result = table(
            freeze(
                {
                    field.name: value
                    for field in fields(self)
                    if field.name not in children
                    and (value := getattr(self, field.name)) is not None
                }
            )
        )
        for key in children:
            child = getattr(self, key)
            if child is not None:
                result = result.with_field(key, child.document())
        return result


@dataclass(frozen=True)
class StaticShapes:
    minimum_aperture: Decimal | None = None
    suppress_below_length: Decimal | None = None
    splitting: str | None = None
    combine_pin_voids: bool | None = None
    acute_corners: str | None = None
    snap_hatch_voids: bool | None = None
    pin_clearance: str | None = None
    pin_default_clearance: Decimal | None = None
    pin_thermal: str | None = None
    via_thermal: str | None = None
    line_clearance: str | None = None
    line_default_clearance: Decimal | None = None
    trace_clearance: str | None = None
    trace_default_clearance: Decimal | None = None
    text_clearance: str | None = None
    text_default_clearance: Decimal | None = None
    shape_clearance: str | None = None
    shape_default_clearance: Decimal | None = None
    rectangle_clearance: str | None = None
    rectangle_default_clearance: Decimal | None = None
    thermal_connections: int | None = None
    thermal_width: Decimal | None = None

    def __post_init__(self) -> None:
        for target in ("pin", "line", "trace", "text", "shape", "rectangle"):
            mode = getattr(self, target + "_clearance")
            value = getattr(self, target + "_default_clearance")
            if (mode == "DEFAULT") != (value is not None):
                raise PlainEDAError(
                    "INVALID_SHAPE_CLEARANCE",
                    "A default clearance value belongs only to DEFAULT mode.",
                    target,
                    "Set both the DEFAULT mode and its nonnegative clearance value.",
                )
            if value is not None and number(value) < 0:
                raise PlainEDAError(
                    "INVALID_SHAPE_CLEARANCE", "Default clearance must be nonnegative.", target
                )

    @classmethod
    def read(cls, document: Table) -> StaticShapes:
        return cls(
            minimum_aperture=_number(document, "minimum_aperture"),
            suppress_below_length=_number(document, "suppress_below_length"),
            splitting=_text(document, "splitting"),
            combine_pin_voids=_bool(document, "combine_pin_voids"),
            acute_corners=_text(document, "acute_corners"),
            snap_hatch_voids=_bool(document, "snap_hatch_voids"),
            pin_clearance=_text(document, "pin_clearance"),
            pin_default_clearance=_number(document, "pin_default_clearance"),
            pin_thermal=_text(document, "pin_thermal"),
            via_thermal=_text(document, "via_thermal"),
            line_clearance=_text(document, "line_clearance"),
            line_default_clearance=_number(document, "line_default_clearance"),
            trace_clearance=_text(document, "trace_clearance"),
            trace_default_clearance=_number(document, "trace_default_clearance"),
            text_clearance=_text(document, "text_clearance"),
            text_default_clearance=_number(document, "text_default_clearance"),
            shape_clearance=_text(document, "shape_clearance"),
            shape_default_clearance=_number(document, "shape_default_clearance"),
            rectangle_clearance=_text(document, "rectangle_clearance"),
            rectangle_default_clearance=_number(document, "rectangle_default_clearance"),
            thermal_connections=_int(document, "thermal_connections"),
            thermal_width=_number(document, "thermal_width"),
        )

    def document(self) -> Table:
        return table(
            freeze(
                {
                    field.name: value
                    for field in fields(self)
                    if (value := getattr(self, field.name)) is not None
                }
            )
        )


SHAPE_GROUPS = ("OUTER", "INNER_PLANE", "INNER_SIGNAL")


@dataclass(frozen=True)
class ShapeOverride:
    scope: str
    dynamic: DynamicShapes = DynamicShapes()
    partial_hatch_fill: str | None = None

    def __post_init__(self) -> None:
        if self.scope not in SHAPE_GROUPS and (
            not self.scope.startswith("ETCH/")
            or not self.scope.removeprefix("ETCH/")
            or any(character in self.scope for character in "\r\n:\\")
            or self.scope.count("/") != 1
            or self.scope.removeprefix("ETCH/").upper().startswith("CDN_")
        ):
            raise PlainEDAError(
                "INVALID_SHAPE_SCOPE", "Use a conductor layer or shape group.", self.scope
            )
        if self.partial_hatch_fill not in {None, "OFF", "LOW", "MEDIUM", "HIGH"}:
            raise PlainEDAError("INVALID_SHAPE_FILL", "Unknown partial hatch fill.", self.scope)
        if not self.dynamic.document().entries and self.partial_hatch_fill is None:
            raise PlainEDAError(
                "EMPTY_SHAPE_OVERRIDE", "An override needs an explicit control.", self.scope
            )

    @classmethod
    def read(cls, scope: str, document: Table) -> ShapeOverride:
        return cls(
            scope,
            DynamicShapes.read(document.without("partial_hatch_fill")),
            _text(document, "partial_hatch_fill"),
        )

    def document(self) -> Table:
        result = self.dynamic.document()
        if self.partial_hatch_fill is not None:
            result = result.with_field("partial_hatch_fill", self.partial_hatch_fill)
        return result


@dataclass(frozen=True)
class Shapes:
    partial_hatch_fill: str | None = None
    static: StaticShapes | None = None
    dynamic: DynamicShapes | None = None
    overrides: tuple[ShapeOverride, ...] = ()

    def __post_init__(self) -> None:
        if len({row.scope.casefold() for row in self.overrides}) != len(self.overrides):
            raise PlainEDAError("DUPLICATE_SHAPE_SCOPE", "Each scope has one override owner.")
        object.__setattr__(
            self, "overrides", tuple(sorted(self.overrides, key=lambda row: row.scope))
        )

    def validate_layers(self, conductors: tuple[str, ...]) -> None:
        for row in self.overrides:
            if row.scope not in SHAPE_GROUPS and row.scope not in conductors:
                raise PlainEDAError(
                    "SHAPE_LAYER_MISSING", "Override layer is not a conductor.", row.scope
                )

    @classmethod
    def read(cls, document: Table) -> Shapes:
        static = document.get("static")
        dynamic = document.get("dynamic")
        return cls(
            _text(document, "partial_hatch_fill"),
            StaticShapes.read(table(static)) if static is not None else None,
            DynamicShapes.read(table(dynamic)) if dynamic is not None else None,
            tuple(
                ShapeOverride.read(scope, table(value))
                for scope, value in table(document.get("overrides", Table())).entries
            ),
        )

    def document(self) -> Table:
        result = Table()
        if self.partial_hatch_fill is not None:
            result = result.with_field("partial_hatch_fill", self.partial_hatch_fill)
        if self.static is not None:
            result = result.with_field("static", self.static.document())
        if self.dynamic is not None:
            result = result.with_field("dynamic", self.dynamic.document())
        if self.overrides:
            result = result.with_field(
                "overrides", Table(tuple((row.scope, row.document()) for row in self.overrides))
            )
        return result
