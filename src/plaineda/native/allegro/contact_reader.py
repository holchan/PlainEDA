"""Read live primitive recipes, defaults and flags without a canonical backup."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Pad, Padstack, padstack_identity
from plaineda.footprint.masters import PadMaster
from plaineda.native.allegro import drill_reader
from plaineda.native.allegro.contacts import (
    USAGES,
    decode_pad,
    pad_context,
    related,
    verify_recipes,
)
from plaineda.native.allegro.drill_reader import flag, integer, text
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.primitive_aliases import Alias


@dataclass(frozen=True)
class Recipes:
    padstacks: tuple[Padstack, ...]
    locators: tuple[tuple[EntityId, str], ...]
    administrative_properties: tuple[tuple[EntityId, str], ...] = ()
    masters: tuple[PadMaster, ...] = ()
    aliases: tuple[Alias, ...] = ()


def read(
    observed: Observation,
    units: Units,
    artifact: EntityId,
    *,
    masters: tuple[PadMaster, ...] | None = None,
) -> Recipes:
    if masters is None:
        from plaineda.native.allegro import master_reader

        masters = (
            master_reader.read(observed, units, artifact).values
            if dict(observed.object(observed.root).attributes.entries).get("symdefs") is not None
            else ()
        )
    native = related(observed.object(observed.root).attributes.get("padstacks"), observed)
    names: set[str] = set()
    identities: dict[str, EntityId] = {}
    canonical_names: dict[str, str] = {}
    recipes: list[Padstack] = []
    locators: list[tuple[EntityId, str]] = []
    administrative: list[tuple[EntityId, str]] = []
    aliases: set[Alias] = set()
    context = pad_context(observed)
    query_inventory = dict(observed.inventory).get("pad_queries")
    if query_inventory is None and not native and "pad_queries" in dict(observed.inventory):
        query_inventory = ()
    if not isinstance(query_inventory, tuple):
        raise PlainEDAError("NATIVE_PAD_QUERIES_MISSING", "Pad query inventory is missing.")
    query_pads: dict[str, tuple[NativeObject, ...]] = {}
    for row in query_inventory:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or not isinstance(row[0], Foreign)
            or not isinstance(row[1], tuple)
        ):
            raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Malformed recipe query inventory.")
        views: list[NativeObject] = []
        if row[0].representation in query_pads:
            raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Duplicate queried recipe.")
        for query in row[1]:
            if not isinstance(query, tuple) or len(query) != 3:
                raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Malformed pad query.")
            if query[2] is not None:
                if not isinstance(query[2], Foreign):
                    raise PlainEDAError("INVALID_NATIVE_PAD_QUERIES", "Malformed queried pad.")
                views.append(observed.object(query[2].representation))
        query_pads[row[0].representation] = tuple(views)
    if set(query_pads) != {item.locator for item in native}:
        raise PlainEDAError("NATIVE_PAD_QUERIES_MISSING", "Queried recipe membership differs.")
    known = {
        "objType",
        "readOnly",
        "parent",
        "bBox",
        "name",
        "prop",
        "propLibraryPath",
        "definition",
        "derived",
        "isPadRef",
        "pads",
        "usage",
        "type",
        "isThrough",
        "startEnd",
        "padSuppresion",
        "spanLockCount",
        "uvia",
        "pluralVia",
        "keepout",
        "drillSize",
        "drillDiameter",
        "drillSizeWidth",
        "drillSizeHeight",
        "drillToolSize",
        "holeType",
        "plating",
        "drillOffset",
        "drillChar",
        "drillFigureName",
        "drillFigureWidth",
        "drillFigureHeight",
        "drillNonStandard",
        "holeTolerance",
        "holeToleranceY",
        "actualHoleDiameter",
        "actualHoleTolerance",
        "actualSlotWidth",
        "actualSlotHeight",
        "actualSlotHeightTolerance",
        "holeCounterType",
        "holeCounterDiameter",
        "holeCounterDepth",
        "holeCounterAngle",
        "holeCounterTolerance",
        "holeCounterFromBottom",
        "backdrillDiameter",
        "backdrillFigureName",
        "backdrillFigureWidth",
        "backdrillFigureHeight",
        "backdrillFigureChar",
        "multiDrillData",
    }
    for item in native:
        fields = item.attributes
        if any(name not in known for name, _ in fields.entries):
            raise PlainEDAError(
                "NATIVE_PADSTACK_FIELD_UNCLASSIFIED", "Unknown padstack fields.", item.locator
            )
        if (
            fields.get("isPadRef") is not None
            or fields.get("definition") is not None
            or fields.get("derived") is not None
            or fields.get("keepout") is not None
        ):
            raise PlainEDAError(
                "NATIVE_PADSTACK_REFERENCE_UNAVAILABLE",
                "Derived, reference and legacy keepout recipes need their own routes.",
                item.locator,
            )
        name = text(fields.get("name"))
        if name.casefold() in names:
            raise PlainEDAError("DUPLICATE_PADSTACK_NAME", "Duplicate native recipe names.", name)
        names.add(name.casefold())
        identity = identities.get(name.casefold()) or padstack_identity(name)
        if item.properties is not None or fields.get("prop") is not None:
            properties = item.properties
            definitions = dict(observed.inventory).get("property_definitions")
            if (
                not isinstance(properties, tuple)
                or not properties
                or not isinstance(definitions, tuple)
                or not isinstance(fields.get("prop"), Foreign)
            ):
                raise PlainEDAError(
                    "NATIVE_PADSTACK_PROPERTIES_INVALID",
                    "Incomplete padstack property observation.",
                    name,
                )
            dictionaries = [Fields.from_native(value) for value in definitions if value is not None]
            for property in properties:
                if (
                    not isinstance(property, tuple)
                    or len(property) != 2
                    or property[0] != "LIBRARY_PATH"
                    or not isinstance(property[1], str)
                ):
                    raise PlainEDAError(
                        "NATIVE_PADSTACK_PROPERTIES_INVALID",
                        "Unclassified padstack property.",
                        name,
                    )
                matching = [row for row in dictionaries if row.get("name") == "LIBRARY_PATH"]
                definition = matching[0] if len(matching) == 1 else None
                if (
                    definition is None
                    or definition.get("readOnly") is not True
                    or definition.get("write") is not None
                    or definition.get("dataType") != "STRING"
                ):
                    raise PlainEDAError(
                        "NATIVE_PADSTACK_PROPERTIES_INVALID",
                        "Library provenance is not a read-only native property.",
                        name,
                    )
                administrative.append((identity, "LIBRARY_PATH"))
        usage = next((key for key, value in USAGES.items() if value == fields.get("usage")), "")
        if not usage:
            raise PlainEDAError("NATIVE_PADSTACK_USAGE_UNAVAILABLE", "Unclassified usage.", name)
        all_pads = {
            pad.locator: pad
            for pad in (*related(fields.get("pads"), observed), *query_pads[item.locator])
        }
        decoded: dict[tuple[str, str], Pad] = {}
        for pad in all_pads.values():
            value = decode_pad(pad, units, masters, observed=observed)
            native_flash = dict(pad.attributes.entries).get("flash")
            if value.shape == "FLASH" and isinstance(native_flash, str) and native_flash:
                aliases.add(
                    Alias(
                        identity.value,
                        f"pads.{value.selector}.{value.category}.flash",
                        native_flash,
                        "master",
                        "flash-figure-master-aperture",
                    )
                )
            native_shape = str(pad.attributes.get("figureName"))
            if native_shape != value.shape:
                aliases.add(
                    Alias(
                        identity.value,
                        f"pads.{value.selector}.{value.category}.shape",
                        native_shape,
                        value.shape,
                    )
                )
            key = (value.selector, value.category)
            if key in decoded and decoded[key] != value:
                raise PlainEDAError("NATIVE_PAD_VIEWS_DISAGREE", "Pad views disagree.", name)
            decoded[key] = value
        pads: list[Pad] = []
        span = fields.get("startEnd")
        if span == (None, None):
            # A complete effective-pad and drill comparison below proves that
            # this is an empty recipe, rather than accepting a missing span.
            internal_names: set[str] = set()
        elif (
            not isinstance(span, tuple)
            or len(span) != 2
            or not all(isinstance(value, str) for value in span)
        ):
            raise PlainEDAError(
                "INVALID_NATIVE_PAD_SPAN", "A conductive start/end pair is required.", name
            )
        else:
            conductor_names = tuple(value.upper() for value in context.conductors)
            ends = tuple(str(value).split("/")[-1].upper() for value in span)
            if any(value not in conductor_names for value in ends):
                raise PlainEDAError(
                    "INVALID_NATIVE_PAD_SPAN", "The pad span refers to missing conductors.", name
                )
            first, last = (conductor_names.index(value) for value in ends)
            internal_names = set(conductor_names[first + 1 : last])
        for key, value in decoded.items():
            default = decoded.get(("DEFAULT_INTERNAL", value.category))
            internal_layer = key[0] in internal_names
            if (
                internal_layer
                and default is not None
                and replace(default, selector=value.selector) == value
            ):
                continue
            if (
                value.shape == "NULL"
                and not (internal_layer and default is not None and default.shape != "NULL")
                and value.offset == Point(Decimal(0), Decimal(0))
            ):
                continue
            category = (
                value.selector.split("_")[0]
                if value.selector.startswith(("SOLDERMASK_", "PASTEMASK_"))
                else value.category
            )
            pads.append(replace(value, category=category))
        recipe = Padstack(
            identity,
            canonical_names.get(name.casefold(), name),
            usage,
            drill_reader.read(fields, units, identity.value),
            tuple(sorted(pads, key=lambda pad: (pad.selector, pad.category))),
            not flag(fields.get("padSuppresion")),
            integer(fields.get("spanLockCount")) != 0,
            flag(fields.get("pluralVia")),
        )
        if (
            recipe.usage == "BBVIA"
            and recipe.drill.kind == "NONE"
            and fields.get("type") == "bbvia"
            and len(
                {
                    pad.selector.upper()
                    for pad in recipe.pads
                    if pad.category == "REGULAR" and pad.shape != "NULL"
                }
            )
            == 1
        ):
            aliases.add(
                Alias(
                    identity.value,
                    "native.compatibility_type",
                    "bbvia",
                    "smd",
                    "no-hole-single-conductor-compatibility-type",
                )
            )
        recipes.append(recipe)
        locators.append((identity, item.locator))
    recipes.sort(key=lambda recipe: recipe.name.casefold())
    verify_recipes(tuple(recipes), units, observed, masters)
    return Recipes(
        tuple(recipes),
        tuple(locators),
        tuple(administrative),
        masters,
        tuple(sorted(aliases, key=lambda item: (item.target, item.field))),
    )
