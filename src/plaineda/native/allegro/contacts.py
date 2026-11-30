"""Construct authored contacts and judge persisted public native state independently."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import (
    CanonicalPath,
    EntityId,
    Units,
    decimal_from_fraction,
    decimal_text,
    number,
)
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import (
    SINGLE_USAGES,
    STANDARD_MASKS,
    CornerFigure,
    DonutFigure,
    Drill,
    FigureDetail,
    NamedFigure,
    Pad,
    PadContext,
    Padstack,
    Pin,
    PlainFigure,
    PolygonFigure,
    pad_slots,
    padstack_registry,
)
from plaineda.footprint.masters import PadMaster
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.numbers import grid
from plaineda.native.allegro.observation import Foreign, NativeObject, NativeValue, Observation
from plaineda.native.allegro.skill import string

DEFAULT_CONTEXT = PadContext(("TOP", "BOTTOM"))
USAGES = {
    "SMD": "Smd",
    "THROUGH": "Through",
    "MECHANICAL": "Mechanical_hole",
    "SURFACE_PIN": "Surface_pin",
    "DIE_PAD": "Die_pad",
    "BOND_FINGER": "Bond_finger",
    "FIDUCIAL": "Fiducial",
    "THROUGH_PIN": "Through_pin",
    "THROUGH_VIA": "Through_via",
    "TOOLING_HOLE": "Tooling_hole",
    "MOUNTING_HOLE": "Mounting_hole",
    "SLOT": "Slot",
    "BBVIA": "Bbvia",
    "MICRO_VIA": "uvia",
}
HOLES = {
    "NONE": "none",
    "CIRCLE_DRILL": "circle_drill",
    "SQUARE_DRILL": "square_drill",
    "OVAL_SLOT": "oval slot",
    "RECTANGLE_SLOT": "rectangle slot",
}


def empty_recipe(recipe: Padstack) -> bool:
    """A placeholder still owns its recipe and pins, despite having no geometry."""
    return (
        recipe.usage in {"THROUGH", "THROUGH_PIN"}
        and not recipe.pads
        and recipe.drill == Drill("NONE", Decimal(0), Decimal(0), "", Point(Decimal(0), Decimal(0)))
        and not any((recipe.fixed, recipe.span_locked, recipe.plural_via))
    )


def coordinate(value: Decimal, units: Units) -> str:
    value = number(value)
    if (Fraction(value) * 10**units.accuracy).denominator != 1:
        raise PlainEDAError("OFF_NATIVE_GRID", "A contact value is outside the selected grid.")
    return decimal_text(value)


def point(value: Point, units: Units) -> str:
    return f"(list {coordinate(value.x, units)} {coordinate(value.y, units)})"


def angle(value: Decimal) -> Decimal:
    coordinate(value, Units("mm", 4))
    return decimal_from_fraction(Fraction(value) % 360)


def unavailable(message: str) -> PlainEDAError:
    return PlainEDAError("NATIVE_CAPABILITY_UNAVAILABLE", message)


def plan(
    padstacks: tuple[Padstack, ...],
    pins: tuple[Pin, ...],
    units: Units,
    context: PadContext = DEFAULT_CONTEXT,
    masters: tuple[PadMaster, ...] = (),
) -> list[str]:
    from plaineda.native.allegro import padstack_xml
    from plaineda.native.allegro.drilling import after_creation
    from plaineda.native.allegro.drilling import plan as manufacturing_plan

    lines = ['(setq pedaPadstacks (makeTable "plaineda_padstacks" nil))']
    for recipe in padstacks:
        # Native names are case-insensitive. Keep them local basenames, not paths.
        if not recipe.name or any(c in recipe.name for c in '\\/:*?"<>|'):
            raise unavailable("A padstack name must be a local native basename.")
        CanonicalPath(recipe.name + ".pad")
        if recipe.usage not in USAGES:
            raise unavailable("The padstack usage is not supported by the runtime profile.")
        drill = recipe.drill
        slots = pad_slots(recipe, context)
        physical = {
            selector
            for selector, category, pad in slots
            if selector in {layer.upper() for layer in context.conductors}
            and category == "REGULAR"
            and pad is not None
        }
        if recipe.usage in SINGLE_USAGES and len(physical) != 1:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "This single-layer padstack route requires one regular conductor pad.",
                recipe.id.value,
            )
        if padstack_xml.required(recipe, context):
            padstack_xml.validate(recipe, units, context)
            lines.extend(
                [
                    f"(setq pedaPadstack (axlLoadPadstack {string(recipe.name)}))",
                    '(unless pedaPadstack (error "PADSTACK_LOAD_FAILED"))',
                    *after_creation(recipe.drill),
                    f"(setarray pedaPadstacks {string(recipe.id.value)} pedaPadstack)",
                    f"(setarray pedaPadstacks {string(recipe.name)} pedaPadstack)",
                ]
            )
            continue
        controls = (
            f"?fixed {'t' if recipe.fixed else 'nil'} "
            f"?spanLockCount {'t' if recipe.span_locked else 'nil'} "
            f"?pluralVia {'t' if recipe.plural_via else 'nil'}"
        )
        if recipe.plural_via and recipe.usage not in {"THROUGH", "THROUGH_PIN", "THROUGH_VIA"}:
            raise unavailable("Plural vias require a through-hole padstack.")
        if drill.kind == "NONE":
            if recipe.usage not in SINGLE_USAGES and not empty_recipe(recipe):
                raise unavailable("A through or mechanical padstack requires a hole.")
            lines.append(
                f"(setq pedaDrill (make_axlPadStackDrill "
                f"?usage {string(USAGES[recipe.usage])} "
                f"{manufacturing_plan(drill, units)} {controls}))"
            )
        else:
            if recipe.usage in SINGLE_USAGES:
                raise unavailable("A drilled padstack requires through or mechanical usage.")
            size = (
                f"?slotSize {point(Point(drill.width, drill.height), units)}"
                if drill.kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}
                else f"?drillDiameter {coordinate(drill.width, units)}"
            )
            lines.append(
                f"(setq pedaDrill (make_axlPadStackDrill ?usage {string(USAGES[recipe.usage])} "
                f"?holeType '{drill.kind} ?plating '{drill.plating} {size} "
                f"?offset {point(drill.offset, units)} "
                f"{manufacturing_plan(drill, units)} {controls}))"
            )
        lines.append("(setq pedaPads nil)")
        if empty_recipe(recipe):
            if not context.conductors:
                raise unavailable("An empty recipe requires a declared conductor context.")
            # S010 requires a NULL constructor record, then derives the empty
            # effective views. It is not an authored conductor pad or a span.
            lines.append(
                "(setq pedaPads (list (make_axlPadStackPad "
                f"?layer {string(context.conductors[0])} ?type 'REGULAR "
                "?figure 'NULL ?figureSize (list 0.0 0.0))))"
            )
        for pad in recipe.pads:
            selector = pad.selector.upper()
            mask = selector in {
                *STANDARD_MASKS,
                *(name.upper() for name in context.masks),
                "BACKDRILL_SOLDERMASK",
            }
            special = {
                "ADJACENT": "adjacent",
                "BACKDRILL_START": "backdrillStart",
                "BACKDRILL_CLEARANCE": "backdrillClearance",
                "BACKDRILL_SOLDERMASK": "backdrillSoldermask",
            }
            native_selector = "'" + special[selector] if selector in special else string(selector)
            native_type = "REGULAR" if mask else pad.category
            # S010's checked constructor requires both circle dimensions even
            # though the general API documentation permits the other to be zero.
            size = Point(pad.width, pad.height)
            figure, extra = "'" + pad.shape, ""
            native_size = point(size, units)
            if isinstance(pad.detail, NamedFigure):
                master = next(
                    (
                        item
                        for item in masters
                        if item.kind == pad.shape
                        and item.name.casefold() == pad.detail.master.casefold()
                    ),
                    None,
                )
                if master is None or master.kind != pad.shape:
                    raise PlainEDAError(
                        "PAD_MASTER_NOT_FOUND",
                        "Missing named pad geometry.",
                        pad.detail.master,
                    )
                figure = string(master.name) if pad.shape == "SHAPE" else "'FLASH"
                extra = f" ?flash {string(master.name)}" if pad.shape == "FLASH" else ""
                native_size = "nil" if pad.shape == "SHAPE" else native_size
                if (
                    pad.shape == "FLASH"
                    and pad.flash is not None
                    and pad.flash.casefold() != master.name.casefold()
                ):
                    raise PlainEDAError(
                        "PAD_FLASH_REFERENCE_CONFLICT",
                        "A FLASH figure's aperture reference must name the same master.",
                        pad.flash,
                    )
            elif pad.flash is not None:
                extra = f" ?flash {string(pad.flash)}"
            if pad.shape == "RECTANGLE" and pad.width == pad.height:
                # S010 rejects equal-sided RECTANGLE input. The documented
                # zero-radius normalization produces RECTANGLE, preserving its
                # native primitive identity instead of substituting SQUARE.
                figure = "'ROUNDED_RECTANGLE"
                extra += " ?radius 0.0 ?corners nil"
            elif isinstance(pad.detail, CornerFigure):
                extra += f" ?radius {coordinate(pad.detail.radius, units)} "
                extra += f"?corners {string('-'.join(pad.detail.corners))}"
            elif isinstance(pad.detail, DonutFigure):
                extra += f" ?inside {coordinate(pad.detail.inside, units)}"
            elif isinstance(pad.detail, PolygonFigure):
                extra += f" ?sides {pad.detail.sides}"
            lines.append(
                f"(setq pedaPads (cons (make_axlPadStackPad ?layer {native_selector} "
                f"?type '{native_type} ?figure {figure}{extra} ?figureSize {native_size} "
                f"?offset {point(pad.offset, units)}) pedaPads))"
            )
        lines.extend(
            [
                # Imported authored definitions may have a drill larger than
                # a regular pad, or a thermal void at the origin. The public
                # nocheck option preserves that intent; typed source validation
                # and independent effective-state comparison still apply.
                f"(setq pedaPadstack (axlDBCreatePadStack {string(recipe.name)} pedaDrill "
                "(reverse pedaPads) t))",
                '(unless pedaPadstack (error "PADSTACK_CREATION_FAILED: %s" '
                f"{string(recipe.name)}))",
                *after_creation(recipe.drill),
                f"(setarray pedaPadstacks {string(recipe.id.value)} pedaPadstack)",
                f"(setarray pedaPadstacks {string(recipe.name)} pedaPadstack)",
            ]
        )
    for pin in pins:
        if pin.mirrored:
            raise unavailable("Mirrored physical pins need their verified native transform.")
        if pin.name:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "A logical pin name needs its own native assignment and readback route.",
                pin.id.value + ".name",
            )
        text = pin.presentation
        if pin.kind == "NUMBERED" or pin.empty_text:
            mirrored = "t" if text.mirrored else "nil"
            lines.extend(
                [
                    f"(setq pedaPinOrientation (make_axlTextOrientation ?textBlock {text.block} "
                    f"?rotation {decimal_text(angle(text.rotation))} ?mirrored {mirrored} "
                    f"?justify {string(text.justify.lower())}))",
                    (
                        f"(setq pedaPinText (make_axlPinText ?number {string(pin.number)} "
                        f"?offset {point(text.offset, units)} ?text pedaPinOrientation))"
                        if pin.kind == "NUMBERED"
                        else "(setq pedaPinText nil)"
                    ),
                ]
            )
        else:
            lines.append("(setq pedaPinText nil)")
        lines.extend(
            [
                f"(setq pedaObject (car (axlDBCreatePin "
                f"(arrayref pedaPadstacks {string(pin.padstack.value)}) "
                f"{point(pin.position, units)} "
                f"pedaPinText {decimal_text(angle(pin.rotation))})))",
                '(unless pedaObject (error "PIN_CREATION_FAILED"))',
                f"(setarray pedaEntities {string(pin.id.value)} pedaObject)",
            ]
        )
        if pin.empty_text:
            position = Point(pin.position.x + text.offset.x, pin.position.y + text.offset.y)
            lines.extend(
                [
                    "(when (axlDBGetAttachedText pedaObject) "
                    '(error "MECHANICAL_TEXT_ALREADY_PRESENT"))',
                    f'(unless (car (axlDBCreateText "" {point(position, units)} '
                    'pedaPinOrientation "PACKAGE GEOMETRY/PIN_NUMBER" pedaObject)) '
                    '(error "MECHANICAL_EMPTY_TEXT_FAILED"))',
                ]
            )
    return lines


def related(value: NativeValue, observed: Observation) -> tuple[NativeObject, ...]:
    if value is None:
        return ()
    if not isinstance(value, tuple) or not all(isinstance(item, Foreign) for item in value):
        raise PlainEDAError("INVALID_NATIVE_RELATION", "Expected a native object relation.")
    return tuple(
        observed.object(item.representation) for item in value if isinstance(item, Foreign)
    )


def numeric(value: NativeValue, units: Units) -> Decimal:
    return grid(value, units)


def native_point(value: NativeValue, units: Units, *, extra_digits: int = 0) -> Point:
    if not isinstance(value, tuple) or len(value) != 2:
        raise PlainEDAError("INVALID_NATIVE_POINT", "Expected a native contact point.")
    return Point(
        grid(value[0], units, extra_digits=extra_digits),
        grid(value[1], units, extra_digits=extra_digits),
    )


def mismatch(condition: bool, location: str) -> None:
    if condition:
        raise PlainEDAError("NATIVE_CONTACT_MISMATCH", "Persisted contact state differs.", location)


def verify_pad_offsets(
    recipe: Padstack,
    expected: dict[tuple[str, str], Pad],
    actual: dict[tuple[str, str], Pad],
    stage: str,
) -> None:
    """Locate a missing named slot or offset drift before recipe comparison."""
    for slot in sorted(expected):
        authored, observed = expected[slot], actual.get(slot)
        if not isinstance(authored.detail, NamedFigure):
            continue
        if observed is not None and authored.offset == observed.offset:
            continue
        selector, category = slot
        observed_offset = (
            "absent (slot missing)"
            if observed is None
            else f"({observed.offset.x}, {observed.offset.y})"
        )
        raise PlainEDAError(
            "NATIVE_CONTACT_MISMATCH",
            (
                f"Named pad {authored.detail.master!r} in recipe {recipe.name!r} "
                f"at {selector}/{category} changed during {stage}: expected offset "
                f"({authored.offset.x}, {authored.offset.y}), observed {observed_offset}."
            ),
            f"{recipe.name}.{selector}.{category}.{stage}",
        )


SPECIAL_NATIVE = {
    "internal": "DEFAULT_INTERNAL",
    "adjacent": "ADJACENT",
    "backdrillStart": "BACKDRILL_START",
    "backdrillClearance": "BACKDRILL_CLEARANCE",
    "backdrillSoldermask": "BACKDRILL_SOLDERMASK",
}


def selector_name(layer: NativeValue) -> str:
    if not isinstance(layer, str):
        raise PlainEDAError(
            "INVALID_NATIVE_PAD_SELECTOR", "A pad layer must be a string or a supported selector."
        )
    if layer in SPECIAL_NATIVE:
        return SPECIAL_NATIVE[layer]
    if layer.startswith(("ETCH/", "PIN/", "RIGID FLEX/")):
        layer = layer.split("/")[1]
    return layer.upper()


def pad_context(observed: Observation) -> PadContext:
    inventory = dict(observed.inventory)
    conductors: tuple[str, ...] = ()
    layers = inventory.get("layers")
    if not isinstance(layers, tuple):
        raise PlainEDAError("NATIVE_PAD_CONTEXT_MISSING", "Conductor inventory is missing.")
    for row in layers:
        if (
            isinstance(row, tuple)
            and len(row) == 3
            and row[0] == "ETCH"
            and isinstance(row[1], tuple)
        ):
            if any(not isinstance(name, str) for name in row[1]):
                raise PlainEDAError("INVALID_NATIVE_PAD_CONTEXT", "Malformed conductor names.")
            conductors = tuple(str(name) for name in row[1])
    if not conductors:
        raise PlainEDAError("NATIVE_PAD_CONTEXT_MISSING", "Conductor inventory is missing.")
    if "user_masks" not in inventory:
        raise PlainEDAError("NATIVE_PAD_CONTEXT_MISSING", "User mask inventory is missing.")
    masks = inventory["user_masks"] or ()
    if not isinstance(masks, tuple) or any(not isinstance(name, str) for name in masks):
        raise PlainEDAError("INVALID_NATIVE_PAD_CONTEXT", "Malformed user mask names.")
    return PadContext(conductors, tuple(str(name) for name in masks))


def decode_pad(
    item: NativeObject,
    units: Units,
    masters: tuple[PadMaster, ...] = (),
    *,
    observed: Observation | None = None,
) -> Pad:
    data = item.attributes
    selector = selector_name(data.get("layer"))
    category = {"ANTI": "ANTIPAD"}.get(str(data.get("type")), str(data.get("type")))
    if (
        selector in STANDARD_MASKS
        or str(data.get("layer")).startswith("PIN/")
        or selector == "BACKDRILL_SOLDERMASK"
    ):
        category = "MASK"
    shape = str(data.get("figureName"))
    raw_flash = dict(data.entries).get("flash", "")
    if raw_flash is None:
        raw_flash = ""
    if not isinstance(raw_flash, str):
        raise PlainEDAError("INVALID_NATIVE_PAD", "Missing pad flash state.", item.locator)
    flash = raw_flash or None
    bounds = data.get("bBox")
    if not isinstance(bounds, tuple) or len(bounds) != 2:
        raise PlainEDAError("INVALID_NATIVE_PAD", "Missing pad bounds.")
    low, high = (native_point(value, units, extra_digits=1) for value in bounds)
    if shape == "OBLONG_X" and high.x - low.x < high.y - low.y:
        from plaineda.native.allegro.primitive_aliases import vertical_oblong

        paths = dict(observed.inventory).get("pad-outline:" + item.locator) if observed else None
        vertical_oblong(
            high.x - low.x,
            high.y - low.y,
            native_point(data.get("offset"), units),
            paths,
            units,
            item.locator,
        )
        shape = "OBLONG_Y"
    detail: FigureDetail = PlainFigure()
    if shape in {"SHAPE", "FLASH"}:
        name = data.get("name")
        master = next(
            (
                item
                for item in masters
                if isinstance(name, str)
                and item.kind == shape
                and item.name.casefold() == name.casefold()
            ),
            None,
        )
        if master is None or master.kind != shape:
            raise PlainEDAError(
                "NATIVE_PAD_MASTER_MISSING",
                "The named pad definition is missing or differs.",
                str(name),
            )
        detail = NamedFigure(master.name)
        if shape == "FLASH" and flash is not None and flash.casefold() != master.name.casefold():
            raise PlainEDAError(
                "NATIVE_PAD_FLASH_REFERENCE_MISMATCH",
                "A FLASH figure and its aperture reference name different masters.",
                item.locator,
            )
        if shape == "FLASH":
            flash = None
    elif shape in {"ROUNDED_RECTANGLE", "CHAMFERED_RECTANGLE"}:
        detail = CornerFigure(
            numeric(data.get("radius"), units), tuple(str(data.get("corners") or "").split("-"))
        )
    elif shape == "DONUT":
        detail = DonutFigure(numeric(data.get("inside"), units))
    elif shape == "N_SIDED_POLY":
        sides = data.get("sides")
        if type(sides) is not int:
            raise PlainEDAError("INVALID_NATIVE_PAD", "Invalid polygon side count.")
        detail = PolygonFigure(sides)
    else:
        mismatch(
            data.get("radius") not in {0, None}
            or data.get("corners") is not None
            or data.get("inside") not in {0, None}
            or data.get("sides") not in {0, None},
            item.locator,
        )
    if not isinstance(detail, CornerFigure):
        mismatch(
            data.get("radius") not in {0, None} or data.get("corners") is not None, item.locator
        )
    if not isinstance(detail, DonutFigure):
        mismatch(data.get("inside") not in {0, None}, item.locator)
    if not isinstance(detail, PolygonFigure):
        mismatch(data.get("sides") not in {0, None}, item.locator)
    return Pad(
        selector,
        category,
        shape,
        Decimal(0) if shape == "SHAPE" else high.x - low.x,
        Decimal(0) if shape == "SHAPE" else high.y - low.y,
        native_point(data.get("offset"), units),
        detail,
        flash,
    )


def verify_recipes(
    recipes: tuple[Padstack, ...],
    units: Units,
    observed: Observation,
    masters: tuple[PadMaster, ...] = (),
    *,
    stage: str = "DRA reopen",
) -> tuple[Normalization, ...]:
    from plaineda.native.allegro.drilling import verify as verify_manufacturing
    from plaineda.native.allegro.pad_outline import verify as verify_outlines

    normalizations = verify_outlines(observed, units, masters)

    root = observed.object(observed.root).attributes
    native_stacks = related(root.get("padstacks"), observed)
    stacks = {str(item.attributes.get("name")).casefold(): item for item in native_stacks}
    mismatch(len(stacks) != len(native_stacks), "padstacks")
    mismatch(set(stacks) != {recipe.name.casefold() for recipe in recipes}, "padstacks")
    queries = dict(observed.inventory).get("pad_queries")
    if recipes and not isinstance(queries, tuple):
        raise PlainEDAError("NATIVE_PAD_QUERIES_MISSING", "Missing effective pad queries.")
    query_pads: dict[str, list[NativeObject]] = {}
    context = pad_context(observed) if recipes else PadContext(())
    if isinstance(queries, tuple):
        for row in queries:
            if (
                not isinstance(row, tuple)
                or len(row) != 2
                or not isinstance(row[0], Foreign)
                or not isinstance(row[1], tuple)
            ):
                raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Invalid effective pad queries.")
            if row[0].representation in query_pads:
                raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Duplicate padstack queries.")
            collected: list[NativeObject] = []
            queried: set[tuple[str, str]] = set()
            for query in row[1]:
                if not isinstance(query, tuple) or len(query) != 3:
                    raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Invalid pad query.")
                key = (selector_name(query[0]), str(query[1]))
                if key in queried:
                    raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Duplicated pad query.")
                queried.add(key)
                if query[2] is not None:
                    if not isinstance(query[2], Foreign):
                        raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Invalid queried pad.")
                    collected.append(observed.object(query[2].representation))
            expected_queries = {
                (selector.upper(), category)
                for selector in (
                    *context.conductors,
                    *STANDARD_MASKS,
                    *context.masks,
                    *SPECIAL_NATIVE.values(),
                )
                for category in ("REGULAR", "ANTI", "THERMAL", "KEEPOUT")
            }
            mismatch(queried != expected_queries, "pad_queries")
            query_pads[row[0].representation] = collected
    for recipe in recipes:
        item = stacks[recipe.name.casefold()]
        fields = item.attributes
        drill = recipe.drill
        mismatch(fields.get("holeType") != HOLES[drill.kind], recipe.id.value)
        mismatch(fields.get("usage") != USAGES[recipe.usage], recipe.id.value)
        mismatch((fields.get("padSuppresion") is not True) != recipe.fixed, recipe.id.value)
        mismatch((fields.get("spanLockCount") != 0) != recipe.span_locked, recipe.id.value)
        mismatch((fields.get("pluralVia") is True) != recipe.plural_via, recipe.id.value)
        mismatch((fields.get("uvia") is True) != (recipe.usage == "MICRO_VIA"), recipe.id.value)
        contact_layers = [
            name
            for name in context.conductors
            if any(
                pad.selector.upper() == name.upper()
                and pad.category == "REGULAR"
                and pad.shape != "NULL"
                for pad in recipe.pads
            )
        ]
        placeholder = empty_recipe(recipe)
        mismatch(not contact_layers and not placeholder, recipe.id.value)
        # The compatibility type is not the authored usage. A drilled
        # Through_pin confined to inner layers is reported as bbvia even
        # while its public usage remains Through_pin.
        full_span = bool(contact_layers) and (contact_layers[0], contact_layers[-1]) == (
            context.conductors[0],
            context.conductors[-1],
        )
        expected_type = (
            "through"
            if placeholder
            else "smd"
            if recipe.usage in SINGLE_USAGES or (drill.kind == "NONE" and len(contact_layers) == 1)
            else "uvia"
            if recipe.usage == "MICRO_VIA"
            else "bbvia"
            if recipe.usage == "BBVIA" or not full_span
            else "through"
        )
        # Deprecated compatibility type can retain a legacy BBVIA cache for a
        # no-hole, single-conductor recipe. Public usage is checked separately;
        # Pad Editor preserves Bbvia usage and derives smd for this same recipe.
        legacy_type = (
            recipe.usage == "BBVIA"
            and drill.kind == "NONE"
            and len(contact_layers) == 1
            and fields.get("type") == "bbvia"
        )
        mismatch(fields.get("type") != expected_type and not legacy_type, recipe.id.value)
        if recipe.usage == "BBVIA" and drill.kind == "NONE":
            mismatch(fields.get("isThrough") is not None, recipe.id.value)
        mismatch(
            fields.get("startEnd")
            != (
                (None, None)
                if placeholder
                else ("ETCH/" + contact_layers[0], "ETCH/" + contact_layers[-1])
            ),
            recipe.id.value,
        )
        if placeholder:
            mismatch(fields.get("isThrough") is not True, recipe.id.value)
            mismatch(fields.get("bBox") != ((0, 0), (0, 0)), recipe.id.value)
        if drill.kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}:
            mismatch(numeric(fields.get("drillSizeWidth"), units) != drill.width, recipe.id.value)
            mismatch(numeric(fields.get("drillSizeHeight"), units) != drill.height, recipe.id.value)
        else:
            mismatch(numeric(fields.get("drillDiameter"), units) != drill.width, recipe.id.value)
        if drill.kind != "NONE":
            mismatch(fields.get("plating") != drill.plating, recipe.id.value)
        verify_manufacturing(drill, fields, units, recipe.id.value)
        mismatch(
            native_point(fields.get("drillOffset"), units) != drill.offset,
            recipe.id.value,
        )
        actual: dict[tuple[str, str], Pad] = {}
        inactive: dict[tuple[str, str], Pad] = {}
        if item.locator not in query_pads:
            raise PlainEDAError("NATIVE_PAD_QUERIES_MISSING", "Missing padstack query observation.")
        pads = {
            pad.locator: pad
            for pad in (*related(fields.get("pads"), observed), *query_pads[item.locator])
        }
        for pad in pads.values():
            decoded = decode_pad(pad, units, masters, observed=observed)
            if decoded.shape == "NULL":
                if decoded.offset != Point(Decimal(0), Decimal(0)):
                    key = (decoded.selector, decoded.category)
                    mismatch(key in inactive and inactive[key] != decoded, recipe.id.value)
                    inactive[key] = decoded
                continue
            key = (decoded.selector, decoded.category)
            mismatch(key in actual and actual[key] != decoded, recipe.id.value)
            actual[key] = decoded
        expected = {
            (selector, category): replace(
                pad,
                selector=selector,
                category=category,
                flash=None
                if pad.shape == "FLASH"
                and isinstance(pad.detail, NamedFigure)
                and pad.flash is not None
                and pad.flash.casefold() == pad.detail.master.casefold()
                else pad.flash,
            )
            for selector, category, pad in pad_slots(recipe, context)
            if pad is not None
        }
        verify_pad_offsets(recipe, expected, actual, stage)
        mismatch(actual != expected, recipe.id.value)
        expected_inactive = {
            (pad.selector.upper(), category): replace(
                pad, selector=pad.selector.upper(), category=category
            )
            for pad in recipe.pads
            if pad.shape == "NULL" and pad.offset != Point(Decimal(0), Decimal(0))
            for category in (
                "MASK" if pad.selector.startswith(("SOLDERMASK_", "PASTEMASK_")) else pad.category,
            )
        }
        mismatch(inactive != expected_inactive, recipe.id.value + ".inactive_pad_offsets")
    mismatch(set(query_pads) != {item.locator for item in native_stacks}, "pad_queries")
    return normalizations


def verify(
    recipes: tuple[Padstack, ...],
    pins: tuple[Pin, ...],
    units: Units,
    observed: Observation,
    identified: dict[str, NativeObject],
    masters: tuple[PadMaster, ...] = (),
    assigned_pins: frozenset[EntityId] = frozenset(),
    *,
    stage: str = "DRA reopen",
) -> tuple[Normalization, ...]:
    for pin in pins:
        if pin.name:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "The native pin number cannot establish a separate logical name.",
                pin.id.value + ".name",
            )
    normalizations = verify_recipes(recipes, units, observed, masters, stage=stage)
    root = observed.object(observed.root).attributes
    native_stacks = related(root.get("padstacks"), observed)
    stacks = {str(item.attributes.get("name")).casefold(): item for item in native_stacks}
    native_pins = related(root.get("pins"), observed)
    mismatch(
        {item.locator for item in native_pins}
        != {identified[pin.id.value].locator for pin in pins},
        "pins",
    )
    text_inventory = dict(observed.inventory).get("pin_text")
    if text_inventory is not None and not isinstance(text_inventory, tuple):
        raise PlainEDAError("NATIVE_PIN_TEXT_MISSING", "Missing pin text observation.")
    attached: dict[str, tuple[NativeObject, ...]] = {}
    for row in text_inventory or ():
        if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], Foreign):
            raise PlainEDAError("INVALID_NATIVE_PIN_TEXT", "Invalid attached text observation.")
        mismatch(row[0].representation in attached, "pin_text")
        attached[row[0].representation] = related(row[1], observed)
    mismatch(set(attached) != {item.locator for item in native_pins}, "pin_text")
    by_id = {
        key: stacks[recipe.name.casefold()] for key, recipe in padstack_registry(recipes).items()
    }
    for pin in pins:
        item = identified[pin.id.value]
        from plaineda.native.allegro.unassigned_connections import verify_pin

        if pin.id not in assigned_pins:
            verify_pin(item, observed)
        data = item.attributes
        mismatch(data.get("objType") != "pin", pin.id.value)
        mismatch(data.get("definition") != Foreign(by_id[pin.padstack.value].locator), pin.id.value)
        mismatch(native_point(data.get("xy"), units) != pin.position, pin.id.value)
        mismatch(numeric(data.get("rotation"), Units("mm", 4)) != angle(pin.rotation), pin.id.value)
        mismatch((data.get("isMirrored") is True) != pin.mirrored, pin.id.value)
        mismatch((data.get("isMech") is True) != (pin.kind == "MECHANICAL"), pin.id.value)
        mismatch(data.get("number") != pin.number, pin.id.value)
        texts = attached.get(item.locator, ())
        mismatch(len(texts) != (1 if pin.kind == "NUMBERED" or pin.empty_text else 0), pin.id.value)
        if texts:
            text = texts[0].attributes
            presentation = pin.presentation
            expected_position = Point(
                pin.position.x + presentation.offset.x, pin.position.y + presentation.offset.y
            )
            mismatch(
                text.get("text") != pin.number or text.get("textBlock") != str(presentation.block),
                pin.id.value,
            )
            mismatch(native_point(text.get("xy"), units) != expected_position, pin.id.value)
            mismatch(
                numeric(text.get("rotation"), Units("mm", 4)) != angle(presentation.rotation),
                pin.id.value,
            )
            mismatch((text.get("isMirrored") is True) != presentation.mirrored, pin.id.value)
            mismatch(text.get("justify") != presentation.justify, pin.id.value)
    return normalizations
