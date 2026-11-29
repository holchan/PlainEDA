"""Physical quantities in authored analysis studies."""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import cast

from plaineda.analysis.model import Quantity
from plaineda.analysis.source import fail as _fail
from plaineda.analysis.source import location as _location
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, table

_CANONICAL_UNIT = {
    "time": "s",
    "frequency": "Hz",
    "voltage": "V",
    "current": "A",
    "resistance": "ohm",
    "temperature": "degC",
}
_QUANTITY = re.compile(
    r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"[ ]+(?P<unit>[A-Za-z]+)\Z"
)
_UNIT_DIMENSION = {
    "s": ("time", 0),
    "ms": ("time", -3),
    "us": ("time", -6),
    "ns": ("time", -9),
    "ps": ("time", -12),
    "Hz": ("frequency", 0),
    "kHz": ("frequency", 3),
    "MHz": ("frequency", 6),
    "GHz": ("frequency", 9),
    "V": ("voltage", 0),
    "mV": ("voltage", -3),
    "A": ("current", 0),
    "mA": ("current", -3),
    "uA": ("current", -6),
    "ohm": ("resistance", 0),
    "kohm": ("resistance", 3),
    "degC": ("temperature", 0),
}


def _scale_decimal(value: Decimal, exponent: int) -> Decimal:
    sign, digits, source_exponent = value.as_tuple()
    return Decimal((sign, digits, cast(int, source_exponent) + exponent))


def parse_quantity(value: Value, path: Path, field: str, dimension: str) -> Quantity:
    if not isinstance(value, str):
        _fail(
            "UNIT_REQUIRED",
            "A physical interval needs a decimal literal and an explicit unit token.",
            path,
            field,
            'Write a quantity such as "5 us".',
        )
    if re.fullmatch(r"[+-]?(?:nan|inf(?:inity)?)[ ]+[A-Za-z]+", value, re.IGNORECASE):
        _fail("NONFINITE_QUANTITY", "Study quantities must be finite.", path, field)
    match = _QUANTITY.fullmatch(value)
    if match is None:
        _fail(
            "INVALID_QUANTITY",
            "Use a finite decimal or scientific literal, one ASCII space, and a case-sensitive "
            "unit token.",
            path,
            field,
            'Write a quantity such as "10 ns".',
        )
    unit = match.group("unit")
    selected = _UNIT_DIMENSION.get(unit)
    if selected is None:
        _fail("UNKNOWN_UNIT", f"Unknown unit token {unit!r}.", path, field)
    if selected[0] != dimension:
        _fail(
            "UNIT_DIMENSION_MISMATCH",
            f"Unit {unit!r} does not describe a {dimension} quantity.",
            path,
            field,
        )
    try:
        number = Decimal(match.group("number"))
    except InvalidOperation as exc:
        raise PlainEDAError(
            "INVALID_QUANTITY", "Quantity value is not a decimal literal.", _location(path, field)
        ) from exc
    if not number.is_finite():
        _fail("NONFINITE_QUANTITY", "Study quantities must be finite.", path, field)
    if len(number.as_tuple().digits) > 128 or abs(number.adjusted()) > 100:
        _fail(
            "QUANTITY_OUT_OF_RANGE",
            "Study quantities need a bounded decimal literal.",
            path,
            field,
        )
    normalized = _scale_decimal(number, selected[1])
    return Quantity(value, normalized, _CANONICAL_UNIT[dimension], match.group("number"), unit)


def quantity_document(quantity: Quantity) -> Table:
    return table(freeze({"value": quantity.value, "unit": quantity.unit}))


def describe_quantity(value: Value) -> str:
    item = table(value)
    return f"{item.require('value')} {item.require('unit')}"
