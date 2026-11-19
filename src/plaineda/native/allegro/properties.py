"""Materialize public property dictionaries and independently judge assignments."""

from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import equal
from plaineda.core.values import Units, decimal_text
from plaineda.footprint.properties import Assignment, Definition, PropertyValue
from plaineda.native.allegro.observation import Fields, NativeObject, NativeValue, Observation
from plaineda.native.allegro.property_values import decode, degrees
from plaineda.native.allegro.skill import literal, string


def definitions_plan(definitions: tuple[Definition, ...]) -> list[str]:
    lines: list[str] = []
    for definition in definitions:
        if definition.data_type in {
            "SCLASS_INDEX_DBREP_ARRAY",
            "SCLASS_INDEX_ENUM_ARRAY",
            "SCLASS_INDEX_VALUE_ARRAY",
        }:
            names = {
                "DYN_CLEARANCE_TYPE": "SCLASS_INDEX_DBREP_ARRAY",
                "DYN_THERMAL_CON_TYPE": "SCLASS_INDEX_DBREP_ARRAY",
                "DYN_FIXED_THERM_WIDTH_ARRAY": "SCLASS_INDEX_ENUM_ARRAY",
                "DYN_MAX_THERMAL_CONNS": "SCLASS_INDEX_VALUE_ARRAY",
            }
            if (
                names.get(definition.name.upper()) != definition.data_type
                or set(definition.objects) != {"pins", "vias"}
                or definition.units
                or definition.minimum is not None
                or definition.maximum is not None
            ):
                raise PlainEDAError(
                    "NATIVE_PROPERTY_TYPE_UNAVAILABLE",
                    "This indexed type requires a characterized predefined pin/via dictionary.",
                    definition.name,
                )
            lines.append(
                f"(unless (axlDBGetPropDictEntry {string(definition.name)}) "
                '(error "PREDEFINED_INDEXED_PROPERTY_MISSING"))'
            )
            continue
        bounds = (
            literal((definition.minimum, definition.maximum))
            if definition.minimum is not None or definition.maximum is not None
            else "nil"
        )
        native_objects = tuple(
            "text" if item in ("text", "texts") else item for item in definition.objects
        )
        lines.append(
            f"(unless (or (axlDBGetPropDictEntry {string(definition.name)}) "
            f"(axlDBCreatePropDictEntry {string(definition.name)} "
            f"{string(definition.data_type)} {literal(native_objects)} {bounds} "
            f"{string(definition.units)} {'t' if definition.hidden else 'nil'})) "
            '(error "PROPERTY_DEFINITION_FAILED"))'
        )
    return lines


def assignments_plan(
    assignments: tuple[Assignment, ...], definitions: tuple[Definition, ...] = ()
) -> list[str]:
    lines: list[str] = []
    types = {definition.name.casefold(): definition.data_type for definition in definitions}
    for assignment in assignments:
        target = (
            "nil"
            if assignment.target == "design"
            else (f"(arrayref pedaEntities {string(assignment.target)})")
        )
        if assignment.target != "design":
            lines.append(f'(unless {target} (error "PROPERTY_TARGET_MISSING"))')
        lines.append(
            f"(unless (axlDBGetPropDictEntry {string(assignment.property)}) "
            '(error "PROPERTY_DICTIONARY_MISSING"))'
        )
        value = assignment.value
        if types.get(assignment.property.casefold()) in {
            "SCLASS_INDEX_DBREP_ARRAY",
            "SCLASS_INDEX_ENUM_ARRAY",
            "SCLASS_INDEX_VALUE_ARRAY",
        } and not isinstance(value, str):
            raise PlainEDAError(
                "PROPERTY_TYPE_MISMATCH", "Indexed properties require text.", assignment.property
            )
        if types.get(assignment.property.casefold()) == "MILDEGREE":
            value = decimal_text(degrees(value)) + " degree"
        lines.append(
            f"(axlDBAddProp (list {target}) "
            f"(list (list {string(assignment.property)} {literal(value)})))"
        )
    return lines


def _properties(value: NativeValue) -> dict[str, NativeValue]:
    result: dict[str, NativeValue] = {}
    if value is not None and not isinstance(value, tuple):
        raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Expected native property associations.")
    for row in value if isinstance(value, tuple) else ():
        if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Invalid native property association.")
        key = row[0].casefold()
        if key in result:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Duplicate native property name.")
        result[key] = row[1]
    return result


def _same_value(
    actual: NativeValue, expected: PropertyValue, data_type: str, units: Units, unit_label: str = ""
) -> bool:
    if data_type == "BOOLEAN":
        return (actual is True) == expected
    if data_type == "MILDEGREE":
        try:
            return decode(actual, data_type, units) == degrees(expected)
        except PlainEDAError:
            return False
    if data_type in {"REAL", "INTEGER", "DESIGN_UNITS"} and not isinstance(expected, str):
        try:
            return equal(decode(actual, data_type, units, unit_label), expected)
        except PlainEDAError:
            return False
    return isinstance(actual, str | int | Decimal | bool) and equal(actual, expected)


def verify(
    definitions: tuple[Definition, ...],
    assignments: tuple[Assignment, ...],
    units: Units,
    observed: Observation,
    identified: dict[str, NativeObject],
) -> None:
    inventory = dict(observed.inventory)
    records = inventory.get("property_definitions")
    dictionaries: dict[str, Fields] = {}
    for row in records if isinstance(records, tuple) else ():
        if row is None:
            continue
        if not isinstance(row, tuple) or len(row) % 2:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Invalid property dictionary.")
        fields = Fields.from_native(row)
        name = fields.get("name")
        if not isinstance(name, str):
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Missing property dictionary name.")
        if name.casefold() in dictionaries:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Duplicate native property dictionary.")
        dictionaries[name.casefold()] = fields
    by_name = {definition.name.casefold(): definition for definition in definitions}
    for definition in definitions:
        fields = dictionaries.get(definition.name.casefold())
        if fields is None and definition.hidden:
            # Hidden entries do not occur in the visible API enumeration. The
            # supplemental named-dictionary inventory is required for judgment.
            raise PlainEDAError(
                "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED", "Hidden definition was not observed."
            )
        if fields is None or fields.get("dataType") != definition.data_type:
            raise PlainEDAError(
                "NATIVE_PROPERTY_DEFINITION_MISMATCH", "Property dictionary differs."
            )
        objects = fields.get("objects")
        if objects is None and set(definition.objects) == {"texts"}:
            objects = ("texts",)
        if not isinstance(objects, tuple) or set(objects) != set(definition.objects):
            raise PlainEDAError(
                "NATIVE_PROPERTY_DEFINITION_MISMATCH", "Property target classes differ."
            )
        visible = inventory.get("property_visibility")
        if visible is None:
            visible = ()
        if (
            not isinstance(visible, tuple)
            or (
                definition.name.casefold()
                in {name.casefold() for name in visible if isinstance(name, str)}
            )
            == definition.hidden
        ):
            raise PlainEDAError(
                "NATIVE_PROPERTY_DEFINITION_MISMATCH",
                "Property visibility differs.",
                definition.name,
            )
        if (fields.get("units") or "") != definition.units:
            raise PlainEDAError("NATIVE_PROPERTY_DEFINITION_MISMATCH", "Property units differ.")
        actual_range = fields.get("range")
        if actual_range == (None, None):
            actual_range = None
        expected_range = (definition.minimum, definition.maximum)
        if actual_range != (expected_range if any(v is not None for v in expected_range) else None):
            raise PlainEDAError(
                "NATIVE_PROPERTY_DEFINITION_MISMATCH",
                "Property range differs.",
                definition.name,
            )
    for assignment in assignments:
        item = (
            observed.object(observed.root)
            if assignment.target == "design"
            else identified[assignment.target]
        )
        actual = _properties(item.properties).get(assignment.property.casefold())
        definition = by_name.get(assignment.property.casefold())
        data_type = (
            definition.data_type
            if definition
            else "BOOLEAN"
            if isinstance(assignment.value, bool)
            else "STRING"
        )
        if not _same_value(
            actual, assignment.value, data_type, units, definition.units if definition else ""
        ):
            raise PlainEDAError(
                "NATIVE_PROPERTY_MISMATCH", "Persisted assignment differs.", assignment.property
            )
