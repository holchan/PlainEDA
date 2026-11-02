"""Decode physical pins, attached number presentation and standalone text.

This component returns live shared values and locators for subsequent property
ownership. It does not certify unrelated parameter families or a whole design.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.core.textbytes import content
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import PadstackRef, Pin, PinText
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import FontStyle, Text
from plaineda.native.allegro import fontstyles, metadata, unassigned_connections
from plaineda.native.allegro.contact_reader import Recipes
from plaineda.native.allegro.contacts import angle, native_point, numeric, related, verify
from plaineda.native.allegro.drill_reader import flag, text
from plaineda.native.allegro.identities import entity_identity
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.skill import ByteString
from plaineda.native.allegro.text import verify as verify_text
from plaineda.native.allegro.textblocks import verify as verify_blocks


@dataclass(frozen=True)
class Presentation:
    pins: tuple[Pin, ...]
    texts: tuple[Text, ...]
    blocks: tuple[TextBlock, ...]
    locators: tuple[tuple[EntityId, str], ...]
    font_styles: tuple[FontStyle, ...] = ()


def match_pin_owners(
    expected: tuple[Pin, ...],
    actual: Presentation,
    target_signatures: dict[str, str] | None = None,
) -> tuple[tuple[EntityId, str], ...]:
    """Bind authored pin targets by complete public pin semantics, never DBIDs."""
    expected_groups: dict[str, list[Pin]] = {}
    actual_groups: dict[str, list[Pin]] = {}

    def signature(pin: Pin) -> str:
        return canonical_json(pin.document().without("id", "index"))

    for pin in expected:
        expected_groups.setdefault(signature(pin), []).append(pin)
    for pin in actual.pins:
        actual_groups.setdefault(signature(pin), []).append(pin)
    if set(expected_groups) != set(actual_groups) or any(
        len(expected_groups[key]) != len(actual_groups[key]) for key in expected_groups
    ):
        raise PlainEDAError("NATIVE_PIN_SET_MISMATCH", "Physical pin semantics differ.")

    facts = target_signatures or {}
    actual_locators = dict(actual.locators)
    result: list[tuple[EntityId, str]] = []
    for key, source_group in expected_groups.items():
        observed_group = actual_groups[key]
        if len(source_group) > 1 and len(
            {facts.get(pin.id.value, "") for pin in source_group}
        ) > 1:
            raise PlainEDAError(
                "NATIVE_PIN_MATCH_AMBIGUOUS",
                "Equivalent pins have different external owners and cannot be distinguished.",
                key,
            )
        for source, observed in zip(
            sorted(source_group, key=lambda item: item.id.value),
            sorted(observed_group, key=lambda item: item.id.value),
            strict=True,
        ):
            locator = actual_locators.get(observed.id)
            if locator is None:
                raise PlainEDAError("NATIVE_PIN_SET_MISMATCH", "A pin locator is missing.")
            result.append((source.id, locator))
    if len({identity for identity, _ in result}) != len(expected) or len(
        {locator for _, locator in result}
    ) != len(actual.pins):
        raise PlainEDAError("NATIVE_PIN_SET_MISMATCH", "Pin ownership is not one-to-one.")
    return tuple(result)


def match_text_owners(
    expected: tuple[Text, ...],
    actual: Presentation,
    blocks: tuple[TextBlock, ...],
    target_signatures: dict[str, str] | None = None,
) -> tuple[tuple[EntityId, str], ...]:
    """Bind standalone text targets by presentation facts and native block number."""
    expected_blocks = {block.id: block.index + 1 for block in blocks}
    actual_blocks = {block.id: block.index + 1 for block in actual.blocks}
    expected_groups: dict[str, list[Text]] = {}
    actual_groups: dict[str, list[Text]] = {}

    def signature(value: Text, numbers: dict[EntityId, int]) -> str:
        if value.font_style is not None:
            return canonical_json(value.document().without("id", "index"))
        if value.block is None:
            raise PlainEDAError(
                "NATIVE_TEXT_BLOCK_MISSING", "Text Block owner is not represented.", value.id.value
            )
        number = value.block_number or numbers.get(value.block)
        if number is None:
            raise PlainEDAError("NATIVE_TEXT_BLOCK_MISSING", "Text block number is unobserved.")
        document = value.document().without("id", "index").with_field("text_block", number)
        return canonical_json(document)

    for value in expected:
        expected_groups.setdefault(signature(value, expected_blocks), []).append(value)
    for value in actual.texts:
        actual_groups.setdefault(signature(value, actual_blocks), []).append(value)
    if set(expected_groups) != set(actual_groups) or any(
        len(expected_groups[key]) != len(actual_groups[key]) for key in expected_groups
    ):
        raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "Standalone text semantics differ.")

    facts = target_signatures or {}
    actual_locators = dict(actual.locators)
    result: list[tuple[EntityId, str]] = []
    for key, source_group in expected_groups.items():
        observed_group = actual_groups[key]
        if len(source_group) > 1 and len(
            {facts.get(value.id.value, "") for value in source_group}
        ) > 1:
            raise PlainEDAError(
                "NATIVE_TEXT_MATCH_AMBIGUOUS",
                "Equivalent text owners have different external assignments.",
                key,
            )
        for source, observed in zip(
            sorted(source_group, key=lambda item: item.id.value),
            sorted(observed_group, key=lambda item: item.id.value),
            strict=True,
        ):
            locator = actual_locators.get(observed.id)
            if locator is None:
                raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "A text locator is missing.")
            result.append((source.id, locator))
    if len({identity for identity, _ in result}) != len(expected) or len(
        {locator for _, locator in result}
    ) != len(actual.texts):
        raise PlainEDAError("NATIVE_TEXT_SET_MISMATCH", "Text ownership is not one-to-one.")
    return tuple(result)


def _known(fields: Fields, names: set[str], label: str) -> None:
    if any(name not in names for name, _ in fields.entries):
        raise PlainEDAError(
            "NATIVE_PRESENTATION_FIELD_UNCLASSIFIED", "Unclassified presentation field.", label
        )


def _absent(fields: Fields, names: tuple[str, ...], label: str) -> None:
    if any(fields.get(name) is not None for name in names):
        raise PlainEDAError(
            "NATIVE_PRESENTATION_RELATION_UNAVAILABLE",
            "Presentation has an unmodeled relation.",
            label,
        )


def _block(value: object) -> int:
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.isdecimal()
        or not 1 <= int(value) <= 128
    ):
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_UNAVAILABLE", "Text requires a characterized numeric text block."
        )
    return int(value)


def _identity(artifact: EntityId, kind: str, key: str) -> EntityId:
    return EntityId(f"{kind}:" + str(uuid5(NAMESPACE_URL, f"{artifact.value}/{kind}/{key}")))


def _text_fields(
    item: NativeObject, units: Units, *, allow_empty: bool = False
) -> tuple[str | ByteString, Point, Decimal, bool, str, int | None, Foreign | None, str]:
    fields = item.attributes
    _known(
        fields,
        {
            "objType",
            "readOnly",
            "parent",
            "parentGroups",
            "bBox",
            "prop",
            "text",
            "layer",
            "textBlock",
            "textStyle",
            "rotation",
            "xy",
            "isMirrored",
            "mirrorType",
            "justify",
        },
        item.locator,
    )
    if fields.get("objType") != "text":
        raise PlainEDAError("INVALID_NATIVE_TEXT", "Expected a text object.", item.locator)
    _absent(fields, ("parentGroups",), item.locator)
    mirrored = flag(fields.get("isMirrored"))
    if fields.get("mirrorType") != ("YES" if mirrored else "NO"):
        raise PlainEDAError(
            "NATIVE_TEXT_MIRROR_UNAVAILABLE", "Unmodeled text mirror behavior.", item.locator
        )
    value = fields.get("text")
    if not isinstance(value, str | ByteString):
        raise PlainEDAError(
            "INVALID_NATIVE_TEXT", "A native text string is required.", item.locator
        )
    raw = value.data if isinstance(value, ByteString) else value.encode("utf-8")
    if (not raw and not allow_empty) or any(byte in raw for byte in (13, 10, 0)):
        raise PlainEDAError(
            "NATIVE_TEXT_LINE_UNAVAILABLE",
            "Multiline or empty text needs its own route.",
            item.locator,
        )
    justify = text(fields.get("justify"))
    if justify not in {"LEFT", "CENTER", "RIGHT"}:
        raise PlainEDAError("INVALID_NATIVE_TEXT", "Unclassified text alignment.", item.locator)
    layer = text(fields.get("layer"))
    if len(layer.split("/")) != 2 or not all(layer.split("/")):
        raise PlainEDAError(
            "INVALID_NATIVE_TEXT", "Text needs a class/subclass layer.", item.locator
        )
    available = dict(fields.entries)
    style_reference = available.get("textStyle")
    if style_reference is not None and not isinstance(style_reference, Foreign):
        raise PlainEDAError(
            "NATIVE_TEXT_STYLE_REFERENCE_UNAVAILABLE",
            "Text Style reference is not a live native textStyle owner.",
            item.locator,
        )
    block = None if style_reference is not None else _block(available.get("textBlock"))
    return (
        value,
        native_point(fields.get("xy"), units),
        angle(numeric(fields.get("rotation"), Units("mm", 4))),
        mirrored,
        layer,
        block,
        style_reference,
        justify,
    )


def read(observed: Observation, units: Units, artifact: EntityId, recipes: Recipes) -> Presentation:
    frame = metadata.read(observed)
    block_ids = dict(frame.catalog.text_blocks) if frame else {}
    blocks: list[TextBlock] = []
    for name, fields in observed.parameters:
        if not name.startswith("paramTextBlock:"):
            continue
        native_index = _block(name.split(":", 1)[1])
        _known(
            fields,
            {
                "objType",
                "name",
                "userDefined",
                "width",
                "height",
                "photoWidth",
                "charSpace",
                "lineSpace",
            },
            name,
        )
        if fields.get("objType") != "paramTextBlock" or fields.get("name") != str(native_index):
            raise PlainEDAError("INVALID_NATIVE_TEXT_BLOCK", "Text block identity differs.", name)
        user_defined = fields.get("userDefined")
        if not isinstance(user_defined, str):
            flag(user_defined)
        label = dict(observed.inventory).get("text-block-name:" + name)
        if label is not None and not isinstance(label, str):
            raise PlainEDAError("INVALID_NATIVE_TEXT_BLOCK", "Invalid text block name.", name)
        if isinstance(user_defined, str) and label != user_defined:
            raise PlainEDAError(
                "NATIVE_TEXT_BLOCK_NAME_UNOBSERVED",
                "A named text block needs its public name witness.",
                name,
            )
        identity = block_ids.get(native_index - 1) or EntityId(f"text-block:{native_index}")
        blocks.append(
            TextBlock(
                identity,
                native_index - 1,
                *(
                    numeric(fields.get(field), units)
                    for field in ("width", "height", "photoWidth", "charSpace", "lineSpace")
                ),
                name=label or "",
            )
        )
    blocks.sort(key=lambda item: item.index)
    by_index = {block.index + 1: block.id for block in blocks}
    root = observed.object(observed.root).attributes
    native_pins = related(root.get("pins"), observed)
    native_texts = related(root.get("text"), observed)
    attached: dict[str, tuple[NativeObject, ...]] = {}
    inventory = dict(observed.inventory).get("pin_text")
    if inventory is None and not native_pins and "pin_text" in dict(observed.inventory):
        inventory = ()
    if not isinstance(inventory, tuple):
        raise PlainEDAError("NATIVE_PIN_TEXT_MISSING", "Attached number text inventory is missing.")
    for row in inventory:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or not isinstance(row[0], Foreign)
            or row[0].representation in attached
        ):
            raise PlainEDAError("INVALID_NATIVE_PIN_TEXT", "Malformed attached text inventory.")
        attached[row[0].representation] = related(row[1], observed)
    if set(attached) != {item.locator for item in native_pins}:
        raise PlainEDAError("NATIVE_PIN_TEXT_MISSING", "Attached number text membership differs.")
    recipe_ids = {locator: identity for identity, locator in recipes.locators}
    recipe_names = {recipe.id: recipe.name for recipe in recipes.padstacks}
    pins: list[Pin] = []
    locators: list[tuple[EntityId, str]] = []
    pin_seeds: dict[str, int] = {}
    for item in native_pins:
        fields = item.attributes
        _known(
            fields,
            {
                "objType",
                "readOnly",
                "parent",
                "parentGroups",
                "bBox",
                "prop",
                "bondpad",
                "branch",
                "component",
                "definition",
                "fixedByTestPoint",
                "functionPins",
                "isExploded",
                "isMech",
                "isMirrored",
                "isThrough",
                "mirrorType",
                "name",
                "net",
                "number",
                "pads",
                "relRotation",
                "relxy",
                "rotation",
                "startEnd",
                "testPoint",
                "use",
                "xy",
            },
            item.locator,
        )
        if fields.get("objType") != "pin":
            raise PlainEDAError("INVALID_NATIVE_PIN", "Expected a physical pin.", item.locator)
        _absent(
            fields,
            (
                "parent",
                "parentGroups",
                "bondpad",
                "component",
                "fixedByTestPoint",
                "functionPins",
                "isExploded",
                "testPoint",
                "use",
            ),
            item.locator,
        )
        unassigned_connections.verify_pin(item, observed)
        definition = fields.get("definition")
        if not isinstance(definition, Foreign) or definition.representation not in recipe_ids:
            raise PlainEDAError(
                "NATIVE_PIN_RECIPE_MISSING", "The physical pin has no decoded recipe.", item.locator
            )
        recipe = recipe_ids[definition.representation]
        # Cadence's physical pin name is the padstack basename, not a logical name.
        if text(fields.get("name")).casefold() != recipe_names[recipe].casefold():
            raise PlainEDAError(
                "NATIVE_PIN_NAME_MISMATCH", "Physical pin recipe name differs.", item.locator
            )
        position = native_point(fields.get("xy"), units)
        rotation = angle(numeric(fields.get("rotation"), Units("mm", 4)))
        if (
            native_point(fields.get("relxy"), units) != position
            or angle(numeric(fields.get("relRotation"), Units("mm", 4))) != rotation
        ):
            raise PlainEDAError(
                "NATIVE_PIN_TRANSFORM_MISMATCH", "Standalone pin transforms disagree.", item.locator
            )
        mechanical, mirrored = flag(fields.get("isMech")), flag(fields.get("isMirrored"))
        if fields.get("mirrorType") != ("YES" if mirrored else "NO"):
            raise PlainEDAError(
                "NATIVE_PIN_MIRROR_UNAVAILABLE",
                "Unmodeled physical pin mirror behavior.",
                item.locator,
            )
        number = "" if mechanical else text(fields.get("number"))
        number_texts = attached[item.locator]
        if len(number_texts) not in ((0, 1) if mechanical else (1,)):
            raise PlainEDAError(
                "NATIVE_PIN_TEXT_MISMATCH",
                "Physical pin number presentation differs.",
                item.locator,
            )
        presentation = PinText(1, Point(Decimal(0), Decimal(0)), Decimal(0), False, "CENTER")
        if number_texts:
            (
                value,
                xy,
                text_rotation,
                text_mirrored,
                layer,
                block,
                style_reference,
                justify,
            ) = _text_fields(number_texts[0], units, allow_empty=mechanical)
            if (
                number_texts[0].attributes.get("parent") != Foreign(item.locator)
                or value != number
                or layer != "PACKAGE GEOMETRY/PIN_NUMBER"
                or style_reference is not None
                or block is None
                or block not in by_index
            ):
                raise PlainEDAError(
                    "NATIVE_PIN_TEXT_MISMATCH",
                    "Pin number ownership, layer or block differs.",
                    item.locator,
                )
            presentation = PinText(
                block,
                Point(xy.x - position.x, xy.y - position.y),
                text_rotation,
                text_mirrored,
                justify,
            )
        seed = (
            number
            if not mechanical
            else f"{recipe.value}/{position.x}/{position.y}/{rotation}/{mirrored}"
        )
        ordinal = pin_seeds.get(seed, 0)
        pin_seeds[seed] = ordinal + 1
        identity = (
            EntityId(entity_identity(item))
            if entity_identity(item)
            else _identity(artifact, "pin", f"{seed}/{ordinal}")
        )
        pins.append(
            Pin(
                identity,
                0,
                "MECHANICAL" if mechanical else "NUMBERED",
                number,
                "",
                PadstackRef(recipe_names[recipe]),
                position,
                rotation,
                mirrored,
                presentation,
                mechanical and bool(number_texts),
            )
        )
        locators.append((identity, item.locator))
    pin_order = (
        {identity: index for index, identity in enumerate(frame.catalog.pins)} if frame else {}
    )
    pins.sort(key=lambda item: (pin_order.get(item.id, len(pin_order)), item.number, item.id.value))
    pins = [replace(pin, index=index) for index, pin in enumerate(pins)]
    texts: list[Text] = []
    text_seeds: dict[str, int] = {}
    inventory = dict(observed.inventory).get("text_style_owners")
    style_owners = (
        fontstyles.read(observed, units)
        if inventory is not None
        else ()
    )
    font_style_definitions = tuple(style for style, _ in style_owners)
    for item in native_texts:
        _absent(item.attributes, ("parent",), item.locator)
        value, xy, rotation, mirrored, layer, block, style_reference, justify = _text_fields(
            item, units, allow_empty=True
        )
        font_style = (
            fontstyles.reference_name(style_reference, style_owners, item.locator)
            if style_reference is not None
            else None
        )
        if font_style is None and (block is None or block not in by_index):
            raise PlainEDAError(
                "NATIVE_TEXT_BLOCK_MISSING", "A text block was not observed.", item.locator
            )
        provisional = Text(
            EntityId("text:provisional"),
            0,
            content(value.data)[0] if isinstance(value, ByteString) else value,
            xy,
            rotation,
            mirrored,
            layer,
            by_index[block] if block is not None else None,
            justify,
            "escaped-bytes" if isinstance(value, ByteString) else "utf-8",
            block,
            font_style,
        )
        seed = canonical_json(provisional.document().without("id", "index"))
        ordinal = text_seeds.get(seed, 0)
        text_seeds[seed] = ordinal + 1
        identity = (
            EntityId(entity_identity(item))
            if entity_identity(item)
            else _identity(artifact, "text", f"{seed}/{ordinal}")
        )
        texts.append(replace(provisional, id=identity))
        locators.append((identity, item.locator))
    text_order = (
        {identity: index for index, identity in enumerate(frame.catalog.texts)} if frame else {}
    )
    texts.sort(key=lambda item: (text_order.get(item.id, len(text_order)), item.id.value))
    texts = [replace(item, index=index) for index, item in enumerate(texts)]
    if len({identity for identity, _ in locators}) != len(locators):
        raise PlainEDAError(
            "DUPLICATE_NATIVE_IDENTITY", "Presentation objects have duplicate stable identities."
        )
    identified = {identity.value: observed.object(locator) for identity, locator in locators}
    verify(recipes.padstacks, tuple(pins), units, observed, identified, recipes.masters)
    verify_text(
        tuple(texts),
        tuple(blocks),
        units,
        observed,
        identified,
        styles=font_style_definitions,
        keyed_text_ids=(
            frozenset(identity.value for identity in frame.catalog.texts) if frame else frozenset()
        ),
    )
    verify_blocks(tuple(blocks), units, observed)
    return Presentation(
        tuple(pins), tuple(texts), tuple(blocks), tuple(locators), font_style_definitions
    )
