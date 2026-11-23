"""Shared editing controls and text-block dimensions, independent of native layout."""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass, replace
from decimal import Decimal
from typing import Any, cast

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import (
    EntityId,
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    integer,
    number,
)
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import scalar
from plaineda.footprint.display import LayerStyle, Palette, layer_name
from plaineda.footprint.fillets import Fillets
from plaineda.footprint.grids import Grids, LayerGrid
from plaineda.footprint.schema import validate
from plaineda.footprint.shape_parameters import ShapeOverride, Shapes
from plaineda.footprint.test_preparation import TestPreparation

_LENGTH_FIELDS = frozenset(
    {
        "minimum_pad_entry_length",
        "extra_clearance",
        "minimum_aperture",
        "suppress_below_length",
        "combine_pin_voids_distance",
        "line_extra_clearance",
        "text_extra_clearance",
        "shape_extra_clearance",
        "border_width",
        "line_width_1",
        "line_spacing_1",
        "line_width_2",
        "line_spacing_2",
        "fixed_width",
        "extra_width",
        "pin_default_clearance",
        "line_default_clearance",
        "trace_default_clearance",
        "text_default_clearance",
        "shape_default_clearance",
        "rectangle_default_clearance",
        "thermal_width",
        "maximum_offset",
        "minimum_line_width",
        "maximum_line_width",
        "minimum_arc_offset",
        "maximum_arc_offset",
        "minimum_size",
        "maximum_size",
        "origin_x",
        "origin_y",
        "x_spacing",
        "y_spacing",
        "minimum_spacing",
        "minimum",
        "maximum",
        "offset_x",
        "offset_y",
        "width",
        "height",
        "line_width",
        "character_spacing",
        "line_spacing",
    }
)


def convert_parameter_units(
    settings: Settings,
    blocks: tuple[TextBlock, ...],
    source: Units,
    target: Units,
    *,
    policies: dict[tuple[str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[Settings, tuple[TextBlock, ...], tuple[LengthConversion, ...]]:
    """Convert classified dimensional Footprint controls and text-block metrics.

    This typed traversal intentionally lists length-bearing field names. Angles,
    counts, identifiers, enum values and visual state remain unchanged. Policies
    are keyed by ``(owner, field path)`` and are rejected when they do not match
    a converted dimensional field.
    """
    selected = policies or {}
    used: set[tuple[str, str]] = set()
    reports: list[LengthConversion] = []

    def convert(value: Decimal, path: str, field_name: str = "") -> Decimal:
        key = ("parameters", path)
        policy = selected.get(key)
        if key in selected:
            used.add(key)
        result = convert_length(
            value,
            source,
            target,
            owner=key[0],
            field=key[1],
            quantization=policy or default_quantization,
        )
        emitted = result.emitted
        if field_name == "minimum_aperture" and value > 0 and emitted <= 0:
            emitted = target.quantum
            result = replace(result, emitted=emitted)
        reports.append(result)
        return emitted

    def walk(value: Any, path: str, field_name: str = "") -> Any:
        if isinstance(value, Decimal):
            if field_name not in _LENGTH_FIELDS:
                return value
            return convert(value, path, field_name)
        if isinstance(value, Point):
            return Point(
                convert(value.x, path + ".x"),
                convert(value.y, path + ".y"),
            )
        if is_dataclass(value) and not isinstance(value, type):
            changes = {
                item.name: walk(
                    getattr(value, item.name),
                    path + "." + item.name,
                    item.name,
                )
                for item in fields(value)
            }
            return replace(value, **changes)
        if isinstance(value, tuple):
            items = cast(tuple[Any, ...], value)
            if field_name in {"x_spacing", "y_spacing"}:
                return tuple(
                    walk(item, f"{path}[{index}]", field_name) for index, item in enumerate(items)
                )
            if field_name == "overrides" and all(isinstance(item, ShapeOverride) for item in items):
                return tuple(
                    walk(item, f"{path}[scope={item.scope}]", field_name) for item in items
                )
            if field_name == "layers" and all(isinstance(item, LayerGrid) for item in items):
                return tuple(
                    walk(item, f"{path}[layer={item.layer}]", field_name) for item in items
                )
            return tuple(
                walk(item, f"{path}[{index}]", field_name) for index, item in enumerate(items)
            )
        return value

    converted_settings = walk(settings, "settings")
    assert isinstance(converted_settings, Settings)
    converted_blocks = tuple(
        cast(TextBlock, walk(block, f"text_blocks[index={block.index}]")) for block in blocks
    )
    unused = set(selected) - used
    if unused:
        owner, path = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a dimensional parameter field.",
            f"{owner}.{path}",
        )
    return converted_settings, converted_blocks, tuple(reports)


@dataclass(frozen=True)
class Display:
    active_layer: str = ""
    alternate_layer: str = ""
    highlight_color: int | None = None
    layers: tuple[tuple[str, LayerStyle], ...] = ()
    palette: Palette | None = None

    def __post_init__(self) -> None:
        if len({name.casefold() for name, _ in self.layers}) != len(self.layers):
            raise PlainEDAError("DUPLICATE_LAYER_STYLE", "A layer has more than one style.")
        for name, style in self.layers:
            layer_name(name)
            if not style.document().entries:
                raise PlainEDAError("INVALID_LAYER_STYLE", "Specify at least one appearance field.")
        # Allegro stores class/subclass names in uppercase and resolves their
        # case aliases to that same layer; canonical map keys use its spelling.
        object.__setattr__(
            self, "layers", tuple(sorted((name.upper(), style) for name, style in self.layers))
        )
        object.__setattr__(self, "active_layer", self.active_layer.upper())
        object.__setattr__(self, "alternate_layer", self.alternate_layer.upper())

    def document(self) -> Table:
        fields: dict[str, object] = {}
        if self.active_layer:
            fields["active_layer"] = self.active_layer
        if self.alternate_layer:
            fields["alternate_layer"] = self.alternate_layer
        if self.highlight_color is not None:
            fields["highlight_color"] = self.highlight_color
        if self.layers:
            fields["layers"] = {name: style.document() for name, style in self.layers}
        if self.palette is not None:
            fields["palette"] = self.palette.document()
        return table(freeze(fields))


@dataclass(frozen=True)
class Smoothing:
    corner: str = "DEG45"
    fixed_pad_entry: str = "RECTANGULAR"
    iterations: int = 10
    minimum_pad_entry_length: Decimal | None = None
    allow_electrical_drcs: bool = False

    def document(self) -> Table:
        fields: dict[str, object] = {
            "corner": self.corner,
            "fixed_pad_entry": self.fixed_pad_entry,
            "iterations": self.iterations,
            "allow_electrical_drcs": self.allow_electrical_drcs,
        }
        if self.minimum_pad_entry_length is not None:
            fields["minimum_pad_entry_length"] = self.minimum_pad_entry_length
        return table(freeze(fields))


@dataclass(frozen=True)
class Settings:
    display: Display = Display()
    smoothing: Smoothing | None = None
    shapes: Shapes | None = None
    fillets: Fillets | None = None
    grids: Grids | None = None
    test_preparation: TestPreparation | None = None

    @classmethod
    def read(cls, document: Table) -> Settings:
        validate(document)
        display = table(document.require("display"))
        color = display.get("highlight_color")
        assert color is None or isinstance(color, int | Decimal)
        controls = Display(
            text(display.get("active_layer", "")),
            text(display.get("alternate_layer", "")),
            int(color) if color is not None else None,
            tuple(
                (name, LayerStyle.read(table(style)))
                for name, style in table(display.get("layers", Table())).entries
            ),
            Palette.read(table(display.require("palette")))
            if display.get("palette") is not None
            else None,
        )
        smoothing = None
        if document.get("smoothing") is not None:
            row = table(document.require("smoothing"))
            iterations, allow_drcs = (
                row.get("iterations", 10),
                row.get("allow_electrical_drcs", False),
            )
            assert isinstance(iterations, int | Decimal) and isinstance(allow_drcs, bool)
            length = row.get("minimum_pad_entry_length")
            smoothing = Smoothing(
                text(row.get("corner", "DEG45")),
                text(row.get("fixed_pad_entry", "RECTANGULAR")),
                int(iterations),
                number(length) if length is not None else None,
                allow_drcs,
            )
        shapes = document.get("shapes")
        fillets = document.get("fillets")
        grids = document.get("grids")
        test_preparation = document.get("test_preparation")
        return cls(
            controls,
            smoothing,
            Shapes.read(table(shapes)) if shapes is not None else None,
            Fillets.read(table(fillets)) if fillets is not None else None,
            Grids.read(table(grids)) if grids is not None else None,
            TestPreparation.read(table(test_preparation)) if test_preparation is not None else None,
        )

    def document(self, blocks: tuple[TextBlock, ...] = ()) -> Table:
        result = Table(
            (
                ("display", self.display.document()),
                ("schema", "plaineda/footprint-parameters/1"),
                ("text_blocks", tuple(block.document() for block in blocks)),
            )
        )
        if self.smoothing is not None:
            result = result.with_field("smoothing", self.smoothing.document())
        if self.shapes is not None:
            result = result.with_field("shapes", self.shapes.document())
        if self.fillets is not None:
            result = result.with_field("fillets", self.fillets.document())
        if self.grids is not None:
            result = result.with_field("grids", self.grids.document())
        if self.test_preparation is not None:
            result = result.with_field("test_preparation", self.test_preparation.document())
        return result


@dataclass(frozen=True)
class TextBlock:
    id: EntityId
    index: int
    width: Decimal
    height: Decimal
    line_width: Decimal
    character_spacing: Decimal
    line_spacing: Decimal
    name: str = ""

    def __post_init__(self) -> None:
        if len(self.name) > 1024 or any(ord(c) < 32 for c in self.name):
            raise PlainEDAError(
                "INVALID_TEXT_BLOCK_NAME", "A text block name must be printable text."
            )
        index = integer(self.index)
        if not 0 <= index < 128:
            raise PlainEDAError(
                "INVALID_TEXT_BLOCK_NUMBER",
                "A text block requires one native number from 1 through 128.",
            )
        dimensions = {
            "width": number(self.width),
            "height": number(self.height),
            "line_width": number(self.line_width),
            "character_spacing": number(self.character_spacing),
            "line_spacing": number(self.line_spacing),
        }
        if (
            dimensions["width"] <= 0
            or dimensions["height"] <= 0
            or any(
                dimensions[field] < 0
                for field in ("line_width", "character_spacing", "line_spacing")
            )
        ):
            raise PlainEDAError(
                "INVALID_TEXT_BLOCK_DIMENSION",
                "Text Block width and height must be positive; "
                "other dimensions cannot be negative.",
                self.name,
            )
        object.__setattr__(self, "index", index)
        for field, value in dimensions.items():
            object.__setattr__(self, field, value)

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    "number": self.index + 1,
                    "width": self.width,
                    "height": self.height,
                    "line_width": self.line_width,
                    "character_spacing": self.character_spacing,
                    "line_spacing": self.line_spacing,
                }
            )
        )
        return result.with_field("name", self.name) if self.name else result

    @classmethod
    def read_all(cls, document: Table) -> tuple[TextBlock, ...]:
        validate(document)
        blocks: list[TextBlock] = []
        for value in sequence(document.require("text_blocks")):
            row = table(value)
            authored_number = row.get("number")
            if authored_number is not None:
                native_number = integer(authored_number)
                if (
                    not 1 <= native_number <= 128
                    or row.get("id") is not None
                    or row.get("index") is not None
                ):
                    raise PlainEDAError(
                        "INVALID_TEXT_BLOCK_NUMBER",
                        "A numeric text block requires one native number from 1 through 128.",
                    )
                index = native_number - 1
                identity = EntityId(f"text-block:{native_number}")
            else:
                index = row.require("index")
                assert isinstance(index, int | Decimal)
                if not 0 <= int(index) < 128:
                    raise PlainEDAError(
                        "INVALID_TEXT_BLOCK_NUMBER",
                        "Legacy text block indices must identify native blocks 1 through 128.",
                    )
                identity = EntityId(text(row.require("id")))
            blocks.append(
                cls(
                    identity,
                    int(index),
                    scalar(row, "width"),
                    scalar(row, "height"),
                    scalar(row, "line_width"),
                    scalar(row, "character_spacing"),
                    scalar(row, "line_spacing")
                    if row.get("line_spacing") is not None
                    else scalar(row, "height"),
                    text(row.get("name", "")),
                )
            )
        names = [block.name.casefold() for block in blocks if block.name]
        if len(names) != len(set(names)):
            raise PlainEDAError("DUPLICATE_TEXT_BLOCK_NAME", "Text block names must be unique.")
        if len({block.index for block in blocks}) != len(blocks):
            raise PlainEDAError(
                "DUPLICATE_TEXT_BLOCK_NUMBER", "A native text block number may be defined once."
            )
        return tuple(sorted(blocks, key=lambda block: block.index))
