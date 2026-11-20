"""Authored layer appearance and a native drawing's explicit RGB palette."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TypeGuard

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table

type RGB = tuple[int, int, int]


def rgb(value: Value | None) -> RGB:
    items = sequence(value)
    if len(items) != 3:
        raise PlainEDAError("INVALID_RGB", "An RGB color requires three integer channels 0..255.")
    red, green, blue = items
    if (
        not _integer(red)
        or not _integer(green)
        or not _integer(blue)
        or not (0 <= red <= 255 and 0 <= green <= 255 and 0 <= blue <= 255)
    ):
        raise PlainEDAError("INVALID_RGB", "An RGB color requires three integer channels 0..255.")
    return int(red), int(green), int(blue)


def _integer(value: Value | None) -> TypeGuard[int | Decimal]:
    return type(value) is int or (
        isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value()
    )


def layer_name(value: str) -> None:
    if (
        len(value.split("/")) != 2
        or any(not part or len(part) > 47 for part in value.split("/"))
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise PlainEDAError("INVALID_LAYER_NAME", "Use a complete CLASS/SUBCLASS name.", value)


@dataclass(frozen=True)
class LayerStyle:
    color: int | None = None
    pattern: int | None = None
    visible: bool | None = None

    def __post_init__(self) -> None:
        for name, value in (("color", self.color), ("pattern", self.pattern)):
            if value is not None and (type(value) is not int or not 0 <= value <= 255):
                raise PlainEDAError("INVALID_LAYER_STYLE", "Use an integer index 0..255.", name)
        if self.visible is not None and type(self.visible) is not bool:
            raise PlainEDAError("INVALID_LAYER_STYLE", "Visibility must be Boolean.")

    def document(self) -> Table:
        return table(
            freeze(
                {
                    key: value
                    for key, value in (
                        ("color", self.color),
                        ("pattern", self.pattern),
                        ("visible", self.visible),
                    )
                    if value is not None
                }
            )
        )

    @classmethod
    def read(cls, document: Table) -> LayerStyle:
        if not document.entries:
            raise PlainEDAError("INVALID_LAYER_STYLE", "Specify at least one appearance field.")
        if {name for name, _ in document.entries} - {"color", "pattern", "visible"}:
            raise PlainEDAError("INVALID_LAYER_STYLE", "Unknown layer appearance field.")
        color_val = document.get("color")
        pattern_val = document.get("pattern")
        visible_val = document.get("visible")
        if color_val is not None and not _integer(color_val):
            raise PlainEDAError("INVALID_LAYER_STYLE", "Color must be an integer.")
        if pattern_val is not None and not _integer(pattern_val):
            raise PlainEDAError("INVALID_LAYER_STYLE", "Pattern must be an integer.")
        if visible_val is not None and type(visible_val) is not bool:
            raise PlainEDAError("INVALID_LAYER_STYLE", "Visibility must be Boolean.")
        return cls(
            int(color_val) if color_val is not None else None,
            int(pattern_val) if pattern_val is not None else None,
            visible_val,
        )


@dataclass(frozen=True)
class Palette:
    background: RGB
    colors: tuple[RGB, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "background", rgb(self.background))
        if not 1 <= len(self.colors) <= 256:
            raise PlainEDAError("INVALID_PALETTE", "Use a palette with 1..256 RGB colors.")
        object.__setattr__(self, "colors", tuple(rgb(color) for color in self.colors))

    def document(self) -> Table:
        return Table((("background", self.background), ("colors", self.colors)))

    @classmethod
    def read(cls, document: Table) -> Palette:
        if {name for name, _ in document.entries} != {"background", "colors"}:
            raise PlainEDAError("INVALID_PALETTE", "A palette contains background and colors.")
        return cls(
            rgb(document.require("background")),
            tuple(rgb(item) for item in sequence(document.require("colors"))),
        )
