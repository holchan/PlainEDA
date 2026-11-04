"""Create and read named Allegro Font Styles by their native names."""

from __future__ import annotations

from collections import Counter

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, integer
from plaineda.footprint.text import FontStyle
from plaineda.native.allegro.contacts import coordinate, numeric
from plaineda.native.allegro.drill_reader import flag
from plaineda.native.allegro.observation import Fields, Foreign, NativeValue, Observation
from plaineda.native.allegro.skill import Symbol, literal, string

_STYLE_FIELDS = {
    "name",
    "font",
    "height",
    "lineSpacing",
    "widthScaleFactor",
    "bold",
    "italic",
    "underline",
    "objType",
}


def plan(styles: tuple[FontStyle, ...], units: Units) -> list[str]:
    """Create each style through Cadence's documented named-style API."""
    lines: list[str] = []
    for style in styles:
        arguments = [
            string(style.name),
            string(style.font),
            coordinate(style.height, units),
            coordinate(style.line_spacing, units),
            str(style.width_scale_percent),
        ]
        attributes = tuple(
            Symbol(name)
            for name, enabled in (
                ("bold", style.bold),
                ("italic", style.italic),
                ("underline", style.underline),
            )
            if enabled
        )
        if len(attributes) == 1:
            arguments.append("'" + attributes[0].name)
        elif attributes:
            arguments.append(literal(attributes))
        expression = "(axlDBCreateTextStyle " + " ".join(arguments) + ")"
        lines.extend(
            [
                f"(unless {expression} (error \"FONT_STYLE_CREATION_FAILED\"))",
            ]
        )
    return lines


def read(observed: Observation, units: Units) -> tuple[tuple[FontStyle, str], ...]:
    """Return canonical definitions and their ephemeral, same-open DBID locators."""
    inventory = dict(observed.inventory)
    records = inventory.get("text_style_owners")
    if (
        "text_style_owners" in inventory
        and "text_styles" in inventory
        and records is None
        and inventory["text_styles"] is None
    ):
        # Cadence returns nil for both APIs when the design contains no named
        # Font Styles. That is an observed empty set, distinct from an omitted
        # inventory key or an inconsistent list of names and owners.
        return ()
    if not isinstance(records, tuple):
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_INVENTORY_UNAVAILABLE",
            "Named Font Style ownership was not observed.",
        )
    result: list[tuple[FontStyle, str]] = []
    names: set[str] = set()
    locators: set[str] = set()
    for row in records:
        record = _owner_record(row)
        name, owner, raw_facts = record
        if owner.representation in locators:
            raise PlainEDAError(
                "NATIVE_TEXT_STYLE_OWNER_DUPLICATED",
                "A native Font Style DBID is listed more than once.",
                owner.representation,
            )
        locators.add(owner.representation)
        if name in names:
            raise PlainEDAError(
                "DUPLICATE_FONT_STYLE_NAME", "Native Font Style names are not unique."
            )
        names.add(name)
        values: NativeValue = raw_facts[1:] if raw_facts and raw_facts[0] is None else raw_facts
        fields = Fields.from_native(values)
        unknown = {field for field, _ in fields.entries} - _STYLE_FIELDS
        if unknown:
            raise PlainEDAError(
                "NATIVE_TEXT_STYLE_FIELD_UNCLASSIFIED",
                "Font Style has native characteristics outside the modeled typed route.",
                f"{name}: {', '.join(sorted(unknown))}",
            )
        native_name, font = fields.get("name"), fields.get("font")
        if native_name != name or not isinstance(font, str):
            raise PlainEDAError(
                "NATIVE_TEXT_STYLE_MISMATCH", "Native Font Style name or font is unavailable.", name
            )
        object_type = dict(fields.entries).get("objType")
        if object_type not in (None, "textStyle"):
            raise PlainEDAError(
                "NATIVE_TEXT_STYLE_MISMATCH", "Native owner is not a textStyle.", name
            )
        width_scale = integer(fields.get("widthScaleFactor"))
        style = FontStyle(
            name,
            font,
            numeric(fields.get("height"), units),
            numeric(fields.get("lineSpacing"), units),
            width_scale,
            _attribute(fields, "bold"),
            _attribute(fields, "italic"),
            _attribute(fields, "underline"),
        )
        result.append((style, owner.representation))
    return tuple(sorted(result, key=lambda item: item[0].name.casefold()))


def _owner_record(value: NativeValue) -> tuple[str, Foreign, tuple[NativeValue, ...]]:
    if not isinstance(value, tuple) or len(value) != 3:
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_INVENTORY_INVALID",
            "A native Font Style owner record is malformed.",
        )
    name, owner, characteristics = value
    if not isinstance(name, str) or not isinstance(owner, Foreign):
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_INVENTORY_INVALID",
            "A native Font Style name or live owner locator is malformed.",
        )
    if not isinstance(characteristics, tuple):
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_INVENTORY_INVALID",
            "Native Font Style characteristics are not a field sequence.",
            name,
        )
    return name, owner, characteristics


def _attribute(fields: Fields, name: str) -> bool:
    available = dict(fields.entries)
    return flag(available[name]) if name in available else False


def verify(styles: tuple[FontStyle, ...], units: Units, observed: Observation) -> None:
    actual = tuple(item for item, _ in read(observed, units))
    if Counter(styles) != Counter(actual):
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_MISMATCH",
            "Persisted named Font Style definitions differ from source.",
        )


def reference_name(
    value: NativeValue, owners: tuple[tuple[FontStyle, str], ...], location: str
) -> str:
    """Resolve a live textStyle DBID to the public native Font Style name."""
    if not isinstance(value, Foreign):
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_REFERENCE_UNAVAILABLE",
            "Text does not expose a characterized named Font Style owner.",
            location,
        )
    for style, locator in owners:
        if value.representation == locator:
            return style.name
    raise PlainEDAError(
        "NATIVE_TEXT_STYLE_REFERENCE_UNAVAILABLE",
        "Text references a Font Style absent from the native style inventory.",
        location,
    )
