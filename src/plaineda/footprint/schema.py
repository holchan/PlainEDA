"""Validate the controlled schema vocabulary used by Footprint authoring files."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from plaineda.core.diagnostics import Diagnostic, PlainEDAError
from plaineda.core.document import Table, Value, equal, freeze, sequence, table, text

_KEYWORDS = frozenset(
    {
        "$schema",
        "$id",
        "title",
        "description",
        "type",
        "properties",
        "propertyNames",
        "additionalProperties",
        "required",
        "const",
        "enum",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "pattern",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "anyOf",
        "oneOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
    }
)


def _numeric(value: Value) -> bool:
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def _equal(left: Value, right: Value) -> bool:
    return equal(left, right)


def _type(value: Value, name: str) -> bool:
    match name:
        case "object":
            return isinstance(value, Table)
        case "array":
            return isinstance(value, tuple)
        case "string":
            return isinstance(value, str)
        case "boolean":
            return isinstance(value, bool)
        case "number":
            return _numeric(value)
        case "integer":
            return _numeric(value) and (
                isinstance(value, int)
                or isinstance(value, Decimal)
                and value == value.to_integral_value()
            )
        case _:
            raise PlainEDAError("UNSUPPORTED_SCHEMA", f"Unknown schema type {name!r}.")


def _check_schema(schema: Value) -> None:
    if isinstance(schema, bool):
        return
    rules = table(schema)
    unknown = {key for key, _ in rules.entries} - _KEYWORDS
    if unknown:
        raise PlainEDAError(
            "UNSUPPORTED_SCHEMA", f"Unimplemented schema keywords: {sorted(unknown)}."
        )
    for key, value in rules.entries:
        if key == "properties":
            for _, child in table(value).entries:
                _check_schema(child)
        elif key in {"items", "additionalProperties", "propertyNames", "not", "if", "then", "else"}:
            _check_schema(value)
        elif key in {"allOf", "anyOf", "oneOf"}:
            for child in sequence(value):
                _check_schema(child)


def _errors(value: Value, schema: Value, path: str) -> list[Diagnostic]:
    errors: list[Diagnostic] = []

    def fail(message: str, location: str = path) -> None:
        errors.append(Diagnostic("SCHEMA_VIOLATION", message, location))

    if schema is False:
        fail("This value is not permitted.")
        return errors
    if schema is True:
        return errors
    rules = table(schema)
    expected = rules.get("type")
    if expected is not None:
        names = expected if isinstance(expected, tuple) else (expected,)
        if not any(_type(value, text(name)) for name in names):
            fail("Expected " + " or ".join(text(name) for name in names) + ".")
            return errors
    constant = rules.get("const")
    if constant is not None and not _equal(value, constant):
        fail(f"Expected constant {constant!r}.")
    choices = rules.get("enum")
    if choices is not None and not any(_equal(value, choice) for choice in sequence(choices)):
        fail("Value is outside the allowed choices.")
    if isinstance(value, Table):
        properties = table(rules.get("properties", Table()))
        for required in sequence(rules.get("required", ())):
            name = text(required)
            if value.get(name) is None:
                fail(f"Required field {name!r} is missing.", f"{path}.{name}".strip("."))
        for name, item in value.entries:
            names = rules.get("propertyNames", True)
            errors.extend(
                _errors(name, names if names is not None else True, f"{path}[{name!r}]")
            )
            child = properties.get(name, rules.get("additionalProperties", True))
            errors.extend(
                _errors(item, child if child is not None else True, f"{path}.{name}".strip("."))
            )
        for key, comparison in (
            ("minProperties", len(value.entries)),
            ("maxProperties", len(value.entries)),
        ):
            bound = rules.get(key)
            if isinstance(bound, int) and (
                (key.startswith("min") and comparison < bound)
                or (key.startswith("max") and comparison > bound)
            ):
                fail(f"Object violates {key}={bound}.")
    if isinstance(value, tuple):
        child = rules.get("items", True)
        for index, item in enumerate(value):
            errors.extend(_errors(item, child if child is not None else True, f"{path}[{index}]"))
        for key in ("minItems", "maxItems"):
            bound = rules.get(key)
            if isinstance(bound, int) and (
                (key == "minItems" and len(value) < bound)
                or (key == "maxItems" and len(value) > bound)
            ):
                fail(f"Array violates {key}={bound}.")
        if rules.get("uniqueItems") is True:
            for index, item in enumerate(value):
                if any(_equal(item, previous) for previous in value[:index]):
                    fail("Array items must be unique.")
                    break
    if isinstance(value, str):
        for key in ("minLength", "maxLength"):
            bound = rules.get(key)
            if isinstance(bound, int) and (
                (key == "minLength" and len(value) < bound)
                or (key == "maxLength" and len(value) > bound)
            ):
                fail(f"Text violates {key}={bound}.")
        pattern = rules.get("pattern")
        if isinstance(pattern, str) and re.search(pattern, value) is None:
            fail("Text does not match the allowed format.")
    if isinstance(value, int | Decimal) and not isinstance(value, bool):
        for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
            bound = rules.get(key)
            if (
                isinstance(bound, int | Decimal)
                and not isinstance(bound, bool)
                and (
                    (key == "minimum" and value < bound)
                    or (key == "maximum" and value > bound)
                    or (key == "exclusiveMinimum" and value <= bound)
                    or (key == "exclusiveMaximum" and value >= bound)
                )
            ):
                fail(f"Number violates {key}={bound}.")
    for operator in ("allOf", "anyOf", "oneOf"):
        children = rules.get(operator)
        if children is not None:
            groups = [_errors(value, child, path) for child in sequence(children)]
            passed = sum(not group for group in groups)
            if operator == "allOf":
                errors.extend(error for group in groups for error in group)
            elif (operator == "anyOf" and not passed) or (operator == "oneOf" and passed != 1):
                fail(f"Value does not satisfy {operator}.")
    negative = rules.get("not")
    if negative is not None and not _errors(value, negative, path):
        fail("This combination is forbidden.")
    condition = rules.get("if")
    if condition is not None:
        branch = "else" if _errors(value, condition, path) else "then"
        selected = rules.get(branch)
        if selected is not None:
            errors.extend(_errors(value, selected, path))
    return errors


@lru_cache(maxsize=1)
def schemas() -> tuple[tuple[str, Table], ...]:
    result: list[tuple[str, Table]] = []
    for path in sorted((Path(__file__).parent / "schemas/v1").glob("*.schema.json")):
        schema = table(freeze(json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)))
        _check_schema(schema)
        tag = text(table(table(schema.require("properties")).require("schema")).require("const"))
        result.append((tag, schema))
    return tuple(result)


def validate(document: Table, location: str = "") -> None:
    """Reject unknown schemas, fields, value types, and unsupported schema vocabulary."""
    tag = document.get("schema")
    schema = next((value for key, value in schemas() if key == tag), None)
    if schema is None:
        raise PlainEDAError("UNKNOWN_SCHEMA", f"Unknown schema {tag!r}.", location)
    errors = _errors(document, schema, location)
    if errors:
        first = errors[0]
        raise PlainEDAError(
            first.code,
            first.message,
            first.location,
            "Consult plaineda reference footprint for the supported fields.",
        )
