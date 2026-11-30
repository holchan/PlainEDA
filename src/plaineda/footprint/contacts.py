"""Immutable authored pad recipes, physical pins and vias, independent of CAD adapters."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from typing import Any

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, sequence, table, text
from plaineda.core.values import (
    EntityId,
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    decimal_from_fraction,
    number,
)
from plaineda.footprint.artwork import Point
from plaineda.footprint.drilling import Manufacturing
from plaineda.footprint.schema import validate

SINGLE_USAGES = frozenset({"SMD", "SURFACE_PIN", "DIE_PAD", "BOND_FINGER", "FIDUCIAL"})
THROUGH_USAGES = frozenset(
    {"THROUGH", "THROUGH_PIN", "THROUGH_VIA", "MECHANICAL", "TOOLING_HOLE", "MOUNTING_HOLE", "SLOT"}
)
BLIND_USAGES = frozenset({"BBVIA", "MICRO_VIA"})


@dataclass(frozen=True)
class PadstackRef:
    """A native recipe name, or an explicitly authored legacy reference on read."""

    value: str

    def __post_init__(self) -> None:
        if not self.value or any(
            ord(character) < 32 or ord(character) == 127 for character in self.value
        ):
            raise PlainEDAError("INVALID_PADSTACK_REFERENCE", "Use a nonempty padstack name.")


def padstack_identity(name: str) -> EntityId:
    """Private native transport identity; no authored reference uses this derived key."""
    return EntityId("padstack:" + sha256(name.encode()).hexdigest())


def scalar(row: Table, field: str, default: int = 0) -> Decimal:
    value = row.get(field, default)
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise PlainEDAError("INVALID_NUMBER", "An exact numeric value is required.", field)
    return number(value)


def offset(row: Table) -> Point:
    return Point(scalar(row, "offset_x"), scalar(row, "offset_y"))


@dataclass(frozen=True)
class PlainFigure:
    pass


@dataclass(frozen=True)
class CornerFigure:
    radius: Decimal
    corners: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "corners", tuple(sorted(self.corners)))


@dataclass(frozen=True)
class DonutFigure:
    inside: Decimal


@dataclass(frozen=True)
class PolygonFigure:
    sides: int


@dataclass(frozen=True)
class NamedFigure:
    master: str

    def __post_init__(self) -> None:
        value: Any = self.master
        if not isinstance(value, str) or not value or any(ord(char) < 32 for char in value):
            raise PlainEDAError(
                "INVALID_PAD_MASTER_REFERENCE", "Use a named SHAPE or FLASH master."
            )
        object.__setattr__(self, "master", value)


type FigureDetail = PlainFigure | CornerFigure | DonutFigure | PolygonFigure | NamedFigure


def _valid_flash_reference(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and not any(
            ord(character) < 32 or ord(character) == 127 or character in '\\/:*?"<>|'
            for character in value
        )
        and not value.casefold().endswith(".fsm")
    )


@dataclass(frozen=True)
class Pad:
    selector: str
    category: str
    shape: str
    width: Decimal
    height: Decimal
    offset: Point
    detail: FigureDetail = PlainFigure()
    flash: str | None = None

    def document(self) -> Table:
        values: dict[str, object] = {
            "selector": self.selector,
            "category": self.category,
            "shape": self.shape,
            "offset_x": self.offset.x,
            "offset_y": self.offset.y,
        }
        if self.shape in {"CIRCLE", "OCTAGON", "DONUT", "N_SIDED_POLY"}:
            values["diameter"] = self.width
        elif self.shape == "SQUARE":
            values["width"] = self.width
        elif self.shape not in {"NULL", "SHAPE"}:
            values.update(width=self.width, height=self.height)
        if isinstance(self.detail, CornerFigure):
            values.update(radius=self.detail.radius, corners=list(self.detail.corners))
        elif isinstance(self.detail, DonutFigure):
            values["inside"] = self.detail.inside
        elif isinstance(self.detail, PolygonFigure):
            values["sides"] = self.detail.sides
        elif isinstance(self.detail, NamedFigure):
            values["master"] = self.detail.master
        if self.flash is not None:
            values["flash"] = self.flash
        return table(freeze(values))

    def __post_init__(self) -> None:
        supported = {
            "NULL",
            "CIRCLE",
            "SQUARE",
            "RECTANGLE",
            "OCTAGON",
            "OBLONG_X",
            "OBLONG_Y",
            "ROUNDED_RECTANGLE",
            "CHAMFERED_RECTANGLE",
            "DONUT",
            "N_SIDED_POLY",
            "SHAPE",
            "FLASH",
        }
        valid = self.shape in supported
        if self.shape in {"NULL", "SHAPE"}:
            valid = valid and self.width == self.height == 0
        else:
            valid = valid and self.width > 0 and self.height > 0
        if self.shape in {"CIRCLE", "SQUARE", "OCTAGON", "DONUT", "N_SIDED_POLY"}:
            valid = valid and self.width == self.height
        if self.shape == "OBLONG_X":
            valid = valid and self.width >= self.height
        if self.shape == "OBLONG_Y":
            valid = valid and self.height >= self.width
        detail = self.detail
        if self.shape in {"ROUNDED_RECTANGLE", "CHAMFERED_RECTANGLE"}:
            valid = valid and isinstance(detail, CornerFigure)
            if isinstance(detail, CornerFigure):
                valid = valid and (
                    0 < Fraction(detail.radius) <= Fraction(min(self.width, self.height)) / 2
                    and bool(detail.corners)
                    and len(set(detail.corners)) == len(detail.corners)
                    and set(detail.corners) <= {"UR", "UL", "LR", "LL"}
                )
        elif self.shape == "DONUT":
            valid = valid and isinstance(detail, DonutFigure)
            if isinstance(detail, DonutFigure):
                valid = valid and 0 < detail.inside < self.width
        elif self.shape == "N_SIDED_POLY":
            valid = valid and isinstance(detail, PolygonFigure)
            if isinstance(detail, PolygonFigure):
                valid = valid and type(detail.sides) is int and 6 <= detail.sides <= 64
                valid = valid and detail.sides % 2 == 0
        elif self.shape in {"SHAPE", "FLASH"}:
            valid = valid and isinstance(detail, NamedFigure)
        else:
            valid = valid and isinstance(detail, PlainFigure)
        if self.flash is not None:
            valid = valid and _valid_flash_reference(self.flash)
        if not valid:
            raise PlainEDAError("INVALID_PAD_FIGURE", "Figure dimensions or controls disagree.")

    @classmethod
    def read(cls, row: Table) -> Pad:
        shape = text(row.require("shape"))
        circular = shape in {"CIRCLE", "OCTAGON", "DONUT", "N_SIDED_POLY"}
        width = scalar(row, "diameter" if circular else "width")
        height = width if circular or shape == "SQUARE" else scalar(row, "height")
        detail: FigureDetail = PlainFigure()
        if shape in {"ROUNDED_RECTANGLE", "CHAMFERED_RECTANGLE"}:
            detail = CornerFigure(
                scalar(row, "radius"),
                tuple(text(corner) for corner in sequence(row.require("corners"))),
            )
        elif shape == "DONUT":
            detail = DonutFigure(scalar(row, "inside"))
        elif shape == "N_SIDED_POLY":
            sides = row.require("sides")
            if not isinstance(sides, int | Decimal) or isinstance(sides, bool):
                raise PlainEDAError("INVALID_PAD_SIDES", "A polygon needs an integer side count.")
            if sides != int(sides):
                raise PlainEDAError("INVALID_PAD_SIDES", "A polygon needs an integer side count.")
            detail = PolygonFigure(int(sides))
        elif shape in {"SHAPE", "FLASH"}:
            detail = NamedFigure(text(row.require("master")))
        flash_value = row.get("flash")
        if flash_value is not None and not isinstance(flash_value, str):
            raise PlainEDAError("INVALID_PAD_FLASH", "A pad flash reference must be text.")
        return cls(
            text(row.require("selector")),
            text(row.require("category")),
            shape,
            width,
            height,
            offset(row),
            detail,
            flash_value or None,
        )


@dataclass(frozen=True)
class Drill:
    kind: str
    width: Decimal
    height: Decimal
    plating: str
    offset: Point
    manufacturing: Manufacturing = Manufacturing()

    def document(self) -> Table:
        result = self.manufacturing.document(self.kind).with_field("kind", self.kind)
        if self.kind == "NONE":
            return result
        result = result.with_field("plating", self.plating)
        if self.kind == "CIRCLE_DRILL":
            result = result.with_field("diameter", self.width)
        else:
            result = result.with_field("width", self.width)
            if self.kind != "SQUARE_DRILL":
                result = result.with_field("height", self.height)
        if self.offset.x:
            result = result.with_field("offset_x", self.offset.x)
        if self.offset.y:
            result = result.with_field("offset_y", self.offset.y)
        return result


def _pad_category(selector: str, category: str) -> str:
    if (
        selector.upper()
        in {
            "SOLDERMASK_TOP",
            "SOLDERMASK_BOTTOM",
            "PASTEMASK_TOP",
            "PASTEMASK_BOTTOM",
        }
        and category == selector.upper().split("_")[0]
    ):
        return "MASK"
    return category


def pad_slot(selector: str, category: str) -> tuple[str, str]:
    """Identify a recipe slot using its layer selector and standard mask aliases."""
    return selector.casefold(), _pad_category(selector, category)


@dataclass(frozen=True)
class Padstack:
    id: EntityId
    name: str
    usage: str
    drill: Drill
    pads: tuple[Pad, ...]
    fixed: bool = False
    span_locked: bool = False
    plural_via: bool = False

    def __post_init__(self) -> None:
        if self.usage not in SINGLE_USAGES | THROUGH_USAGES | BLIND_USAGES:
            raise PlainEDAError("INVALID_PADSTACK_USAGE", "Unknown padstack usage.")
        if any(
            type(value) is not bool for value in (self.fixed, self.span_locked, self.plural_via)
        ):
            raise PlainEDAError("INVALID_PADSTACK_FLAG", "Padstack controls must be Boolean.")
        if self.plural_via and self.usage not in {"THROUGH", "THROUGH_PIN", "THROUGH_VIA"}:
            raise PlainEDAError("INVALID_PLURAL_VIA", "Plural vias need through contact usage.")
        seen: set[tuple[str, str]] = set()
        for pad in self.pads:
            key = pad_slot(pad.selector, pad.category)
            if key in seen:
                raise PlainEDAError(
                    "DUPLICATE_PAD_SELECTOR",
                    f"Duplicate pad selector/category: {pad.selector}/{pad.category}",
                )
            seen.add(key)

    def document(self, *, compact: bool = True) -> Table:
        values: dict[str, object] = {
            "schema": "plaineda/footprint-padstack/1",
            "name": self.name,
            "usage": self.usage,
        }
        for name in ("fixed", "span_locked", "plural_via"):
            value = getattr(self, name)
            if not compact or value:
                values[name] = value
        result = table(freeze(values)).with_field("drill", self.drill.document())
        return result.with_field(
            "pads",
            tuple(
                pad.document()
                for pad in sorted(self.pads, key=lambda pad: (pad.selector.upper(), pad.category))
            ),
        )

    @classmethod
    def read(cls, document: Table) -> Padstack:
        validate(document)
        drill = table(document.require("drill"))
        kind = text(drill.require("kind"))
        width = scalar(drill, "diameter" if kind == "CIRCLE_DRILL" else "width")
        height = width if kind in {"CIRCLE_DRILL", "SQUARE_DRILL"} else scalar(drill, "height")
        pads: list[Pad] = []
        seen: set[tuple[str, str]] = set()
        for value in sequence(document.require("pads")):
            row = table(value)
            selector, category = text(row.require("selector")), text(row.require("category"))
            key = pad_slot(selector, category)
            if key in seen:
                raise PlainEDAError("DUPLICATE_PAD_SELECTOR", "Duplicate pad selector/category.")
            seen.add(key)
            pads.append(Pad.read(row))
        return cls(
            EntityId(text(document.require("id")))
            if document.get("id") is not None
            else padstack_identity(text(document.require("name"))),
            text(document.require("name")),
            text(document.require("usage")),
            Drill(
                kind,
                width,
                height,
                text(drill.get("plating", "")),
                offset(drill),
                Manufacturing.read(drill, kind),
            ),
            tuple(pads),
            boolean(document, "fixed"),
            boolean(document, "span_locked"),
            boolean(document, "plural_via"),
        )


def padstack_registry(
    recipes: tuple[Padstack, ...], *, documents: tuple[Table, ...] | None = None
) -> dict[str, Padstack]:
    """Resolve only explicit native names and legacy IDs present in the declared recipes."""
    result: dict[str, Padstack] = {}
    if len({recipe.name.casefold() for recipe in recipes}) != len(recipes):
        raise PlainEDAError("DUPLICATE_PADSTACK_NAME", "Padstack names must be unique.")
    if documents is not None and len(documents) != len(recipes):
        raise PlainEDAError("INVALID_PADSTACK_REGISTRY", "Recipe declarations differ.")
    for ordinal, recipe in enumerate(recipes):
        identity = recipe.id.value if documents is None else documents[ordinal].get("id")
        for key in (recipe.name, *((text(identity),) if identity is not None else ())):
            if key in result and result[key] != recipe:
                raise PlainEDAError(
                    "PADSTACK_REFERENCE_CONFLICT", "A padstack reference is ambiguous.", key
                )
            result[key] = recipe
    return result


def pin_padstack(reference: str, registry: Mapping[str, Padstack]) -> Padstack | None:
    """Preserve exact reference precedence before the accepted Pin case fallback."""
    if reference in registry:
        return registry[reference]
    matches = {
        recipe.name: recipe
        for key, recipe in registry.items()
        if key.casefold() == reference.casefold()
    }
    if len(matches) > 1:
        raise PlainEDAError(
            "PADSTACK_REFERENCE_CONFLICT", "A padstack reference is ambiguous.", reference
        )
    return next(iter(matches.values()), None)


def padstack_targets(
    document: Table, recipes: tuple[Padstack, ...], *, bind: bool = False
) -> Table:
    aliases = {recipe.id.value: f"padstacks[name={recipe.name}]" for recipe in recipes}
    if bind:
        aliases = {value: key for key, value in aliases.items()}
    if document.get("assignments") is None:
        return document
    return document.with_field(
        "assignments",
        tuple(
            row.with_field("target", aliases.get(text(target), text(target)))
            if isinstance((target := row.require("target")), str)
            else row
            for raw in sequence(document.require("assignments"))
            for row in (table(raw),)
        ),
    )


def padstack_references(document: Table, recipes: tuple[Padstack, ...]) -> Table:
    """Canonicalize only typed padstack reference fields; never rewrite literal strings."""
    registry = padstack_registry(recipes)

    def name(value: str, *, pin: bool = False) -> str:
        recipe = pin_padstack(value, registry) if pin else registry.get(value)
        return recipe.name if recipe is not None else value

    for collection in ("pins", "vias"):
        if document.get(collection) is not None:
            document = document.with_field(
                collection,
                tuple(
                    row.with_field(
                        "padstack", name(text(row.require("padstack")), pin=collection == "pins")
                    )
                    for raw in sequence(document.require(collection))
                    for row in (table(raw),)
                ),
            )
    preparation = document.get("test_preparation")
    if isinstance(preparation, Table) and isinstance(probes := preparation.get("probes"), Table):
        for field_name in ("padstack", "via"):
            if probes.get(field_name) is not None:
                probes = probes.with_field(field_name, name(text(probes.require(field_name))))
        document = document.with_field("test_preparation", preparation.with_field("probes", probes))
    return document


def boolean(row: Table, name: str) -> bool:
    value = row.get(name, False)
    if not isinstance(value, bool):
        raise PlainEDAError("INVALID_PADSTACK_FLAG", "A Boolean flag is required.", name)
    return value


@dataclass(frozen=True)
class PadContext:
    conductors: tuple[str, ...]
    masks: tuple[str, ...] = ()


SPECIAL_SELECTORS = (
    "DEFAULT_INTERNAL",
    "ADJACENT",
    "BACKDRILL_START",
    "BACKDRILL_CLEARANCE",
    "BACKDRILL_SOLDERMASK",
)
STANDARD_MASKS = (
    "SOLDERMASK_TOP",
    "SOLDERMASK_BOTTOM",
    "PASTEMASK_TOP",
    "PASTEMASK_BOTTOM",
    "FILMMASKTOP",
    "FILMMASKBOTTOM",
    "COVERLAY_TOP",
    "COVERLAY_BOTTOM",
)


def pad_slots(recipe: Padstack, context: PadContext) -> tuple[tuple[str, str, Pad | None], ...]:
    """Resolve recipe defaults and overrides without native handles or hidden recipes.

    A NULL override suppresses its default. An unfilled slot resolves to None.
    Special selectors remain separate from physical-layer views.
    """
    categories = ("REGULAR", "ANTIPAD", "THERMAL", "KEEPOUT")
    seen: set[tuple[str, str]] = set()
    for pad in recipe.pads:
        key = pad_slot(pad.selector, pad.category)
        if key in seen:
            raise PlainEDAError(
                "DUPLICATE_PAD_SELECTOR",
                f"Duplicate pad selector/category: {pad.selector}/{pad.category}",
            )
        seen.add(key)
    authored = {
        (pad.selector.upper(), _pad_category(pad.selector, pad.category)): pad
        for pad in recipe.pads
    }
    positions = [
        index
        for index, name in enumerate(context.conductors)
        if any(
            pad.selector.upper() == name.upper()
            and pad.category == "REGULAR"
            and pad.shape != "NULL"
            for pad in recipe.pads
        )
    ]
    internal: set[str] = (
        {name.upper() for name in context.conductors[min(positions) + 1 : max(positions)]}
        if positions
        else set()
    )
    masks = {name.upper() for name in (*STANDARD_MASKS, *context.masks)}
    result: list[tuple[str, str, Pad | None]] = []
    for selector in (
        *context.conductors,
        "DEFAULT_INTERNAL",
        "ADJACENT",
        "BACKDRILL_START",
        "BACKDRILL_CLEARANCE",
        "BACKDRILL_SOLDERMASK",
        *sorted(masks),
    ):
        selector = selector.upper()
        valid = ("MASK",) if selector in masks else categories
        if selector == "ADJACENT":
            valid = ("KEEPOUT",)
        elif selector == "BACKDRILL_START":
            valid = ("REGULAR", "ANTIPAD")
        elif selector == "BACKDRILL_CLEARANCE":
            valid = ("ANTIPAD", "KEEPOUT")
        elif selector == "BACKDRILL_SOLDERMASK":
            valid = ("MASK",)
        for category in valid:
            pad = authored.get((selector, category))
            if pad is None and selector in internal:
                pad = authored.get(("DEFAULT_INTERNAL", category))
            result.append(
                (selector, category, pad if pad is not None and pad.shape != "NULL" else None)
            )
    allowed = {(selector, category) for selector, category, _ in result}
    for selector, category in authored:
        if (selector, category) not in allowed:
            raise PlainEDAError(
                "PAD_SELECTOR_INVALID",
                "The selector/category does not belong to this technology.",
                selector,
            )
    return tuple(result)


@dataclass(frozen=True)
class PinText:
    block: int
    offset: Point
    rotation: Decimal
    mirrored: bool
    justify: str

    def document(self) -> Table:
        return table(
            freeze(
                {
                    "text_block": self.block,
                    "offset_x": self.offset.x,
                    "offset_y": self.offset.y,
                    "rotation": self.rotation,
                    "mirrored": self.mirrored,
                    "justify": self.justify,
                }
            )
        )


@dataclass(frozen=True)
class Pin:
    id: EntityId
    index: int | None
    kind: str
    number: str
    name: str
    padstack: EntityId | PadstackRef
    position: Point
    rotation: Decimal
    mirrored: bool
    presentation: PinText
    empty_text: bool = False
    presentation_fields: frozenset[str] | None = field(default=None, compare=False, repr=False)
    pose_fields: frozenset[str] = field(default=frozenset(), compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "padstack", PadstackRef(self.padstack.value))
        if self.empty_text and self.kind != "MECHANICAL":
            raise PlainEDAError("INVALID_PIN_TEXT", "Only a mechanical pin can own empty text.")

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    "kind": self.kind,
                    "padstack": self.padstack.value,
                    "x": self.position.x,
                    "y": self.position.y,
                    "rotation": self.rotation,
                    "mirrored": self.mirrored,
                }
            )
        )
        if self.kind == "NUMBERED":
            result = result.with_field("number", self.number).with_field(
                "presentation", self.presentation.document()
            )
            if self.name:
                result = result.with_field("name", self.name)
        elif self.empty_text:
            result = result.with_field("presentation", self.presentation.document())
        return result

    def source_document(self) -> Table:
        """Preserve authored contact fields and omit implicit numbered-pin defaults."""
        from plaineda.core.source_encoding import omit

        result = self.document()
        if self.kind == "NUMBERED":
            if "rotation" not in self.pose_fields:
                result = omit(result, rotation=0)
            if "mirrored" not in self.pose_fields:
                result = omit(result, mirrored=False)
        raw = result.get("presentation")
        if not isinstance(raw, Table):
            return result
        defaults = {
            "text_block": 1,
            "offset_x": 0,
            "offset_y": 0,
            "rotation": 0,
            "mirrored": False,
            "justify": "CENTER",
        }
        approved = {
            key: value
            for key, value in defaults.items()
            if self.presentation_fields is None or key not in self.presentation_fields
        }
        presentation = omit(raw, **approved)
        return result.with_field(
            "presentation", presentation if presentation.entries or self.empty_text else None
        )

    @classmethod
    def read_all(cls, document: Table) -> tuple[Pin, ...]:
        validate(document)
        result: list[Pin] = []
        for value in sequence(document.require("pins")):
            row = table(value)
            presentation = table(row.get("presentation", Table()))
            block = presentation.get("text_block", 1)
            raw_index = row.get("index")
            assert isinstance(block, int | Decimal)
            assert raw_index is None or isinstance(raw_index, int | Decimal)
            mirrored = row.get("mirrored", False)
            text_mirrored = presentation.get("mirrored", False)
            assert isinstance(mirrored, bool) and isinstance(text_mirrored, bool)
            kind = text(row.require("kind"))
            number = text(row.get("number", ""))
            legacy_id = row.get("id")
            identity = (
                EntityId(text(legacy_id))
                if legacy_id is not None
                else EntityId(f"pin:number:{number}")
                if kind == "NUMBERED"
                else EntityId(f"pin:runtime:{id(value):x}")
            )
            if kind == "MECHANICAL" and any(
                row.get(field) is not None for field in ("number", "name")
            ):
                raise PlainEDAError("MECHANICAL_PIN_TEXT", "A mechanical pin has no number text.")
            result.append(
                cls(
                    identity,
                    int(raw_index) if raw_index is not None else None,
                    kind,
                    number,
                    text(row.get("name", "")),
                    PadstackRef(text(row.require("padstack"))),
                    Point(scalar(row, "x"), scalar(row, "y")),
                    scalar(row, "rotation"),
                    mirrored,
                    PinText(
                        int(block),
                        offset(presentation),
                        scalar(presentation, "rotation"),
                        text_mirrored,
                        text(presentation.get("justify", "CENTER")),
                    ),
                    kind == "MECHANICAL" and row.get("presentation") is not None,
                    frozenset(key for key, _ in presentation.entries),
                    frozenset(key for key in ("rotation", "mirrored") if row.get(key) is not None),
                )
            )
        return tuple(result)


@dataclass(frozen=True)
class Via:
    """A placed padstack without a logical pin number or pin-text presentation."""

    id: EntityId
    index: int | None
    padstack: EntityId | PadstackRef
    position: Point
    rotation: Decimal = Decimal(0)
    mirror: str = "NONE"
    net: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "padstack", PadstackRef(self.padstack.value))
        if self.index is not None and (type(self.index) is not int or self.index < 0):
            raise PlainEDAError("INVALID_VIA_INDEX", "Use a nonnegative integer via index.")
        if self.mirror not in {"NONE", "BOTH", "GEOMETRY", "LAYERS"}:
            raise PlainEDAError("INVALID_VIA_MIRROR", "Unknown via mirror mode.")
        if self.net != self.net.upper() or any(ord(char) < 32 for char in self.net):
            raise PlainEDAError("INVALID_NET_NAME", "A via net requires an uppercase name.")
        rotation = number(self.rotation)
        object.__setattr__(
            self, "rotation", number(decimal_from_fraction(Fraction(rotation) % 360))
        )

    def document(self) -> Table:
        values: dict[str, object] = {
            "padstack": self.padstack.value,
            "x": self.position.x,
            "y": self.position.y,
        }
        if self.rotation:
            values["rotation"] = self.rotation
        if self.mirror != "NONE":
            values["mirror"] = self.mirror
        if self.net:
            values["net"] = self.net
        return table(freeze(values))

    @classmethod
    def read_all(cls, document: Table) -> tuple[Via, ...]:
        validate(document)
        result: list[Via] = []
        for raw in sequence(document.get("vias", ())):
            row = table(raw)
            raw_index = row.get("index")
            assert raw_index is None or isinstance(raw_index, int | Decimal)
            raw_identity = row.get("id")
            result.append(
                cls(
                    EntityId(text(raw_identity))
                    if raw_identity is not None
                    else EntityId(f"via:runtime:{id(raw):x}"),
                    int(raw_index) if raw_index is not None else None,
                    PadstackRef(text(row.require("padstack"))),
                    Point(scalar(row, "x"), scalar(row, "y")),
                    scalar(row, "rotation"),
                    text(row.get("mirror", "NONE")),
                    text(row.get("net", "")),
                )
            )
        return tuple(result)


def pin_source_reference(pin: Pin, recipes: tuple[Padstack, ...] = ()) -> str:
    """Return a source selector made only from native Pin facts.

    Numbered Pins have a real native key. Mechanical Pins have no native name,
    so their full observable facts form a selector which callers must resolve
    uniquely before using it as an owner reference.
    """
    if pin.kind == "NUMBERED":
        return f"pin:number:{pin.number}"
    recipe = pin_padstack(pin.padstack.value, padstack_registry(recipes)) if recipes else None
    facts = pin.document()
    if recipe is not None:
        facts = facts.with_field("padstack", recipe.name)
    return "pin:facts:" + canonical_json(facts)


def via_source_reference(via: Via, recipes: tuple[Padstack, ...] = ()) -> str:
    """Return a complete factual Via selector, never a persistent occurrence ID."""
    recipe = padstack_registry(recipes).get(via.padstack.value) if recipes else None
    name = recipe.name if recipe is not None else via.padstack.value
    facts = via.document().with_field("padstack", name)
    return "via:facts:" + canonical_json(facts)


def contact_reference_matches(
    target: str,
    pins: tuple[Pin, ...],
    vias: tuple[Via, ...],
    recipes: tuple[Padstack, ...] = (),
) -> tuple[EntityId, ...]:
    """Resolve a source selector or legacy alias to execution-local owner handles."""
    matches: list[EntityId] = []
    for pin in pins:
        if target in {pin.id.value, pin_source_reference(pin), pin_source_reference(pin, recipes)}:
            matches.append(pin.id)
    for via in vias:
        if target in {via.id.value, via_source_reference(via, recipes)}:
            matches.append(via.id)
    return tuple(matches)


def convert_contact_units(
    padstacks: tuple[Padstack, ...],
    pins: tuple[Pin, ...],
    vias: tuple[Via, ...],
    source: Units,
    target: Units,
    *,
    policies: Mapping[tuple[str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[tuple[Padstack, ...], tuple[Pin, ...], tuple[Via, ...], tuple[LengthConversion, ...]]:
    """Convert typed Footprint contact dimensions and placed coordinates.

    Policies use ``(owner, field path)`` keys. Pad recipes use their authored
    names, numbered pins use their unique native numbers, and mechanical pins
    and vias use their authored indices. Off-grid values still require
    per-field evidence through :func:`convert_length`.
    """
    from plaineda.footprint.drilling import Counterbore, Countersink, DrillSymbol, Tolerance

    selected_policies = policies or {}
    used_policies: set[tuple[str, str]] = set()
    reports: list[LengthConversion] = []

    def converted(
        owner: str,
        path: str,
        value: Decimal,
        quantization: QuantizationPolicy | None,
    ) -> Decimal:
        converted = convert_length(
            value,
            source,
            target,
            owner=owner,
            field=path,
            quantization=quantization,
        )
        reports.append(converted)
        return converted.emitted

    def length(owner: str, path: str, value: Decimal) -> Decimal:
        key = (owner, path)
        if key in selected_policies:
            used_policies.add(key)
        return converted(
            owner,
            path,
            value,
            selected_policies.get(key, default_quantization),
        )

    def point(owner: str, path: str, value: Point) -> Point:
        return Point(
            length(owner, f"{path}.x", value.x),
            length(owner, f"{path}.y", value.y),
        )

    def scalar_length(owner: str, path: str, value: Decimal, aliases: tuple[str, ...]) -> Decimal:
        supplied: list[QuantizationPolicy] = []
        for field in (path, *aliases):
            key = (owner, field)
            if key in selected_policies:
                used_policies.add(key)
                supplied.append(selected_policies[key])
        if any(policy != supplied[0] for policy in supplied[1:]):
            raise PlainEDAError(
                "DUPLICATE_QUANTIZATION_POLICY",
                "Duplicate quantization policy for one physical scalar contact dimension.",
                f"{owner}.{path}",
            )
        return converted(owner, path, value, supplied[0] if supplied else default_quantization)

    def tolerance(owner: str, path: str, value: Tolerance) -> Tolerance:
        return replace(
            value,
            plus=length(owner, f"{path}.plus", value.plus),
            minus=length(owner, f"{path}.minus", value.minus),
        )

    def symbol(owner: str, path: str, value: DrillSymbol) -> DrillSymbol:
        return replace(
            value,
            width=length(owner, f"{path}.width", value.width),
            height=length(owner, f"{path}.height", value.height),
        )

    def manufacturing(owner: str, kind: str, value: Manufacturing) -> Manufacturing:
        actual = value.actual
        if actual is not None:
            if kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}:
                width = length(owner, "drill.actual.width", actual.width)
                height = length(owner, "drill.actual.height", actual.height)
            else:
                width = height = scalar_length(
                    owner,
                    "drill.actual.diameter",
                    actual.width,
                    ("drill.actual.width", "drill.actual.height"),
                )
            actual = replace(
                actual,
                width=width,
                height=height,
                tolerance=tolerance(owner, "drill.actual.tolerance", actual.tolerance),
                tolerance_y=tolerance(owner, "drill.actual.tolerance_y", actual.tolerance_y),
            )
        counter = value.counter
        if isinstance(counter, Counterbore):
            counter = replace(
                counter,
                diameter=length(owner, "drill.counter.diameter", counter.diameter),
                depth=length(owner, "drill.counter.depth", counter.depth),
                tolerance=tolerance(owner, "drill.counter.tolerance", counter.tolerance),
            )
        elif isinstance(counter, Countersink):
            counter = replace(
                counter,
                diameter=length(owner, "drill.counter.diameter", counter.diameter),
                tolerance=tolerance(owner, "drill.counter.tolerance", counter.tolerance),
            )
        backdrill = value.backdrill
        if backdrill is not None:
            backdrill = replace(
                backdrill,
                diameter=length(owner, "drill.backdrill.diameter", backdrill.diameter),
                symbol=symbol(owner, "drill.backdrill.symbol", backdrill.symbol),
            )
        multi = value.multidrill
        if multi is not None:
            multi = replace(
                multi,
                clearance_x=length(owner, "drill.multidrill.clearance_x", multi.clearance_x),
                clearance_y=length(owner, "drill.multidrill.clearance_y", multi.clearance_y),
            )
        return replace(
            value,
            tolerance=tolerance(owner, "drill.tolerance", value.tolerance),
            tolerance_y=tolerance(owner, "drill.tolerance_y", value.tolerance_y),
            actual=actual,
            symbol=symbol(owner, "drill.symbol", value.symbol) if value.symbol else None,
            counter=counter,
            backdrill=backdrill,
            multidrill=multi,
        )

    converted_padstacks: list[Padstack] = []
    scalar_fields = {
        "CIRCLE": ("diameter", ("width", "height")),
        "SQUARE": ("width", ("height",)),
        "OCTAGON": ("diameter", ("width", "height")),
        "DONUT": ("diameter", ("width", "height")),
        "N_SIDED_POLY": ("diameter", ("width", "height")),
    }
    for recipe in padstacks:
        owner = f"padstack[name={recipe.name}]"
        drill = recipe.drill
        if drill.kind in {"CIRCLE_DRILL", "SQUARE_DRILL"}:
            field = "diameter" if drill.kind == "CIRCLE_DRILL" else "width"
            width = height = scalar_length(
                owner,
                f"drill.{field}",
                drill.width,
                ("drill.width", "drill.height") if field == "diameter" else ("drill.height",),
            )
        else:
            width = length(owner, "drill.width", drill.width)
            height = length(owner, "drill.height", drill.height)
        converted_drill = replace(
            drill,
            width=width,
            height=height,
            offset=point(owner, "drill.offset", drill.offset),
            manufacturing=manufacturing(owner, drill.kind, drill.manufacturing),
        )
        converted_pads: list[Pad] = []
        for pad in recipe.pads:
            path = f"pads[{pad.selector}:{pad.category}]"
            detail = pad.detail
            if isinstance(detail, CornerFigure):
                detail = replace(detail, radius=length(owner, f"{path}.radius", detail.radius))
            elif isinstance(detail, DonutFigure):
                detail = replace(detail, inside=length(owner, f"{path}.inside", detail.inside))
            scalar = scalar_fields.get(pad.shape)
            if scalar is not None:
                field, aliases = scalar
                canonical = f"{path}.{field}"
                dimension = scalar_length(
                    owner,
                    canonical,
                    pad.width,
                    tuple(f"{path}.{alias}" for alias in aliases),
                )
                converted_pads.append(
                    replace(
                        pad,
                        width=dimension,
                        height=dimension,
                        offset=point(owner, f"{path}.offset", pad.offset),
                        detail=detail,
                    )
                )
                continue
            converted_pads.append(
                replace(
                    pad,
                    width=length(owner, f"{path}.width", pad.width),
                    height=length(owner, f"{path}.height", pad.height),
                    offset=point(owner, f"{path}.offset", pad.offset),
                    detail=detail,
                )
            )
        converted_padstacks.append(
            replace(recipe, drill=converted_drill, pads=tuple(converted_pads))
        )

    converted_pins: list[Pin] = []
    for pin in pins:
        owner = f"pin[number={pin.number}]" if pin.kind == "NUMBERED" else pin_source_reference(pin)
        converted_pins.append(
            replace(
                pin,
                position=point(owner, "position", pin.position),
                presentation=replace(
                    pin.presentation,
                    offset=point(owner, "presentation.offset", pin.presentation.offset),
                ),
            )
        )

    converted_vias: list[Via] = []
    for via in vias:
        owner = via_source_reference(via, padstacks)
        converted_vias.append(replace(via, position=point(owner, "position", via.position)))

    unused = set(selected_policies) - used_policies
    if unused:
        owner, path = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a dimensional contact field.",
            f"{owner}.{path}",
        )
    return tuple(converted_padstacks), tuple(converted_pins), tuple(converted_vias), tuple(reports)
