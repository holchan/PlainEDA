"""Build standalone text and independently verify persisted presentation."""

from collections import Counter
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.textbytes import octets
from plaineda.core.values import Units, decimal_text
from plaineda.footprint.artwork import Point
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import FontStyle, Text
from plaineda.native.allegro import fontstyles
from plaineda.native.allegro.contacts import (
    angle,
    native_point,
    numeric,
    point,
    related,
)
from plaineda.native.allegro.observation import NativeObject, Observation
from plaineda.native.allegro.skill import ByteString, byte_string, string

TextFact = tuple[bytes, str, str, str, bool, Decimal, Point]


def plan(
    texts: tuple[Text, ...],
    blocks: tuple[TextBlock, ...],
    units: Units,
    keyed_text_ids: frozenset[str] = frozenset(),
    *,
    styles: tuple[FontStyle, ...] = (),
) -> list[str]:
    if keyed_text_ids - {item.id.value for item in texts}:
        raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "Unknown keyed standalone text owner.")
    indices = {block.id: block.index + 1 for block in blocks}
    style_names = {item.name for item in styles}
    lines: list[str] = []
    for item in texts:
        raw = octets(item.value, item.encoding)
        if any(byte in raw for byte in (0, 10, 13)):
            raise PlainEDAError(
                "NATIVE_TEXT_LINE_UNAVAILABLE",
                "Multiline or NUL text is not characterized for exact Allegro reconstruction.",
                item.id.value,
            )
        if raw and not raw.strip():
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "Allegro removes whitespace-only text content; it needs an exact text route.",
                item.id.value,
            )
        if item.font_style is not None:
            if item.font_style not in style_names:
                raise PlainEDAError(
                    "FONT_STYLE_NOT_FOUND",
                    "Text has no authored Font Style definition.",
                    item.id.value,
                )
            selector = "?textStyle " + string(item.font_style)
        else:
            if item.block is None:
                raise PlainEDAError(
                    "INVALID_TEXT_PRESENTATION", "A Text Block reference has no typed owner."
                )
            block = indices.get(item.block)
            if block is None:
                raise PlainEDAError(
                    "TEXT_BLOCK_NOT_FOUND", "Text has no authored block definition."
                )
            selector = "?textBlock " + string(str(block))
        mirrored = "t" if item.mirrored else "nil"
        lines.extend(
            [
                f'(unless (axlLayerGet {string(item.layer)}) (error "TEXT_LAYER_MISSING"))',
                "(setq pedaTextOrientation (make_axlTextOrientation "
                f"{selector} "
                f"?rotation {decimal_text(angle(item.rotation))} ?mirrored {mirrored} "
                f"?justify {string(item.justify.lower())}))",
                f"(setq pedaTextResult (axlDBCreateText {byte_string(raw)} "
                f"{point(item.position, units)} pedaTextOrientation {string(item.layer)} nil))",
                "(unless (and pedaTextResult (equal (length (car pedaTextResult)) 1)) "
                '(error "TEXT_CREATION_FAILED"))',
                "(setq pedaObject (car (car pedaTextResult)))",
            ]
        )
        lines.append(f"(setarray pedaEntities {string(item.id.value)} pedaObject)")
    return lines


def verify(
    texts: tuple[Text, ...],
    blocks: tuple[TextBlock, ...],
    units: Units,
    observed: Observation,
    identified: dict[str, NativeObject] | None = None,
    *,
    styles: tuple[FontStyle, ...] = (),
    keyed_text_ids: frozenset[str] | None = None,
) -> None:
    indices = {block.id: str(block.index + 1) for block in blocks}
    actual = related(observed.object(observed.root).attributes.get("text"), observed)
    if len(actual) != len(texts) or len({item.locator for item in actual}) != len(actual):
        raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "Standalone text membership differs.")

    style_names = {item.name for item in styles}

    def authored(item: Text) -> TextFact:
        if item.font_style is not None:
            if item.font_style not in style_names:
                raise PlainEDAError(
                    "FONT_STYLE_NOT_FOUND",
                    "Text has no authored Font Style definition.",
                    item.id.value,
                )
            selector = "style:" + item.font_style
        else:
            if item.block is None:
                raise PlainEDAError(
                    "INVALID_TEXT_PRESENTATION", "A Text Block reference has no typed owner."
                )
            block = indices.get(item.block)
            if block is None:
                raise PlainEDAError(
                    "TEXT_BLOCK_NOT_FOUND", "Text has no authored block definition."
                )
            selector = "block:" + block
        return (
            octets(item.value, item.encoding),
            selector,
            item.layer,
            item.justify,
            item.mirrored,
            angle(item.rotation),
            item.position,
        )

    has_style_references = any(
        dict(item.attributes.entries).get("textStyle") is not None for item in actual
    )
    owners = (
        fontstyles.read(observed, units)
        if styles or has_style_references
        else ()
    )

    def native(item: NativeObject) -> TextFact:
        fields = item.attributes
        value = fields.get("text")
        raw = (
            value.data
            if isinstance(value, ByteString)
            else (value.encode("utf-8") if isinstance(value, str) else None)
        )
        optional = dict(fields.entries)
        block, style_reference, layer, justify, mirrored = (
            optional.get("textBlock"),
            optional.get("textStyle"),
            optional.get("layer"),
            optional.get("justify"),
            optional.get("isMirrored"),
        )
        if (
            fields.get("objType") != "text"
            or raw is None
            or (block is not None and not isinstance(block, str))
            or not isinstance(layer, str)
            or not isinstance(justify, str)
            or (mirrored is not None and mirrored is not True)
            or fields.get("mirrorType") != ("YES" if mirrored is True else "NO")
        ):
            raise PlainEDAError("NATIVE_TEXT_MISMATCH", "Invalid persisted text presentation.")
        if style_reference is not None:
            selector = "style:" + fontstyles.reference_name(
                style_reference, owners, item.locator
            )
        elif isinstance(block, str):
            selector = "block:" + block
        else:
            raise PlainEDAError("NATIVE_TEXT_MISMATCH", "Text has no effective presentation owner.")
        return (
            raw,
            selector,
            layer,
            justify,
            mirrored is True,
            numeric(fields.get("rotation"), Units("mm", 4)),
            native_point(fields.get("xy"), units),
        )

    if Counter(map(authored, texts)) != Counter(map(native, actual)):
        raise PlainEDAError("NATIVE_TEXT_MISMATCH", "Persisted text presentation differs.")
    if identified is not None:
        actual_by_locator = {item.locator: item for item in actual}
        source_by_id = {item.id.value: item for item in texts}
        required = (
            keyed_text_ids
            if keyed_text_ids is not None
            else frozenset(identity for identity in source_by_id if identity in identified)
        )
        if not required <= source_by_id.keys():
            raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "Unknown standalone text owner key.")
        selected_owners = [
            (identity, identified.get(identity)) for identity in sorted(required)
        ]
        if (
            any(
                item is None or item.locator not in actual_by_locator
                for _, item in selected_owners
            )
            or len({item.locator for _, item in selected_owners if item is not None})
            != len(selected_owners)
        ):
            raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "Standalone text owners differ.")
        for identity, item in selected_owners:
            if item is None:
                raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "Standalone text owner is missing.")
            if authored(source_by_id[identity]) != native(actual_by_locator[item.locator]):
                raise PlainEDAError("NATIVE_TEXT_MISMATCH", "Text presentation changed owner.")
