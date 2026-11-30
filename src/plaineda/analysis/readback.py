"""Shared saved-result diagnostics and exact bounded frequency normalization."""

from __future__ import annotations

import re
from decimal import Decimal, DecimalException
from typing import Literal, NotRequired, TypedDict, cast

from plaineda.core.diagnostics import PlainEDAError


class StoredCoordinate(TypedDict):
    value: str
    token: str
    line: int


class CoordinateSeries(TypedDict):
    kind: Literal["ac-print", "touchstone", "csdf-analog", "csdf-digital"]
    unit: Literal["Hz", "s"]
    token_unit: str
    heading_line: int
    quantities: NotRequired[tuple[str, ...]]
    records: list[StoredCoordinate]


def stored_coordinate(value: Decimal, token: str, line: int) -> StoredCoordinate:
    """Preserve the file token and supply a numeric spelling accepted by --at."""
    return {"value": str(value) if value else "0", "token": token, "line": line}


type ResultCode = Literal[
    "RESULT_PRINT_INVALID",
    "RESULT_TOUCHSTONE_INVALID",
    "RESULT_CSDF_INVALID",
    "RESULT_TIME_UNAVAILABLE",
    "RESULT_QUANTITY_UNAVAILABLE",
    "RESULT_FREQUENCY_UNAVAILABLE",
    "RESULT_FREQUENCY_AMBIGUOUS",
    "RESULT_QUERY_INVALID",
]


class ReportError(PlainEDAError):
    """Refuse incomplete report evidence or an unavailable stored measurement."""

    def __init__(
        self,
        line: int,
        message: str,
        code: ResultCode = "RESULT_PRINT_INVALID",
        remedy: str = "Provide a complete supported ASCII AC Print report.",
    ) -> None:
        self.line = line
        super().__init__(code, message, f"line {line}", remedy)


def bounded_frequency(
    token: str, line: int, *, scale_exponent: int = 0, allow_zero: bool = False
) -> Decimal:
    """Bound a normalized frequency; AC callers retain strictly positive coordinates."""
    if len(token) > 160:
        raise ReportError(line, "frequency literal out of range")
    exponent = re.search(r"[eE]([+-]?[0-9]+)$", token)
    if exponent is not None and abs(int(exponent[1])) > 300:
        raise ReportError(line, "frequency literal out of range")
    value = Decimal(token)
    if (
        not value.is_finite()
        or (value < 0 if allow_zero else value <= 0)
        or len(value.as_tuple().digits) > 128
    ):
        raise ReportError(
            line, "expected a positive finite frequency with at most 128 significant digits"
        )
    value = scaled(value, scale_exponent)
    if value and abs(value.adjusted()) > 99:
        raise ReportError(
            line, "expected a positive finite frequency with a decimal order from -99 to 99"
        )
    return value


def scaled(value: Decimal, exponent: int) -> Decimal:
    """Shift a decimal exponent exactly without arithmetic context or rounding."""
    sign, digits, power = value.as_tuple()
    return Decimal((sign, digits, cast(int, power) + exponent))


def parse_frequency(token: str, *, bare_hz: bool = False, allow_zero: bool = False) -> Decimal:
    """Normalize a bounded frequency exactly, independently of caller Decimal settings."""
    grammar = r"([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    match = re.fullmatch(grammar + (r"" if bare_hz else r" +(?:Hz|kHz|MHz|GHz)"), token)
    try:
        if match is not None:
            unit = "Hz" if bare_hz else token.rsplit(" ", 1)[-1]
            return bounded_frequency(
                match[1],
                1,
                scale_exponent={"Hz": 0, "kHz": 3, "MHz": 6, "GHz": 9}[unit],
                allow_zero=allow_zero,
            )
    except (DecimalException, ReportError):
        pass
    raise ReportError(
        1,
        "expected a positive finite frequency and a supported frequency unit",
        "RESULT_FREQUENCY_UNAVAILABLE",
        "Use a frequency such as '1 kHz' with Hz, kHz, MHz or GHz.",
    )
