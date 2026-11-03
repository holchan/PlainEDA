"""Research-only source conversion checks for the observed Allegro DRA dictionary layout.

This module is an opt-in engineering probe. The application and public extraction routes do not
import it. Structural traversal remains in ``dra_property_dictionary_probe``; this module only
converts explicit native observations through the existing typed Footprint property model.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.values import number
from plaineda.footprint.properties import Definition
from plaineda.native.allegro.observation import Fields, NativeValue, Observation

_NATIVE_FIELDS = frozenset(
    {"dataType", "name", "objType", "objects", "range", "readOnly", "units", "useCount", "write"}
)


@dataclass(frozen=True)
class ObservedDefinition:
    """Typed authored definition plus native operational fields kept outside TOML."""

    definition: Definition
    object_type: str
    read_only: bool
    writable: bool
    use_count: int


def _required_text(value: NativeValue, field: str, name: str) -> str:
    if not isinstance(value, str):
        raise PlainEDAError(
            "NATIVE_PROPERTY_FIELD_INVALID", f"Native property field {field!r} is not text.", name
        )
    return value


def _required_flag(value: NativeValue, field: str, name: str) -> bool:
    if not isinstance(value, bool):
        raise PlainEDAError(
            "NATIVE_PROPERTY_FIELD_INVALID",
            f"Native property field {field!r} is not Boolean.",
            name,
        )
    return value


def _range(value: NativeValue, name: str) -> tuple[Decimal | None, Decimal | None]:
    if value is None or value == (None, None):
        return None, None
    if not isinstance(value, tuple) or len(value) != 2:
        raise PlainEDAError(
            "NATIVE_PROPERTY_FIELD_INVALID", "Native property range is not a two-value range.", name
        )
    result: list[Decimal | None] = []
    for endpoint in value:
        if endpoint is None:
            result.append(None)
        elif isinstance(endpoint, int | Decimal) and not isinstance(endpoint, bool):
            result.append(number(endpoint))
        else:
            raise PlainEDAError(
                "NATIVE_PROPERTY_FIELD_INVALID", "Native property range endpoint is invalid.", name
            )
    return result[0], result[1]


def definitions_from_observation(
    observation: Observation, discovered_names: tuple[str, ...]
) -> tuple[ObservedDefinition, ...]:
    """Require every structurally discovered name to be natively queryable and representable.

    ``discovered_names`` must come from the separate binary reader. Visible user names are checked
    against that set so an extra visible user definition cannot be silently omitted. The native
    observer may also return unrelated Allegro/predefined dictionary entries; only the binary-
    discovered user-entry rows are converted. Unrecognized fields on those selected rows fail
    closed rather than being dropped from TOML by inference.
    """
    if not discovered_names or len({name.casefold() for name in discovered_names}) != len(
        discovered_names
    ):
        raise PlainEDAError(
            "NATIVE_PROPERTY_DISCOVERY_MISMATCH",
            "Discovered property names are empty or duplicated.",
        )

    inventory = dict(observation.inventory)
    records = inventory.get("property_definitions")
    visible = inventory.get("property_visibility")
    user_names = inventory.get("property_user")
    if not isinstance(records, tuple) or not isinstance(visible, tuple) or not isinstance(
        user_names, tuple
    ):
        raise PlainEDAError(
            "NATIVE_PROPERTY_INVENTORY_MISSING", "Native property-name inventories are incomplete."
        )
    if any(not isinstance(name, str) for name in (*visible, *user_names)):
        raise PlainEDAError(
            "NATIVE_PROPERTY_INVENTORY_MISSING", "Native property names must all be text."
        )
    visible_names_raw = cast(tuple[str, ...], visible)
    user_names_raw = cast(tuple[str, ...], user_names)

    expected = {name.casefold(): name for name in discovered_names}
    if any(name.casefold() not in expected for name in user_names_raw):
        extra = next(name for name in user_names_raw if name.casefold() not in expected)
        raise PlainEDAError(
            "NATIVE_PROPERTY_DISCOVERY_MISMATCH",
            "A visible user definition is not present in the binary-discovered name set.",
            extra,
        )

    native: dict[str, Fields] = {}
    for row in records:
        fields = Fields.from_native(row)
        name = _required_text(fields.get("name"), "name", "")
        key = name.casefold()
        if key in native:
            raise PlainEDAError(
                "NATIVE_PROPERTY_DICTIONARY_DUPLICATE",
                "Native property definition is duplicated.",
                name,
            )
        native[key] = fields

    missing_native = set(expected) - set(native)
    if missing_native:
        raise PlainEDAError(
            "NATIVE_PROPERTY_DISCOVERY_MISMATCH",
            "One or more binary-discovered definitions could not be queried natively.",
            f"missing={sorted(missing_native)}",
        )

    selected = {key: native[key] for key in expected}
    for key, fields in selected.items():
        name = expected[key]
        field_names = {field for field, _ in fields.entries}
        if frozenset(field_names) != _NATIVE_FIELDS:
            unknown = sorted(field_names - _NATIVE_FIELDS)
            missing = sorted(_NATIVE_FIELDS - field_names)
            detail = f"unknown={unknown}, missing={missing}"
            raise PlainEDAError(
                "NATIVE_PROPERTY_FIELD_UNCLASSIFIED",
                "Native dictionary fields cannot be represented without loss.",
                f"{name}: {detail}",
            )

    visible_names = {name.casefold() for name in visible_names_raw}
    result: list[ObservedDefinition] = []
    for key, original_name in expected.items():
        fields = selected[key]
        name = _required_text(fields.get("name"), "name", original_name)
        if name != original_name:
            raise PlainEDAError(
                "NATIVE_PROPERTY_DISCOVERY_MISMATCH",
                "Native lookup returned a different name than the binary record.",
                original_name,
            )
        data_type = _required_text(fields.get("dataType"), "dataType", name)
        raw_objects = fields.get("objects")
        if not isinstance(raw_objects, tuple) or not raw_objects or any(
            not isinstance(item, str) for item in raw_objects
        ):
            raise PlainEDAError(
                "NATIVE_PROPERTY_FIELD_INVALID", "Native object classes are invalid.", name
            )
        objects = cast(tuple[str, ...], raw_objects)
        units = fields.get("units")
        if units is not None and not isinstance(units, str):
            raise PlainEDAError(
                "NATIVE_PROPERTY_FIELD_INVALID", "Native property units are invalid.", name
            )
        minimum, maximum = _range(fields.get("range"), name)
        definition = Definition(
            name,
            data_type,
            objects,
            name.casefold() not in visible_names,
            units or "",
            minimum,
            maximum,
        )
        object_type = _required_text(fields.get("objType"), "objType", name)
        if object_type not in {"PropDict", "propDict"}:
            raise PlainEDAError(
                "NATIVE_PROPERTY_FIELD_INVALID", "Native entry is not a property dictionary.", name
            )
        use_count = fields.get("useCount")
        if not isinstance(use_count, int) or isinstance(use_count, bool) or use_count < 0:
            raise PlainEDAError(
                "NATIVE_PROPERTY_FIELD_INVALID", "Native useCount is invalid.", name
            )
        result.append(
            ObservedDefinition(
                definition,
                object_type,
                _required_flag(fields.get("readOnly"), "readOnly", name),
                _required_flag(fields.get("write"), "write", name),
                use_count,
            )
        )
    return tuple(sorted(result, key=lambda item: item.definition.name.casefold()))


def source_document(definitions: tuple[ObservedDefinition, ...]) -> Table:
    """Create the existing canonical Footprint property TOML document, with no assignments."""
    if not definitions:
        raise PlainEDAError("PROPERTY_DEFINITIONS_EMPTY", "No property definitions were observed.")
    rows = tuple(item.definition.document() for item in definitions)
    document = table(
        freeze(
            {
                "schema": "plaineda/footprint-properties/1",
                "definitions": rows,
                "assignments": (),
            }
        )
    )
    parsed = Definition.read_all(document)
    if parsed != tuple(item.definition for item in definitions):
        raise PlainEDAError(
            "PROPERTY_SOURCE_ROUNDTRIP_MISMATCH", "Typed property definitions changed in TOML."
        )
    return document


def compare_definitions(
    expected: tuple[ObservedDefinition, ...],
    actual: tuple[ObservedDefinition, ...],
    *,
    require_zero_use: frozenset[str] = frozenset(),
) -> None:
    """Compare source-owned semantics and fixed native flags; useCount is checked when requested."""
    expected_by_name = {item.definition.name.casefold(): item for item in expected}
    actual_by_name = {item.definition.name.casefold(): item for item in actual}
    if len(expected_by_name) != len(expected) or len(actual_by_name) != len(actual):
        raise PlainEDAError(
            "NATIVE_PROPERTY_SEMANTIC_MISMATCH",
            "Duplicate property definition names were observed.",
        )
    if set(expected_by_name) != set(actual_by_name):
        raise PlainEDAError(
            "NATIVE_PROPERTY_SEMANTIC_MISMATCH",
            "The rebuilt property definition set differs.",
            f"missing={sorted(set(expected_by_name) - set(actual_by_name))}, "
            f"extra={sorted(set(actual_by_name) - set(expected_by_name))}",
        )
    for key, before in expected_by_name.items():
        after = actual_by_name[key]
        if (
            before.definition != after.definition
            or before.object_type != after.object_type
            or before.read_only != after.read_only
            or before.writable != after.writable
        ):
            raise PlainEDAError(
                "NATIVE_PROPERTY_SEMANTIC_MISMATCH",
                "The rebuilt property definition attributes differ.",
                before.definition.name,
            )
        if key in {name.casefold() for name in require_zero_use} and (
            before.use_count != 0 or after.use_count != 0
        ):
            raise PlainEDAError(
                "NATIVE_PROPERTY_SEMANTIC_MISMATCH",
                "A required unused property definition has a nonzero useCount.",
                before.definition.name,
            )
