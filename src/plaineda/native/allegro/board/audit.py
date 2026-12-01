"""Compare broad native records to a freshly constructed semantic replay.

The bounded adapter consumes no arbitrary nonblank state. Differences in any
observed object, parameter or inventory remain explicit unknowns. Native handles,
property-list pointers and documented operational save metadata are not authored
state; property contents themselves are compared independently.
"""

import re
from decimal import Decimal

from plaineda.board.ports import UnknownPersistent
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board import flash
from plaineda.native.allegro.board.parameter_properties import normalize as normalize_parameters
from plaineda.native.allegro.board.void_order import normalize as normalize_voids
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    NativeValue,
    Observation,
)
from plaineda.native.allegro.pad_outline import read as read_outline
from plaineda.native.allegro.skill import ByteString
from plaineda.native.allegro.source_reader import read_units

type Token = str | int | tuple[Token, ...]

SAVE_METADATA = frozenset({"VERSION_ID", "LAST_SAVED_NAME", "EDIT_TIME"})
SESSION_FIELDS = frozenset({"prop", "readOnly", "drcState"})

# Closed policy: unknown collections stay ordered until characterized. These
# native memberships carry no sequence semantics. Multiplicity is never erased.
MEMBERSHIPS = {
    "design": frozenset(
        {
            "nets",
            "xnet",
            "components",
            "compdefs",
            "groups",
            "symbols",
            "symdefs",
            "padstacks",
            "pins",
            "text",
            "ecsets",
            "drcs",
            "diffpair",
            "netGroup",
            "bus",
        }
    ),
    "net": frozenset({"branches", "parentGroups", "pinpair"}),
    "branch": frozenset({"children"}),
    # Recreating one physical occurrence reverses this undirected endpoint
    # pair. Keep both endpoints, multiplicity, owner and every other field.
    "ratsnest": frozenset({"pins"}),
    "group": frozenset({"groupMembers", "parentGroups"}),
    "component": frozenset({"parentGroups"}),
    "compdef": frozenset({"components"}),
    "symdef": frozenset({"instances"}),
    "path": frozenset({"parentGroups"}),
    "shape": frozenset({"voids", "parentGroups"}),
}
INVENTORY_MEMBERSHIPS = frozenset(
    {
        "pad_queries",
        "pin_keepouts",
        "pin_text",
        "board_stackups",
        "board_zone_index",
        "board_schedules",
        "board_class_pairs",
        "board_class_class_region_pairs",
        "board_regions",
        "board_region_class_rules",
        "attachments",
        "property_user",
    }
)


def generated_function_designator(item: NativeObject, observed: Observation) -> bool:
    """Recognize the API-allocated counter of the bounded one-slot device route.

    Deletion/recreation allocates a fresh TF-n designator. Component + G1 slot
    owns this function instead. Other function names, slots and device forms
    are not classified; all pin relations, fields and properties stay exact.
    """
    fields = dict(item.attributes.entries)
    name, parent = fields.get("name"), fields.get("parent")
    if (
        fields.get("objType") != "function"
        or not isinstance(name, str)
        or not re.fullmatch(r"TF-[1-9][0-9]*", name)
        or not isinstance(parent, Foreign)
        or fields.get("slot") != "G1"
        or fields.get("type") != "MODEL"
    ):
        return False
    owner = dict(observed.object(parent.representation).attributes.entries)
    package = owner.get("package")
    return (
        owner.get("objType") == "component"
        and owner.get("class") == "IC"
        and isinstance(package, str)
        and owner.get("deviceType") == package + "_DEVICE"
        and owner.get("functions") == (Foreign(item.locator),)
    )


def _has_flash(observation: Observation) -> bool:
    found = False
    for item in observation.objects:
        attributes = getattr(item, "attributes", None)
        if not isinstance(attributes, Fields):
            raise PlainEDAError(
                "BOARD_NATIVE_ATTRIBUTES_UNCLASSIFIED",
                "Native object attributes are not validated fields.",
                item.locator,
            )
        fields = dict(attributes.entries)
        found |= fields.get("objType") == "symdef" and fields.get("type") in {"FLASH", "SHAPE"}
    return found


def records(observation: Observation) -> dict[str, Token]:
    """Retain every observed semantic value while removing ephemeral locators."""
    observation = normalize_voids(normalize_parameters(observation))
    incidental_flash_paths: frozenset[str] = (
        flash.incidental_library_paths(observation) if _has_flash(observation) else frozenset()
    )
    incidental_save_versions = flash.incidental_save_versions(observation)
    locators = {item.locator: 0 for item in observation.objects}
    measured_paths = pad_paths(observation)
    generated_designators = {
        item.locator
        for item in observation.objects
        if generated_function_designator(item, observation)
    }

    def token(value: NativeValue) -> Token:
        if isinstance(value, Foreign):
            if value.representation in measured_paths:
                return ("measured-pad-path", token(measured_paths[value.representation]))
            if value.representation not in locators:
                raise PlainEDAError(
                    "BOARD_NATIVE_REFERENCE_UNCLASSIFIED",
                    "A native relation points outside the observed object closure.",
                    value.representation,
                )
            return ("object-reference", locators[value.representation])
        if isinstance(value, tuple):
            return ("sequence", *(token(item) for item in value))
        if isinstance(value, ByteString):
            return ("bytes", value.data.hex())
        if value is None:
            return ("none",)
        if isinstance(value, bool):
            return ("boolean", str(value))
        if isinstance(value, Decimal):
            sign, digits, exponent = value.as_tuple()
            if not isinstance(exponent, int):
                return ("decimal", str(value))
            if not any(digits):
                return ("decimal", "0")
            trimmed = list(digits)
            while trimmed and trimmed[-1] == 0:
                trimmed.pop()
                exponent += 1
            while trimmed and trimmed[0] == 0:
                trimmed.pop(0)
            sign_text = "-" if sign else ""
            return ("decimal", f"{sign_text}{''.join(str(d) for d in trimmed)}e{exponent}")
        if isinstance(value, int):
            return ("integer", value)
        return ("text", value)

    def collection(value: NativeValue, unordered: bool = False) -> Token:
        if unordered and isinstance(value, tuple):
            return ("multiset", *sorted((token(item) for item in value), key=repr))
        return token(value)

    def unordered_membership(item: NativeObject, name: str) -> bool:
        kind = item.attributes.get("objType")
        if kind == "line" and name == "startEnd":
            fields = dict(item.attributes.entries)
            parent = fields.get("parent")
            if (
                fields.get("isEtch") is True
                and isinstance(parent, Foreign)
                and not any(
                    fields.get(field) is not None
                    for field in ("taperEndWidth", "taperLength", "filletRadius")
                )
            ):
                owner = dict(observation.object(parent.representation).attributes.entries)
                if (
                    owner.get("objType") == "path"
                    and owner.get("isEtch") is True
                    and owner.get("segments") == (Foreign(item.locator),)
                ):
                    # One uniform straight CLINE has an undirected native segment
                    # endpoint pair. Keep both endpoints and every other field;
                    # authored direction/assertions are independently reconciled.
                    return True
        if (
            kind == "group"
            and dict(item.attributes.entries).get("type") in {"DIFF_PAIR", "BUS"}
            and name == "groupMembers"
        ):
            # Pair polarity and Bus order are authored; NetGroup membership is not.
            return False
        return name in MEMBERSHIPS.get(str(kind), ())

    def object_value(item: NativeObject) -> Token:
        return (
            "object",
            *(
                (name, collection(value, unordered_membership(item, name)))
                for name, value in sorted(item.attributes.entries)
                if name not in SESSION_FIELDS
                and not (name == "name" and item.locator in generated_designators)
            ),
        )

    def properties(item: NativeObject) -> tuple[tuple[str, Token], ...]:
        raw = item.properties
        if raw is None:
            return ()
        if not isinstance(raw, tuple):
            raise PlainEDAError("BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Unclassified properties.")
        result: list[tuple[str, Token]] = []
        names: set[str] = set()
        for pair in raw:
            if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], str):
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Unclassified property record."
                )
            name, value = pair[0], pair[1]
            if name.casefold() in names:
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Duplicate native property assignment."
                )
            names.add(name.casefold())
            kind = dict(item.attributes.entries).get("objType")
            if name == "VERSION_ID" and item.locator in incidental_save_versions:
                continue
            if name == "LIBRARY_PATH" and (
                kind == "padstack"
                or kind == "symdef"
                and item.attributes.get("type") == "PACKAGE"
                or item.locator in incidental_flash_paths
            ):
                # Cadence's incidental load origin is not an external dependency:
                # complete embedded pads/package members are acquired instead.
                # Other owners and every other property remain exact.
                if not isinstance(value, str):
                    raise PlainEDAError(
                        "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                        "Invalid native library-origin locator.",
                    )
                continue
            if not (kind == "design" and name in SAVE_METADATA):
                result.append((name, token(value)))
        return tuple(sorted(result))

    def property_definitions(raw: NativeValue) -> Token:
        if raw is None:
            return ("property-definitions",)
        if not isinstance(raw, tuple):
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Unclassified property dictionary."
            )
        definitions: list[tuple[str, Token]] = []
        names: set[str] = set()
        for row in raw:
            fields = Fields.from_native(row)
            name = fields.get("name")
            if not isinstance(name, str) or name.casefold() in names:
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Duplicate or invalid property name."
                )
            names.add(name.casefold())
            definitions.append((name, tuple((key, token(value)) for key, value in fields.entries)))
        return ("property-definitions", *sorted(definitions))

    # Establish transient comparison slots from complete records and their
    # relation contexts, never DBIDs or acquisition indices. Refinement only
    # separates records; it does not search permutations or assume isomorphism.
    # Unresolved symmetry refuses instead of merging distinct native objects.
    incoming: dict[str, list[Token]] = {}

    def references(raw: NativeValue, context: Token, unordered: bool = False) -> None:
        if isinstance(raw, Foreign) and raw.representation in incoming:
            incoming[raw.representation].append(context)
        elif isinstance(raw, tuple):
            for index, part in enumerate(raw):
                references(part, (context, ("member", token(part)) if unordered else index))

    for _ in range(len(locators) + 1):
        incoming.clear()
        incoming.update((key, []) for key in locators)
        for item in observation.objects:
            kind = str(dict(item.attributes.entries).get("objType"))
            for name, value in item.attributes.entries:
                if name not in SESSION_FIELDS:
                    references(
                        value,
                        ("owner", locators[item.locator], name),
                        unordered_membership(item, name),
                    )
        for name, fields in observation.parameters:
            for field, value in fields.entries:
                references(value, ("parameter", name, field))
        for name, value in observation.inventory:
            # Owner DBIDs in geometry keys must not enter comparison identity.
            key = inventory_key(name, locators)
            references(value, ("inventory", key), name in INVENTORY_MEMBERSHIPS)
        references(observation.selected, ("selected",), True)
        signatures = {
            item.locator: repr(
                (
                    item.locator == observation.root,
                    locators[item.locator],
                    object_value(item),
                    properties(item),
                    tuple(sorted(incoming[item.locator], key=repr)),
                )
            )
            for item in observation.objects
        }
        ranks = {
            signature: index for index, signature in enumerate(sorted(set(signatures.values())))
        }
        refined = {key: ranks[value] for key, value in signatures.items()}
        previous_count = len(set(locators.values()))
        locators = refined
        if len(ranks) == len(locators):
            break
        if len(ranks) == previous_count:
            raise PlainEDAError(
                "BOARD_NATIVE_ORDER_AMBIGUOUS",
                "Native records have indistinguishable relation contexts; "
                "no safe comparison ordering is characterized.",
            )

    # Keep root at slot zero for diagnostics; all remaining slots are derived.
    ordered = sorted(
        observation.objects,
        key=lambda item: (item.locator != observation.root, locators[item.locator]),
    )
    locators = {item.locator: index for index, item in enumerate(ordered)}

    result: dict[str, Token] = {"design-type": observation.design_type}
    for index, item in enumerate(ordered):
        kind = dict(item.attributes.entries).get("objType", "unknown")
        key = f"objects/{index}:{kind}"
        result[key] = object_value(item)
        result.update(
            (f"properties/{index}:{kind}/{name}", value) for name, value in properties(item)
        )
    result.update(
        ("parameters/" + name, tuple((key, token(value)) for key, value in fields.entries))
        for name, fields in observation.parameters
    )
    result.update(
        (
            "inventory/" + inventory_key(name, locators),
            property_definitions(value)
            if name == "property_definitions"
            else collection(
                normalize_class_pair_inventory(value)
                if name in {"board_class_pairs", "board_class_class_region_pairs"}
                else value,
                name in INVENTORY_MEMBERSHIPS,
            ),
        )
        for name, value in observation.inventory
    )
    result["selected"] = collection(observation.selected, True)
    return result


def inventory_key(name: str, locators: dict[str, int]) -> str:
    """Geometry inventories name their observed owner, never a persistent DBID."""
    for prefix in ("board-pad-geometry:", "via-pad-geometry:", "pad-outline:"):
        if name.startswith(prefix):
            owner = name.removeprefix(prefix)
            if owner not in locators:
                raise PlainEDAError(
                    "BOARD_PAD_GEOMETRY_UNCLASSIFIED", "Pad geometry owner is not observed.", name
                )
            return prefix + str(locators[owner])
    return name


def normalize_class_pair_inventory(value: NativeValue) -> NativeValue:
    """Class-Class endpoint order has no native semantics; retain row multiplicity."""
    if not isinstance(value, tuple):
        return value
    result: list[NativeValue] = []
    for row in value:
        if (
            not isinstance(row, tuple)
            or len(row) != 6
            or not isinstance(row[0], str)
            or not isinstance(row[1], str)
        ):
            return value
        first, second = sorted((row[0], row[1]))
        result.append((first, second, *row[2:]))
    return tuple(result)


def pad_paths(observed: Observation) -> dict[str, NativeValue]:
    """Bind transient pad path handles only to their complete independently read geometry."""
    inventory = dict(observed.inventory)
    if len(inventory) != len(observed.inventory):
        raise PlainEDAError("BOARD_PAD_GEOMETRY_UNCLASSIFIED", "Duplicate geometry inventory.")
    result: dict[str, NativeValue] = {}
    pads = tuple(item for item in observed.objects if item.attributes.get("objType") == "pad")
    expected = {"board-pad-geometry:" + pad.locator for pad in pads}
    actual = {name for name in inventory if name.startswith("board-pad-geometry:")}
    if expected != actual:
        raise PlainEDAError("BOARD_PAD_GEOMETRY_UNCLASSIFIED", "Pad geometry membership differs.")
    for pad in pads:
        figures = pad.attributes.get("figure") or ()
        rows = inventory["board-pad-geometry:" + pad.locator] or ()
        if (
            not isinstance(figures, tuple)
            or not isinstance(rows, tuple)
            or len(figures) != len(rows)
        ):
            raise PlainEDAError(
                "BOARD_PAD_GEOMETRY_UNCLASSIFIED", "Pad figure acquisition differs."
            )
        for figure, row in zip(figures, rows, strict=True):
            if (
                not isinstance(figure, Foreign)
                or not isinstance(row, tuple)
                or len(row) != 2
                or row[0] != figure
                or not isinstance(row[1], tuple)
                or len(row[1]) != 2
            ):
                raise PlainEDAError(
                    "BOARD_PAD_GEOMETRY_UNCLASSIFIED", "Pad path acquisition differs."
                )
            # The shared strict decoder validates every measured path segment.
            read_outline(row[1], read_units(observed))
            if figure.representation in result and result[figure.representation] != row[1]:
                raise PlainEDAError(
                    "BOARD_PAD_GEOMETRY_UNCLASSIFIED", "Pad path observations conflict."
                )
            result[figure.representation] = row[1]
    return result


def differences(factory: Observation, observed: Observation) -> tuple[UnknownPersistent, ...]:
    """Fail closed on persistent records the decoded semantic replay cannot reproduce."""
    try:
        if _has_flash(factory) or _has_flash(observed):
            flash.compare(factory, observed)
        expected, actual = (
            records(factory),
            records(observed),
        )
    except PlainEDAError as exc:
        return (
            UnknownPersistent(
                exc.diagnostic.location or "native-observation",
                "unclassified-native-state",
                exc.diagnostic.message,
            ),
        )
    return tuple(
        UnknownPersistent(
            name,
            "property"
            if name.startswith("properties/") or name == "inventory/property_definitions"
            else "attachment"
            if name == "inventory/attachments"
            else name.partition("/")[0],
            "State differs from the independently decoded semantic replay; "
            "the persistent state is not reproduced by the semantic replay.",
        )
        for name in sorted(set(expected) | set(actual))
        if expected.get(name) != actual.get(name)
    )
