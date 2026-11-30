"""Read exact authoring data into immutable, deterministic documents."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import cast

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import decimal_text, number

type Scalar = str | int | Decimal | bool
type Value = Scalar | tuple[Value, ...] | Table


@dataclass(frozen=True)
class Table:
    """Store sorted, unique fields without mutable dictionaries inside the model."""

    entries: tuple[tuple[str, Value], ...] = ()

    def __post_init__(self) -> None:
        keys = tuple(key for key, _ in self.entries)
        if keys != tuple(sorted(set(keys))):
            raise PlainEDAError("INVALID_TABLE", "Table fields must be sorted and unique.")

    def get(self, key: str, default: Value | None = None) -> Value | None:
        return next((value for name, value in self.entries if name == key), default)

    def require(self, key: str) -> Value:
        value = self.get(key)
        if value is None:
            raise PlainEDAError("MISSING_FIELD", f"Required field {key!r} is missing.", key)
        return value

    def with_field(self, key: str, value: Value | None) -> Table:
        fields = [(k, v) for k, v in self.entries if k != key]
        if value is not None:
            fields.append((key, value))
        return Table(tuple(sorted(fields)))

    def without(self, *keys: str) -> Table:
        return Table(tuple((key, value) for key, value in self.entries if key not in keys))


def freeze(value: object, location: str = "") -> Value:
    """Validate all boundary types before admitting data into the immutable model."""
    if isinstance(value, bool | str | int):
        return value
    if isinstance(value, Decimal):
        return number(value)
    if isinstance(value, list | tuple):
        return tuple(
            freeze(item, f"{location}[{index}]")
            for index, item in enumerate(cast(list[object] | tuple[object, ...], value))
        )
    if isinstance(value, Table):
        return Table(
            tuple(
                (key, freeze(item, f"{location}.{key}".strip("."))) for key, item in value.entries
            )
        )
    if isinstance(value, dict):
        fields: list[tuple[str, Value]] = []
        for key, item in cast(dict[object, object], value).items():
            if not isinstance(key, str):
                raise PlainEDAError("INVALID_FIELD", "A field name must be text.", location)
            fields.append((key, freeze(item, f"{location}.{key}".strip("."))))
        return Table(tuple(sorted(fields)))
    raise PlainEDAError(
        "INVALID_VALUE",
        f"Unsupported authoring value {type(value).__name__}.",
        location,
        "Use text, booleans, finite numbers, arrays, or tables.",
    )


def table(value: Value | None, location: str = "") -> Table:
    if not isinstance(value, Table):
        raise PlainEDAError("EXPECTED_TABLE", "Expected a table.", location)
    return value


def text(value: Value | None, location: str = "") -> str:
    if not isinstance(value, str):
        raise PlainEDAError("EXPECTED_TEXT", "Expected text.", location)
    return value


def sequence(value: Value | None, location: str = "") -> tuple[Value, ...]:
    if not isinstance(value, tuple):
        raise PlainEDAError("EXPECTED_ARRAY", "Expected an array.", location)
    return value


def load(path: Path) -> Table:
    """Load TOML with exact decimals and contextual parser diagnostics."""
    try:
        return loads(path.read_text(encoding="utf-8"), str(path))
    except UnicodeError as exc:
        raise PlainEDAError("INVALID_TOML", str(exc), str(path)) from exc


def loads(source: str, location: str = "") -> Table:
    """Parse one immutable text snapshot rather than reopening its source."""
    try:
        return table(freeze(tomllib.loads(source, parse_float=Decimal)))
    except (tomllib.TOMLDecodeError, UnicodeError, ValueError) as exc:
        raise PlainEDAError("INVALID_TOML", str(exc), location) from exc


def canonical_json(value: Value) -> str:
    """Encode exact JSON numbers without binary-float conversion."""
    if isinstance(value, Table):
        return (
            "{"
            + ",".join(
                json.dumps(key, ensure_ascii=False) + ":" + canonical_json(item)
                for key, item in value.entries
            )
            + "}"
        )
    if isinstance(value, tuple):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, Decimal):
        return decimal_text(value)
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _has_surrogates(value: Value) -> bool:
    if isinstance(value, str):
        return any(0xD800 <= ord(char) <= 0xDFFF for char in value)
    if isinstance(value, Table):
        return any(_has_surrogates(k) or _has_surrogates(v) for k, v in value.entries)
    if isinstance(value, tuple):
        return any(_has_surrogates(item) for item in value)
    return False


def digest(value: Value) -> str:
    if _has_surrogates(value):
        raise PlainEDAError("INVALID_DOCUMENT", "Surrogate characters are not permitted.")
    try:
        encoded = canonical_json(value).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PlainEDAError("INVALID_DOCUMENT", "Surrogate characters are not permitted.") from exc
    return hashlib.sha256(encoded).hexdigest()


def equal(left: Value | None, right: Value | None) -> bool:
    """Compare exact numbers by value while keeping booleans distinct, recursively."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, int | Decimal) and isinstance(right, int | Decimal):
        return left == right
    if isinstance(left, Table) and isinstance(right, Table):
        return len(left.entries) == len(right.entries) and all(
            a == b and equal(x, y)
            for (a, x), (b, y) in zip(left.entries, right.entries, strict=True)
        )
    if isinstance(left, tuple) and isinstance(right, tuple):
        return len(left) == len(right) and all(
            equal(a, b) for a, b in zip(left, right, strict=True)
        )
    return type(left) is type(right) and left == right


def read_json(source: str) -> Value:
    """Decode bounded exact JSON and reject duplicate fields at every depth."""
    if len(source) > 32 * 1024 * 1024:
        raise PlainEDAError("JSON_TOO_LARGE", "JSON input exceeds the 32 MiB limit.")

    def pairs(entries: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in entries:
            if key in result:
                raise PlainEDAError("DUPLICATE_FIELD", f"Duplicate JSON field {key!r}.")
            result[key] = value
        return result

    try:
        return freeze(json.loads(source, parse_float=Decimal, object_pairs_hook=pairs))
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, PlainEDAError):
            raise
        raise PlainEDAError("INVALID_JSON", str(exc)) from exc


_SEMANTIC_KEY_ORDER: dict[str, int] = {
    key: index
    for index, key in enumerate(
        (
            "schema",
            "id",
            "name",
            "title",
            "description",
            "kind",
            "family",
            "type",
            "role",
            "designator",
            "unit",
            "units",
            "accuracy",
            "locked",
            "refdes",
            "pin",
            "number",
            "position",
            "net",
            "class",
            "layer",
            "side",
            "mirror",
            "rotation",
            "at",
            "start",
            "start_pin",
            "end",
            "end_pin",
            "from",
            "to",
            "center",
            "radius",
            "width",
            "height",
            "thickness",
            "clearance",
            "padstack",
            "footprint",
            "symbol",
            "value",
            "file",
            "convert_file",
            "rules",
            "layers",
        )
    )
}


def _ordered_entries(entries: tuple[tuple[str, Value], ...]) -> tuple[tuple[str, Value], ...]:
    fallback = len(_SEMANTIC_KEY_ORDER)
    return tuple(
        sorted(entries, key=lambda pair: (_SEMANTIC_KEY_ORDER.get(pair[0], fallback), pair[0]))
    )


def format_string(value: str) -> str:
    """Quote a TOML basic string for authored values and literal field tokens."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False).replace("\x7f", "\\u007f")


def format_key(key: str) -> str:
    """Format one literal table key using canonical TOML quoting."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    return format_string(key)


def _inline(value: Value) -> str:
    if isinstance(value, Table):
        return (
            "{ "
            + ", ".join(
                f"{format_key(key)} = {_inline(item)}"
                for key, item in _ordered_entries(value.entries)
            )
            + " }"
        )
    if isinstance(value, tuple):
        return "[" + ", ".join(_inline(item) for item in value) + "]"
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, str):
        return format_string(value)
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def dumps(document: Table) -> str:
    """Write stable, readable TOML with arrays of tables for authoring entities."""
    if _has_surrogates(document):
        raise PlainEDAError("INVALID_DOCUMENT", "Surrogate characters are not permitted.")
    lines: list[str] = []

    def emit(current: Table, prefix: tuple[str, ...], header: str = "") -> None:
        if header:
            if lines and lines[-1] != "":
                lines.append("")
            lines.append(header)
        entries = _ordered_entries(current.entries)
        if not prefix and current.get("schema") is not None:
            entries = (("schema", current.require("schema")),) + tuple(
                (key, value) for key, value in entries if key != "schema"
            )
        for index, (key, value) in enumerate(entries):
            if isinstance(value, Table) or (
                isinstance(value, tuple)
                and value
                and all(isinstance(item, Table) for item in value)
            ):
                continue
            lines.append(f"{format_key(key)} = {_inline(value)}")
            if not prefix and key == "schema" and index == 0:
                lines.append("")
        for key, value in entries:
            path = (*prefix, key)
            name = ".".join(map(format_key, path))
            if isinstance(value, Table):
                emit(value, path, f"[{name}]")
            elif (
                isinstance(value, tuple)
                and value
                and all(isinstance(item, Table) for item in value)
            ):
                for item in value:
                    emit(table(item), path, f"[[{name}]]")

    emit(document, ())
    return "\n".join(lines).strip() + "\n"
