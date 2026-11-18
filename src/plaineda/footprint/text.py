"""Authored text and its presentation, independent from native text handles."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    Value,
    canonical_json,
    freeze,
    read_json,
    sequence,
    table,
    text,
)
from plaineda.core.textbytes import content, octets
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
from plaineda.footprint.schema import validate


@dataclass(frozen=True)
class FontStyle:
    """A named reusable text presentation owned by its native style name."""

    name: str
    font: str
    height: Decimal
    line_spacing: Decimal
    width_scale_percent: int
    bold: bool = False
    italic: bool = False
    underline: bool = False

    def __post_init__(self) -> None:
        if (
            not self.name.strip()
            or len(self.name) > 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in self.name)
        ):
            raise PlainEDAError("INVALID_FONT_STYLE_NAME", "Font Style needs a printable name.")
        if (
            not self.font.strip()
            or len(self.font) > 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in self.font)
        ):
            raise PlainEDAError("INVALID_FONT_STYLE_FONT", "Font Style needs a font name.")
        height = number(self.height)
        line_spacing = number(self.line_spacing)
        if height <= 0 or line_spacing <= 0:
            raise PlainEDAError(
                "INVALID_FONT_STYLE_DIMENSION",
                "Font Style height and line spacing must be positive.",
                self.name,
            )
        width_scale = integer(self.width_scale_percent)
        if width_scale <= 0:
            raise PlainEDAError(
                "INVALID_FONT_STYLE_WIDTH_SCALE",
                "Font Style width_scale_percent must be positive.",
                self.name,
            )
        for field_name in ("bold", "italic", "underline"):
            if not isinstance(getattr(self, field_name), bool):
                raise PlainEDAError(
                    "INVALID_FONT_STYLE_ATTRIBUTE",
                    f"Font Style {field_name} must be a boolean.",
                    self.name,
                )
        object.__setattr__(self, "height", height)
        object.__setattr__(self, "line_spacing", line_spacing)
        object.__setattr__(self, "width_scale_percent", width_scale)

    def document(self) -> Table:
        return table(
            freeze(
                {
                    "name": self.name,
                    "font": self.font,
                    "height": self.height,
                    "line_spacing": self.line_spacing,
                    "width_scale_percent": self.width_scale_percent,
                    "bold": self.bold,
                    "italic": self.italic,
                    "underline": self.underline,
                }
            )
        )

    @classmethod
    def read_all(cls, document: Table) -> tuple[FontStyle, ...]:
        """Read and validate the natural-name style definitions in text.toml."""
        validate(document)
        result: list[FontStyle] = []
        for raw in sequence(document.get("font_styles", ())):
            row = table(raw)
            name = text(row.require("name"))
            font = text(row.require("font"))
            attributes: dict[str, bool] = {}
            for field in ("bold", "italic", "underline"):
                value = row.get(field, False)
                if not isinstance(value, bool):
                    raise PlainEDAError(
                        "INVALID_FONT_STYLE_ATTRIBUTE",
                        f"Font Style {field} must be a boolean.",
                        name,
                    )
                attributes[field] = value
            result.append(
                cls(
                    name,
                    font,
                    scalar(row, "height"),
                    scalar(row, "line_spacing"),
                    integer(row.require("width_scale_percent")),
                    **attributes,
                )
            )
        keys = [item.name for item in result]
        if len(keys) != len(set(keys)):
            raise PlainEDAError("DUPLICATE_FONT_STYLE_NAME", "Font Style names must be unique.")
        return tuple(sorted(result, key=lambda item: item.name.casefold()))


@dataclass(frozen=True)
class Text:
    id: EntityId
    index: int
    value: str
    position: Point
    rotation: Decimal
    mirrored: bool
    layer: str
    block: EntityId | None
    justify: str = "LEFT"
    encoding: str = "utf-8"
    block_number: int | None = None
    font_style: str | None = None

    def __post_init__(self) -> None:
        if self.block is not None and self.font_style is not None:
            raise PlainEDAError(
                "INVALID_TEXT_PRESENTATION",
                "Text can select only one numeric Text Block or named Font Style.",
            )
        if self.block is None and self.block_number is not None:
            raise PlainEDAError(
                "INVALID_TEXT_PRESENTATION",
                "A numeric Text Block observation requires a typed owner.",
            )
        if self.block_number is not None:
            block_number = integer(self.block_number)
            if not 1 <= block_number <= 128:
                raise PlainEDAError(
                    "INVALID_TEXT_BLOCK_NUMBER",
                    "Text requires a native text block number from 1 through 128.",
                )
            object.__setattr__(self, "block_number", block_number)
        if self.font_style is not None and not self.font_style.strip():
            raise PlainEDAError("INVALID_FONT_STYLE_REFERENCE", "Font Style name is required.")

    def document(self) -> Table:
        fields: dict[str, object] = {
            "id": self.id.value,
            "index": self.index,
            "value": self.value,
            "x": self.position.x,
            "y": self.position.y,
            "rotation": self.rotation,
            "mirrored": self.mirrored,
            "layer": self.layer,
            "justify": self.justify,
                }
        if self.font_style is not None:
            fields["font_style"] = self.font_style
        elif self.block is not None:
            fields["text_block"] = (
                self.block_number if self.block_number is not None else self.block.value
            )
        result = table(freeze(fields))
        return result if self.encoding == "utf-8" else result.with_field("encoding", self.encoding)

    def source_document(self) -> Table:
        """Write native text facts, never a per-occurrence identity or enumeration index."""
        return self.document().without("id", "index")

    @classmethod
    def read_all(cls, document: Table) -> tuple[Text, ...]:
        validate(document)
        result: list[Text] = []
        for ordinal, raw in enumerate(sequence(document.require("texts"))):
            row = table(raw)
            index = integer(row.get("index", ordinal))
            mirrored = row.require("mirrored")
            if not isinstance(mirrored, bool):
                raise PlainEDAError("INVALID_TEXT_MIRROR", "Text mirrored must be Boolean.")
            value = text(row.require("value"))
            raw = octets(value, text(row.get("encoding", "utf-8")))
            value, encoding = content(raw)
            if any(byte in raw for byte in (13, 10, 0)):
                raise PlainEDAError(
                    "INVALID_TEXT_LINE",
                    "A text record requires one line without control characters.",
                )
            layer = text(row.require("layer"))
            if len(layer.split("/")) != 2 or not all(layer.split("/")):
                raise PlainEDAError("INVALID_LAYER", "Text requires a class/subclass layer.")
            raw_block = row.get("text_block")
            raw_style = row.get("font_style")
            if raw_block is not None and raw_style is not None:
                raise PlainEDAError(
                    "INVALID_TEXT_PRESENTATION",
                    "Text can select only one numeric Text Block or named Font Style.",
                )
            if raw_style is not None:
                block_number = None
                block_id = None
                font_style = text(raw_style)
                if not font_style.strip():
                    raise PlainEDAError(
                        "INVALID_FONT_STYLE_REFERENCE", "Font Style name is required."
                    )
            elif raw_block is not None:
                font_style = None
                if isinstance(raw_block, int | Decimal) and not isinstance(raw_block, bool):
                    block_number = integer(raw_block)
                    if not 1 <= block_number <= 128:
                        raise PlainEDAError(
                            "INVALID_TEXT_BLOCK_NUMBER",
                            "Text requires a native text block number from 1 through 128.",
                        )
                    block_id = EntityId(f"text-block:{block_number}")
                else:
                    block_number = None
                    block_id = EntityId(text(raw_block))
            else:
                # No selector is a source-level request for Cadence's native
                # default presentation. Save/reopen and extraction report the
                # effective owner actually persisted by the native profile.
                block_number = None
                block_id = None
                font_style = None
            identity = (
                EntityId(text(row.require("id")))
                if row.get("id") is not None
                else EntityId(f"text:runtime:{ordinal}")
            )
            result.append(
                cls(
                    identity,
                    index,
                    value,
                    Point(scalar(row, "x"), scalar(row, "y")),
                    scalar(row, "rotation"),
                    mirrored,
                    layer,
                    block_id,
                    text(row.get("justify", "LEFT")),
                    encoding,
                    block_number,
                    font_style,
                )
            )
        if len({item.id for item in result}) != len(result):
            raise PlainEDAError("DUPLICATE_TEXT_ID", "Legacy Text IDs must be unique.")
        return tuple(sorted(result, key=lambda item: item.index))


TEXT_REFERENCE_PREFIX = "text-selector:"


@dataclass(frozen=True)
class TextReference:
    """A source query for every Text occurrence with these complete native facts.

    It describes a set of indistinguishable owners; it does not assign an
    identity to any occurrence. Build-time expansion produces temporary aliases
    only for the current invocation.
    """

    facts: Table

    @classmethod
    def from_document(cls, value: Value) -> TextReference:
        target = table(value)
        if {key for key, _ in target.entries} != {"text"}:
            raise PlainEDAError(
                "INVALID_TEXT_REFERENCE", "A Text target must contain one complete text selector."
            )
        facts = table(target.require("text"))
        if facts.get("id") is not None or facts.get("index") is not None:
            raise PlainEDAError(
                "INVALID_TEXT_REFERENCE",
                "A Text selector contains observed facts, not an id or array index.",
            )
        candidate = table(
            freeze({"schema": "plaineda/footprint-text/1", "texts": (facts,)})
        )
        (parsed,) = Text.read_all(candidate)
        normalized = parsed.source_document()
        if normalized != facts:
            raise PlainEDAError(
                "INVALID_TEXT_REFERENCE", "A Text selector must use canonical numeric references."
            )
        return cls(facts)

    @classmethod
    def for_text(
        cls, item: Text, block_numbers: Mapping[EntityId, int]
    ) -> TextReference:
        selected = item
        if item.font_style is None and item.block is not None:
            number = item.block_number or block_numbers.get(item.block)
            if number is None:
                raise PlainEDAError(
                    "TEXT_BLOCK_NOT_FOUND",
                    "The Text Block number is unavailable for a Text target.",
                )
            selected = replace(item, block_number=number)
        return cls(selected.source_document())

    def document(self) -> Table:
        return table(freeze({"text": self.facts}))

    @property
    def key(self) -> str:
        """Return an internal query token; source files serialize document(), not this token."""
        return TEXT_REFERENCE_PREFIX + canonical_json(self.document())

    @classmethod
    def from_key(cls, value: str) -> TextReference:
        if not value.startswith(TEXT_REFERENCE_PREFIX):
            raise PlainEDAError("INVALID_TEXT_REFERENCE", "Text target token is not recognized.")
        try:
            reference = cls.from_document(read_json(value[len(TEXT_REFERENCE_PREFIX) :]))
        except (TypeError, ValueError) as exc:
            raise PlainEDAError("INVALID_TEXT_REFERENCE", "Malformed Text target token.") from exc
        if reference.key != value:
            raise PlainEDAError("INVALID_TEXT_REFERENCE", "Text target token is not canonical.")
        return reference

    def matches(self, item: Text, block_numbers: Mapping[EntityId, int]) -> bool:
        return self.facts == TextReference.for_text(item, block_numbers).facts


def source_target(value: Value) -> str:
    """Encode structured Text selectors internally while preserving ordinary targets."""
    if isinstance(value, Table):
        return TextReference.from_document(value).key
    target = text(value)
    if target.startswith(TEXT_REFERENCE_PREFIX):
        return TextReference.from_key(target).key
    return target


def target_document(value: str) -> Value:
    """Restore an internal Text selector token to its public structured source form."""
    if value.startswith(TEXT_REFERENCE_PREFIX):
        return TextReference.from_key(value).document()
    return value


def matching_text_ids(
    target: str,
    texts: tuple[Text, ...],
    block_numbers: Mapping[EntityId, int],
) -> tuple[str, ...]:
    """Resolve a complete Text selector to its entire indistinguishable owner set."""
    if not target.startswith(TEXT_REFERENCE_PREFIX):
        return ()
    reference = TextReference.from_key(target)
    matches = tuple(
        item.id.value for item in texts if reference.matches(item, block_numbers)
    )
    if not matches:
        raise PlainEDAError(
            "TEXT_REFERENCE_NOT_FOUND", "A Text selector matches no source Text occurrence."
        )
    return matches


def resolve_text_target_ids(
    target: str,
    texts: tuple[Text, ...],
    block_numbers: Mapping[EntityId, int],
) -> tuple[str, ...]:
    """Return invocation-local owner handles or preserve a non-Text target."""
    matches = matching_text_ids(target, texts, block_numbers)
    return matches if matches else (target,)


def validate_font_style_references(
    texts: tuple[Text, ...], styles: tuple[FontStyle, ...]
) -> None:
    """Reject dangling natural-name references at the source boundary."""
    names = {style.name for style in styles}
    for item in texts:
        if item.font_style is not None and item.font_style not in names:
            raise PlainEDAError(
                "FONT_STYLE_NOT_FOUND",
                "Text references an undeclared Font Style.",
                item.font_style,
            )


def convert_text_units(
    texts: tuple[Text, ...],
    source: Units,
    target: Units,
    *,
    policies: Mapping[tuple[int, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[tuple[Text, ...], tuple[LengthConversion, ...]]:
    """Convert typed text anchor coordinates without changing presentation.

    Policies are keyed by native text index and exact coordinate path. The
    text index is the acquired native owner locator; source identity, content,
    rotation, mirroring, layer, and text-block relationship remain untouched.
    """
    selected_policies = policies or {}
    index_counts = Counter(item.index for item in texts)
    for index, field in sorted(selected_policies):
        if field in {"position.x", "position.y"} and index_counts[index] > 1:
            raise PlainEDAError(
                "AMBIGUOUS_TEXT_QUANTIZATION_OWNER",
                "An owner-specific text quantization policy cannot select one Text "
                "because its legacy index is shared.",
                f"text[index={index}].{field}",
            )
    used_policies: set[tuple[int, str]] = set()
    reports: list[LengthConversion] = []
    converted: list[Text] = []
    for item in texts:
        owner = f"text[index={item.index}]"
        coordinates: dict[str, Decimal] = {}
        for field, value in (("position.x", item.position.x), ("position.y", item.position.y)):
            key = (item.index, field)
            if key in selected_policies:
                used_policies.add(key)
            change = convert_length(
                value,
                source,
                target,
                owner=owner,
                field=field,
                quantization=selected_policies.get(key, default_quantization),
            )
            reports.append(change)
            coordinates[field] = change.emitted
        converted.append(
            replace(
                item,
                position=Point(coordinates["position.x"], coordinates["position.y"]),
            )
        )

    unused = set(selected_policies) - used_policies
    if unused:
        index, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a text coordinate field.",
            f"text[index={index}].{field}",
        )
    return tuple(converted), tuple(reports)


def convert_font_style_units(
    styles: tuple[FontStyle, ...],
    source: Units,
    target: Units,
    *,
    policies: Mapping[tuple[str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[tuple[FontStyle, ...], tuple[LengthConversion, ...]]:
    """Convert the dimensional fields owned by each named Font Style."""
    selected_policies = policies or {}
    used_policies: set[tuple[str, str]] = set()
    reports: list[LengthConversion] = []
    converted: list[FontStyle] = []
    for style in styles:
        owner = f"font_style[name={style.name}]"
        dimensions: dict[str, Decimal] = {}
        for field, value in (
            ("height", style.height),
            ("line_spacing", style.line_spacing),
        ):
            key = (style.name, field)
            if key in selected_policies:
                used_policies.add(key)
            change = convert_length(
                value,
                source,
                target,
                owner=owner,
                field=field,
                quantization=selected_policies.get(key, default_quantization),
            )
            reports.append(change)
            dimensions[field] = change.emitted
        converted.append(
            replace(style, height=dimensions["height"], line_spacing=dimensions["line_spacing"])
        )
    unused = set(selected_policies) - used_policies
    if unused:
        name, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a named Font Style dimension.",
            f"font_style[name={name}].{field}",
        )
    return tuple(converted), tuple(reports)
