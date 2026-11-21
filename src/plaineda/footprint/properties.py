"""Typed property declarations and assignments; parameters have separate owners."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import number
from plaineda.footprint.schema import validate
from plaineda.footprint.text import source_target, target_document

type PropertyValue = str | Decimal | int | bool


def target_classes(objects: tuple[str, ...]) -> tuple[str, ...]:
    normalized = {item.lower() for item in objects}
    if normalized & {"designs", "layouts"}:
        normalized.update(("designs", "layouts"))
    if normalized & {"text", "texts"}:
        normalized.difference_update({"text"})
        normalized.add("texts")
    return tuple(sorted(normalized))


@dataclass(frozen=True)
class Definition:
    name: str
    data_type: str
    objects: tuple[str, ...]
    hidden: bool
    units: str
    minimum: Decimal | None
    maximum: Decimal | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "objects", target_classes(self.objects))
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise PlainEDAError("INVALID_PROPERTY_RANGE", "Property minimum exceeds maximum.")

    def document(self) -> Table:
        fields: dict[str, object] = {
            "name": self.name,
            "data_type": self.data_type,
            "objects": list(self.objects),
            "hidden": self.hidden,
        }
        if self.units:
            fields["units"] = self.units
        for name, value in (("minimum", self.minimum), ("maximum", self.maximum)):
            if value is not None:
                fields[name] = value
        return table(freeze(fields))

    @classmethod
    def read_all(cls, document: Table) -> tuple[Definition, ...]:
        validate(document)
        result: list[Definition] = []
        names: set[str] = set()
        for raw in sequence(document.require("definitions")):
            row = table(raw)
            name = text(row.require("name"))
            if name.upper().startswith("PLAINEDA_") or name.casefold() in names:
                raise PlainEDAError(
                    "PROPERTY_NAME_CONFLICT", "Duplicate or reserved property name."
                )
            names.add(name.casefold())
            hidden = row.require("hidden")
            assert isinstance(hidden, bool)
            result.append(
                cls(
                    name,
                    text(row.require("data_type")),
                    tuple(text(item) for item in sequence(row.require("objects"))),
                    hidden,
                    text(row.get("units", "")),
                    number(row.require("minimum")) if row.get("minimum") is not None else None,
                    number(row.require("maximum")) if row.get("maximum") is not None else None,
                )
            )
        return tuple(sorted(result, key=lambda definition: definition.name.casefold()))


def validate_assignments(
    definitions: tuple[Definition, ...], assignments: tuple[Assignment, ...]
) -> None:
    """Apply property type/range rules once for authoring and repository checks."""
    by_name = {item.name.casefold(): item for item in definitions}
    for assignment in assignments:
        definition = by_name.get(assignment.property.casefold())
        if definition is None:
            continue  # Predefined dictionaries are checked by the native adapter.
        target_classes = (
            {"designs", "layouts"}
            if assignment.target == "design"
            else {"pins"}
            if assignment.target.startswith("pin:")
            else {"vias"}
            if assignment.target.startswith("via:")
            else {"padstacks"}
            if assignment.target.startswith("padstacks[")
            else {"texts"}
            if assignment.target.startswith("text:")
            else None
        )
        if target_classes is not None and not target_classes.intersection(definition.objects):
            raise PlainEDAError(
                "PROPERTY_TARGET_CLASS_MISMATCH",
                f"Assignment target {assignment.target!r} is incompatible with "
                f"{definition.objects}.",
                assignment.property,
            )
        value, data_type = assignment.value, definition.data_type
        if data_type in {
            "SCLASS_INDEX_DBREP_ARRAY",
            "SCLASS_INDEX_ENUM_ARRAY",
            "SCLASS_INDEX_VALUE_ARRAY",
        } and not isinstance(value, str):
            raise PlainEDAError(
                "PROPERTY_TYPE_MISMATCH", "Indexed properties require text.", assignment.property
            )
        valid = (
            (data_type in {"STRING", "STRING_ID"} and isinstance(value, str))
            or (data_type == "BOOLEAN" and value is True)
            or (data_type == "INTEGER" and isinstance(value, int) and not isinstance(value, bool))
            or (
                data_type not in {"STRING", "STRING_ID", "BOOLEAN", "INTEGER", "NAME"}
                and isinstance(value, int | Decimal)
                and not isinstance(value, bool)
            )
            or (data_type not in {"BOOLEAN", "INTEGER", "REAL"} and isinstance(value, str))
        )
        if not valid:
            raise PlainEDAError(
                "PROPERTY_TYPE_MISMATCH",
                "Property value does not match its definition.",
                assignment.property,
            )
        if (
            isinstance(value, int | Decimal)
            and not isinstance(value, bool)
            and (
                (definition.minimum is not None and value < definition.minimum)
                or (definition.maximum is not None and value > definition.maximum)
            )
        ):
            raise PlainEDAError(
                "PROPERTY_RANGE_MISMATCH",
                "Property value is outside its definition's range.",
                assignment.property,
            )


@dataclass(frozen=True)
class Assignment:
    target: str
    property: str
    value: PropertyValue

    def __post_init__(self) -> None:
        if self.value is False:
            raise PlainEDAError(
                "PROPERTY_BOOLEAN_FALSE",
                "A presence-only Boolean property accepts true or absence, not false.",
                self.property,
                "Remove the assignment; use a delete operation when composing sources.",
            )

    def document(self) -> Table:
        return table(
            freeze(
                {
                    "target": target_document(self.target),
                    "property": self.property,
                    "value": self.value,
                }
            )
        )

    @classmethod
    def read_all(cls, document: Table) -> tuple[Assignment, ...]:
        validate(document)
        result: list[Assignment] = []
        seen: set[tuple[str, str]] = set()
        for raw in sequence(document.require("assignments")):
            row = table(raw)
            target, name, value = (
                source_target(row.require("target")),
                text(row.require("property")),
                row.require("value"),
            )
            if not isinstance(value, str | int | Decimal | bool):
                raise PlainEDAError("INVALID_PROPERTY_VALUE", "Invalid property assignment value.")
            if name.upper().startswith("PLAINEDA_"):
                raise PlainEDAError(
                    "PROPERTY_NAME_CONFLICT", "Owned metadata cannot be assigned here."
                )
            key = (target, name.casefold())
            if key in seen:
                raise PlainEDAError(
                    "PROPERTY_ASSIGNMENT_CONFLICT", "Multiple values for one property."
                )
            seen.add(key)
            result.append(cls(target, name, value))
        return tuple(result)
