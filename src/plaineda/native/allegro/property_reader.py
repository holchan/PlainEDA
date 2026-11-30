"""Decode explicit definitions and classify live assignments by semantic owner.

Hidden unused dictionary names may be absent from native enumeration.
Explicit source names permit build verification; extraction cannot guarantee
complete discovery. Definition values always come from the live observation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Scalar, Table, load
from plaineda.core.values import EntityId, Units, number
from plaineda.footprint.artwork import Artwork, Entity
from plaineda.footprint.properties import Assignment, Definition, PropertyValue
from plaineda.native.allegro import parameter_properties
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.drill_reader import flag, integer, text
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.property_values import decode

ADMINISTRATIVE = {
    "LIBRARY_PATH": ("STRING", "native-library-origin"),
    "VERSION_ID": ("INTEGER", "native-save-version"),
    "EDIT_TIME": ("INTEGER", "native-edit-time"),
    "LAST_SAVED_NAME": ("STRING", "native-save-author"),
    "LAST_SAVE_TIME": ("STRING", "native-save-time"),
}


@lru_cache(maxsize=1)
def default_definitions() -> tuple[Definition, ...]:
    """Public built-in dictionaries observed in the supported fresh native profile."""
    return Definition.read_all(load(Path(__file__).parent / "profiles/properties-25.1-s010.toml"))


def default_assignments(units: Units) -> tuple[Assignment, ...]:
    document = load(Path(__file__).parent / "profiles/properties-25.1-s010.toml")
    types = {definition.name: definition.data_type for definition in default_definitions()}
    result: list[Assignment] = []
    for assignment in Assignment.read_all(document):
        value = assignment.value
        if types.get(assignment.property) == "DESIGN_UNITS" and isinstance(value, Decimal):
            from decimal import ROUND_HALF_EVEN, Inexact, Rounded, localcontext

            with localcontext() as ctx:
                ctx.prec = 100
                ctx.rounding = ROUND_HALF_EVEN
                ctx.traps[Inexact] = False
                ctx.traps[Rounded] = False
                value = Units("mil", 1).convert(value, units).quantize(units.quantum)
        result.append(replace(assignment, value=value))
    return tuple(result)


@dataclass(frozen=True)
class Classification:
    target: str
    property: str
    reason: str


@dataclass(frozen=True)
class Properties:
    definitions: tuple[Definition, ...]
    assignments: tuple[Assignment, ...]
    classified: tuple[Classification, ...]

    def document(self) -> Table:
        return Table(
            (
                ("assignments", tuple(item.document() for item in self.assignments)),
                ("definitions", tuple(item.document() for item in self.definitions)),
                ("schema", "plaineda/footprint-properties/1"),
            )
        )


@dataclass(frozen=True)
class Sources:
    artworks: tuple[Artwork, ...]
    properties: Properties


def route_artwork(properties: Properties, artworks: tuple[Artwork, ...]) -> Sources:
    """Keep selectable-object assignments in canonical artwork, with one typed semantic owner."""
    entity_handles = [artwork_handle(entity) for artwork in artworks for entity in artwork.entities]
    if len(set(entity_handles)) != len(entity_handles):
        raise PlainEDAError("NATIVE_PROPERTY_OWNER_CONFLICT", "Artwork identities are duplicated.")
    owned = set(entity_handles)
    legacy_handles = {
        entity.id.value: artwork_handle(entity)
        for artwork in artworks
        for entity in artwork.entities
        if entity.id is not None
    }

    def current_target(target: str) -> str:
        return legacy_handles.get(target, target)

    assignments: dict[str, list[tuple[str, PropertyValue]]] = {identity: [] for identity in owned}
    structured: list[Assignment] = []
    for assignment in properties.assignments:
        target = current_target(assignment.target)
        if target in owned:
            assignments[target].append((assignment.property, assignment.value))
        else:
            structured.append(assignment)
    classified = {
        (current_target(item.target), item.property.casefold()) for item in properties.classified
    }
    documents: list[Artwork] = []
    for artwork in artworks:
        entities: list[Entity] = []
        for entity in artwork.entities:
            identity = artwork_handle(entity)
            rows = assignments[identity]
            names = {name.casefold() for name, _ in rows}
            if any(
                name.casefold() not in names and (identity, name.casefold()) not in classified
                for name, _ in entity.properties.entries
            ):
                raise PlainEDAError(
                    "NATIVE_PROPERTY_UNCLASSIFIED", "An artwork assignment has no owner."
                )
            entities.append(replace(entity, properties=Table(tuple(sorted(rows)))))
        documents.append(artwork.with_entities(tuple(entities)))
    return Sources(tuple(documents), replace(properties, assignments=tuple(structured)))


def read(
    observed: Observation,
    units: Units,
    locators: tuple[tuple[EntityId, str], ...],
    *,
    technology_owned: tuple[tuple[EntityId, str], ...] = (),
    master_owned: tuple[tuple[EntityId, str], ...] = (),
    derived_owned: frozenset[str] = frozenset(),
    constraint_owned: tuple[tuple[EntityId, str], ...] = (),
    generated_definitions: tuple[Definition, ...] = (),
    constraint_values: tuple[tuple[EntityId, str, Scalar], ...] = (),
    step_owned: bool = False,
) -> Properties:
    inventory = dict(observed.inventory)
    if "property_definitions" not in inventory or "property_visibility" not in inventory:
        raise PlainEDAError(
            "NATIVE_PROPERTY_INVENTORY_MISSING", "Property inventories are missing."
        )
    records, visible = inventory["property_definitions"], inventory["property_visibility"]
    records = () if records is None else records
    visible = () if visible is None else visible
    if (
        not isinstance(records, tuple)
        or not isinstance(visible, tuple)
        or any(not isinstance(name, str) for name in visible)
    ):
        raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Malformed property inventories.")
    visible_names = {str(name).casefold() for name in visible}
    dictionaries: dict[str, Fields] = {}
    definitions: dict[str, Definition] = {}
    for record in records:
        fields = Fields.from_native(record)
        if any(
            name
            not in {
                "objType",
                "readOnly",
                "name",
                "dataType",
                "objects",
                "range",
                "units",
                "useCount",
                "write",
            }
            for name, _ in fields.entries
        ):
            raise PlainEDAError("NATIVE_PROPERTY_FIELD_UNCLASSIFIED", "Unknown dictionary fields.")
        if fields.get("objType") not in {"PropDict", "propDict"}:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Expected a dictionary entry.")
        name = text(fields.get("name"))
        key = name.casefold()
        if not name or key in dictionaries:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Missing or duplicate dictionary name.")
        flag(fields.get("readOnly"))
        flag(fields.get("write"))
        if integer(fields.get("useCount")) < 0:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Invalid dictionary use count.")
        raw_objects = fields.get("objects")
        objects = ("texts",) if raw_objects is None else raw_objects
        if (
            not isinstance(objects, tuple)
            or not objects
            or any(not isinstance(item, str) for item in objects)
        ):
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Invalid dictionary target classes.")
        bounds = fields.get("range")
        if bounds is None:
            bounds = (None, None)
        if not isinstance(bounds, tuple) or len(bounds) != 2:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Invalid dictionary range.")
        definition = Definition(
            name,
            text(fields.get("dataType")),
            tuple(str(item) for item in objects),
            key not in visible_names,
            text(fields.get("units")) if fields.get("units") is not None else "",
            number(bounds[0]) if bounds[0] is not None else None,
            number(bounds[1]) if bounds[1] is not None else None,
        )
        dictionaries[key] = fields
        definitions[key] = definition
    owners = {locator: identity.value for identity, locator in locators}
    if len(owners) != len(locators) or len({identity for identity, _ in locators}) != len(locators):
        raise PlainEDAError(
            "NATIVE_PROPERTY_OWNER_CONFLICT", "One object has multiple property owners."
        )
    owners[observed.root] = "design"
    typed_owned = set(technology_owned)
    constraint_fields = set(constraint_owned)
    owned_constraint_values = {
        (identity.value, name): value for identity, name, value in constraint_values
    }
    master_fields = set(master_owned)
    required: set[str] = set()
    presence: set[tuple[str, str]] = set()
    consumed: set[tuple[str, str]] = set()
    profile_assignments = {
        (assignment.target, assignment.property): assignment.value
        for assignment in default_assignments(units)
    }
    # Visible unused user definitions are semantic inputs too. Native built-in
    # dictionary pools do not become authored definitions merely by existing.
    reference_definitions = {
        definition.name.casefold(): definition
        for definition in (*default_definitions(), *generated_definitions)
    }
    required.update(
        key
        for key, fields in dictionaries.items()
        if fields.get("write") is True
        and not key.startswith("plaineda_")
        and reference_definitions.get(key) != definitions[key]
    )
    assignments: list[Assignment] = []
    classified: list[Classification] = []
    parameter_names: set[str] = set()
    for item in observed.objects:
        properties = item.properties
        if properties is None:
            continue
        if not isinstance(properties, tuple):
            raise PlainEDAError("INVALID_NATIVE_PROPERTIES", "Property associations are required.")
        names: set[str] = set()
        for row in properties:
            if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
                raise PlainEDAError("INVALID_NATIVE_PROPERTIES", "Malformed property association.")
            name, raw = row[0], row[1]
            key = name.casefold()
            if key in names or key not in dictionaries:
                raise PlainEDAError(
                    "NATIVE_PROPERTY_DICTIONARY_MISSING",
                    "Missing or duplicate assignment definition.",
                    name,
                )
            names.add(key)
            fields, definition = dictionaries[key], definitions[key]
            target = owners.get(item.locator)
            if item.locator in derived_owned:
                if (
                    name != "FIXED_PRIVATE"
                    or raw is not True
                    or definition.data_type != "BOOLEAN"
                    or fields.get("readOnly") is not True
                    or fields.get("write") is not None
                ):
                    raise PlainEDAError(
                        "NATIVE_PROPERTY_CLASSIFICATION_INVALID",
                        "The verified derived keepout dictionary differs.",
                        name,
                    )
                classified.append(Classification(item.locator, name, "automatic-pad-keepout"))
                continue
            if key.startswith("plaineda_"):
                raise PlainEDAError("NATIVE_METADATA_UNSUPPORTED", "Unknown owned property.", name)
            administrative = ADMINISTRATIVE.get(name.upper())
            if administrative is not None:
                data_type, reason = administrative
                if (
                    definition.data_type != data_type
                    or fields.get("readOnly") is not True
                    or (fields.get("write") is not None and name.upper() != "LAST_SAVE_TIME")
                ):
                    raise PlainEDAError(
                        "NATIVE_PROPERTY_CLASSIFICATION_INVALID",
                        "Administrative property dictionary differs.",
                        name,
                    )
                decode(raw, data_type, units)
                classified.append(Classification(target or item.locator, name, reason))
                continue
            if target is None:
                raise PlainEDAError(
                    "NATIVE_PROPERTY_OWNER_UNAVAILABLE", "A property has no semantic owner.", name
                )
            if (
                step_owned
                and target == "design"
                and name.upper() in {"PKGDEF_STEP_FILE", "PKGDEF_STEP_TRANSFORMATION"}
            ):
                if (
                    definition.data_type != "STRING"
                    or fields.get("readOnly") is not True
                    or fields.get("write") is not None
                ):
                    raise PlainEDAError(
                        "NATIVE_PROPERTY_CLASSIFICATION_INVALID",
                        "STEP mapping property dictionary differs.",
                        name,
                    )
                classified.append(Classification(target, name, "step-mapping-property"))
                continue
            if target == "design" and name.upper() in parameter_properties.NAMES:
                parameter_properties.verify(name.upper(), raw, fields, observed, units)
                parameter_names.add(key)
                classified.append(Classification(target, name, "parameter-field"))
                continue
            if target != "design" and (EntityId(target), name) in typed_owned:
                classified.append(Classification(target, name, "technology-field"))
                continue
            if (EntityId(target), name) in constraint_fields:
                if (
                    definition.data_type != "NAME"
                    or fields.get("readOnly") is not True
                    or fields.get("write") is not None
                    or not isinstance(raw, str)
                ):
                    raise PlainEDAError(
                        "NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED",
                        "Native CSet assignment dictionary differs.",
                    )
                classified.append(Classification(target, name, "constraint-assignment"))
                continue
            if (target, name) in owned_constraint_values:
                if (
                    decode(raw, definition.data_type, units, definition.units)
                    != owned_constraint_values[target, name]
                ):
                    raise PlainEDAError(
                        "NATIVE_CONSTRAINT_VALUE_MISMATCH", "CSet getter and owned property differ."
                    )
                classified.append(Classification(target, name, "constraint-definition-value"))
                continue
            if target != "design" and (EntityId(target), name) in master_fields:
                if (
                    definition.data_type != "STRING"
                    or fields.get("readOnly") is not True
                    or fields.get("write") is not None
                ):
                    raise PlainEDAError(
                        "NATIVE_MASTER_REGISTRATION_INVALID",
                        "Master registration dictionary differs.",
                        name,
                    )
                classified.append(Classification(target, name, "pad-master-registration"))
                continue
            decoded_value = decode(raw, definition.data_type, units, definition.units)
            if (target, key) in presence:
                consumed.add((target, key))
            if (
                (target, key) not in presence
                and (target, name) in profile_assignments
                and decoded_value == profile_assignments[target, name]
                and reference_definitions.get(key) == definition
            ):
                classified.append(Classification(target, name, "factory-property-default"))
                continue
            required.add(key)
            assignments.append(
                Assignment(
                    target,
                    definition.name,
                    decoded_value,
                )
            )
    required.difference_update(parameter_names - {item.property.casefold() for item in assignments})
    if consumed != presence:
        raise PlainEDAError(
            "NATIVE_PROPERTY_PRESENCE_MISMATCH",
            "An authored property presence witness has no live assignment.",
        )
    selected = tuple(
        sorted(
            (definitions[key] for key in required),
            key=lambda item: item.name.casefold(),
        )
    )
    assignments.sort(key=lambda item: (item.target, item.property.casefold()))
    result = Properties(selected, tuple(assignments), tuple(classified))
    # The shared schema is the final typed boundary, including specialized types.
    document = result.document()
    Definition.read_all(document)
    Assignment.read_all(document)
    return result
