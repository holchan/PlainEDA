"""Native support for the independently owned Board property dictionary."""

from decimal import Decimal
from typing import cast

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, number
from plaineda.footprint.properties import Definition as FootprintDefinition
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.properties import definitions_plan as shared_plan
from plaineda.native.allegro.property_values import decode

SUPPORTED_TYPES = frozenset({"INTEGER", "STRING"})
SUPPORTED_OBJECT_SCOPES = frozenset({("symbols",), ("pins",), ("nets",), ("shapes",)})
BUILTIN_NET_PROPERTY_TYPES = {
    "max_via_count": "INTEGER",
    "min_line_width": "DESIGN_UNITS",
    "max_line_width": "DESIGN_UNITS",
}


def supported_declaration(data_type: object, objects: object) -> bool:
    return (data_type in SUPPORTED_TYPES and objects in SUPPORTED_OBJECT_SCOPES) or (
        data_type == "REAL" and objects in {("nets",), ("shapes",), ("symbols",)}
    )


def value_matches(data_type: str, value: object) -> bool:
    """Validate the exact scalar types supported by a Board property owner."""
    if data_type == "STRING":
        return isinstance(value, str)
    if data_type == "INTEGER":
        return isinstance(value, int) and not isinstance(value, bool)
    if data_type == "REAL":
        if not isinstance(value, Decimal):
            return False
        try:
            return number(value) == value
        except PlainEDAError:
            return False
    return False


def _names(value: object, location: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, tuple):
        raise PlainEDAError(
            "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
            "Property name inventory is missing or malformed.",
            location,
        )
    items = cast(tuple[object, ...], value)
    if any(not isinstance(item, str) for item in items):
        raise PlainEDAError(
            "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
            "Property name inventory is missing or malformed.",
            location,
        )
    return tuple(item for item in items if isinstance(item, str))


def plan(definitions: tuple[m.PropertyDefinition, ...]) -> tuple[str, ...]:
    """Create only typed visible dictionaries for characterized Board owner scopes."""
    converted: list[FootprintDefinition] = []
    for definition in definitions:
        if definition.name.casefold() in BUILTIN_NET_PROPERTY_TYPES:
            raise PlainEDAError(
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
                f"{definition.name} is an Allegro built-in Net property, not a user dictionary; "
                "use its characterized semantic owner without redeclaring it.",
                definition.name,
            )
        if (
            not supported_declaration(definition.data_type, definition.objects)
            or definition.hidden
            or definition.units
            or definition.minimum is not None
            or definition.maximum is not None
        ):
            raise PlainEDAError(
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
                "This Allegro profile supports visible STRING/INTEGER declarations for symbols, "
                "physical pins, named nets, and shapes, plus visible, unitless, unbounded scalar "
                "REAL declarations for named nets, static copper shapes, and placed symbols. "
                "REAL assignments are compared exactly after reopen; units and ranges are "
                "unsupported.",
                definition.name,
            )
        converted.append(
            FootprintDefinition(
                definition.name,
                definition.data_type,
                definition.objects,
                definition.hidden,
                definition.units,
                definition.minimum,
                definition.maximum,
            )
        )
    return tuple(shared_plan(tuple(converted)))


def _package_names(board: m.Board) -> frozenset[str]:
    names: set[str] = set()
    for definition in board.footprints:
        document = definition.footprint.section("properties")
        names.update(row.name.casefold() for row in FootprintDefinition.read_all(document))
    return frozenset(names)


def read(observed: Observation, board: m.Board) -> tuple[m.PropertyDefinition, ...]:
    """Read custom design dictionaries without absorbing package or generated owners."""
    inventory = dict(observed.inventory)
    for field in ("property_user", "property_visibility", "property_definitions"):
        if field not in inventory:
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                "Property dictionary inventory is incomplete.",
                field,
            )
    users = _names(inventory.get("property_user"), "property_user")
    visible = _names(inventory.get("property_visibility"), "property_visibility")
    records = inventory["property_definitions"]
    if records is None:
        records = ()
    if not isinstance(records, tuple):
        raise PlainEDAError(
            "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
            "Property dictionary records are missing or malformed.",
        )

    dictionaries: dict[str, Fields] = {}
    for raw in records:
        fields = Fields.from_native(raw)
        name = fields.get("name")
        if not isinstance(name, str) or name.casefold() in dictionaries:
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Duplicate or invalid property name."
            )
        dictionaries[name.casefold()] = fields

    visible_names = {name.casefold() for name in visible}
    package_names = _package_names(board)
    names: set[str] = set()
    result: list[m.PropertyDefinition] = []
    for name in users:
        key = name.casefold()
        if key in names:
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Duplicate user property name."
            )
        names.add(key)
        if key.startswith("plaineda_") or key in package_names:
            continue
        fields = dictionaries.get(key)
        if fields is None:
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                "A user property has no observed dictionary declaration.",
                name,
            )
        allowed = {
            "objType",
            "name",
            "dataType",
            "objects",
            "range",
            "units",
            "readOnly",
            "write",
            "useCount",
        }
        if {field for field, _ in fields.entries} != allowed:
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                "A property declaration has unclassified native fields.",
                name,
            )
        data_type = fields.get("dataType")
        objects = fields.get("objects")
        bounds = fields.get("range")
        units = fields.get("units")
        use_count = fields.get("useCount")
        hidden = key not in visible_names
        if (
            fields.get("objType") not in {"PropDict", "propDict"}
            or not supported_declaration(data_type, objects)
            or fields.get("readOnly") is not True
            or fields.get("write") is not True
            or not (bounds is None or bounds == (None, None))
            or not (units is None or units == "")
            or hidden
            or isinstance(use_count, bool)
            or not isinstance(use_count, int)
            or use_count < 0
        ):
            raise PlainEDAError(
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
                "The observed user dictionary is outside the characterized Board declaration.",
                name,
            )
        result.append(m.PropertyDefinition(name, str(data_type), cast(tuple[str, ...], objects)))
    return tuple(sorted(result, key=lambda item: item.name.casefold()))


def read_assignments(
    raw: NativeValue,
    definitions: tuple[m.PropertyDefinition, ...],
    units: Units,
    target_scope: str,
    location: str,
) -> tuple[m.Property, ...]:
    """Decode assignments only from dictionaries declared for the exact owner class."""
    if raw is None:
        return ()
    if not isinstance(raw, tuple):
        raise PlainEDAError(
            "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Invalid property list.", location
        )
    indexed = {item.name.casefold(): item for item in definitions}
    result: list[m.Property] = []
    seen: set[str] = set()
    for row in raw:
        if not isinstance(row, tuple) or len(row) != 2:
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Invalid property assignment.", location
            )
        raw_name, value = row[0], row[1]
        if not isinstance(raw_name, str):
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Invalid property assignment.", location
            )
        name = raw_name
        key = name.casefold()
        if key in seen:
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Duplicate property assignment.", location
            )
        seen.add(key)
        definition = indexed.get(key)
        if definition is None:
            data_type = BUILTIN_NET_PROPERTY_TYPES.get(key)
            if data_type is None:
                continue
            if data_type == "DESIGN_UNITS":
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                    "MIN_LINE_WIDTH and MAX_LINE_WIDTH must be decoded as typed constraint "
                    "overrides, not generic Net properties.",
                    f"{location}.{name}",
                )
            if target_scope != "nets":
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                    "MAX_VIA_COUNT is characterized only on its native Net owner.",
                    f"{location}.{name}",
                )
            decoded_value = decode(value, data_type, units)
            if not isinstance(decoded_value, int) or isinstance(decoded_value, bool):
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                    "MAX_VIA_COUNT must be an integer on its native Net owner.",
                    f"{location}.{name}",
                )
            result.append(m.Property(name, decoded_value))
            continue
        if definition.objects != (target_scope,):
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                "Property assignment is attached to the wrong native owner.",
                f"{location}.{name}",
            )
        if definition.data_type == "STRING":
            if not isinstance(value, str):
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                    "STRING assignment is not text.",
                    f"{location}.{name}",
                )
            decoded: str | int | Decimal = value
        elif definition.data_type == "INTEGER":
            decoded_value = decode(value, "INTEGER", units)
            if not isinstance(decoded_value, int) or isinstance(decoded_value, bool):
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                    "INTEGER assignment is not integral.",
                    f"{location}.{name}",
                )
            decoded = decoded_value
        elif definition.data_type == "REAL" and definition.objects in {
            ("nets",),
            ("shapes",),
            ("symbols",),
        }:
            decoded_value = decode(value, "REAL", units)
            if not isinstance(decoded_value, Decimal):
                raise PlainEDAError(
                    "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED",
                    "REAL assignment is not an exact decimal scalar.",
                    f"{location}.{name}",
                )
            decoded = decoded_value
        else:
            raise PlainEDAError(
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
                "This property type has no characterized Board assignment route.",
                f"{location}.{name}",
            )
        result.append(m.Property(name, decoded))
    return tuple(sorted(result, key=lambda item: item.name.casefold()))
