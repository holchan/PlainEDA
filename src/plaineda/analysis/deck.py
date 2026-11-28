"""Recover study-owned directives while retaining the passive circuit bytes."""

import json
import re
from decimal import Decimal, DecimalException
from pathlib import Path
from typing import NoReturn, cast

from plaineda.analysis.circuit import (
    parse_circuit,
    parse_voltage_vector,
    validate_vectors,
)
from plaineda.analysis.model import VoltageVector
from plaineda.core.diagnostics import PlainEDAError

_TIME = re.compile(
    r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?)([munp]?s?)",
    re.IGNORECASE | re.ASCII,
)
_FACTORS = {"s": 0, "ms": -3, "us": -6, "ns": -9, "ps": -12}


def _fail(
    path: Path, line: int | None, reason: str, code: str = "CIRCUIT_DECK_INVALID"
) -> NoReturn:
    raise PlainEDAError(code, reason, str(path) if line is None else f"{path}:line {line}")


def _time_value(token: str, line: int, path: Path) -> tuple[str, Decimal]:
    match = _TIME.fullmatch(token)
    if match is None:
        _fail(path, line, "unsupported time literal")
    number, suffix = match.groups()
    unit = suffix.lower().rstrip("s") + "s"
    try:
        value = Decimal(number)
        if len(value.as_tuple().digits) > 128 or abs(value.adjusted()) > 100:
            _fail(path, line, "time literal out of range")
        sign, digits, exp = value.as_tuple()
        seconds = Decimal((sign, digits, cast(int, exp) + _FACTORS[unit]))
    except DecimalException:
        _fail(path, line, "time literal out of range")
    return f"{number} {unit}", seconds


def _transient(words: list[str], line: int, path: Path) -> tuple[str, dict[str, str]]:
    skip = words[-1].upper() == "SKIPBP"
    tokens = words[1:-1] if skip else words[1:]
    if len(tokens) != 4:
        _fail(path, line, "explicit print step, stop, no-print time and ceiling required")
    output, stop, start, ceiling = [_time_value(token, line, path) for token in tokens]
    if start[1] != 0:
        _fail(path, line, "nonzero no-print time")
    if not (0 < output[1] <= stop[1] and 0 < ceiling[1] <= stop[1]):
        _fail(path, line, "invalid transient intervals")
    state = "device-initial-conditions" if skip else "equilibrium"
    return state, {"stop": stop[0], "maximum_step": ceiling[0], "output_step": output[0]}


def recover_deck(raw: bytes, path: Path) -> tuple[bytes, bytes]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        line = len(re.findall(rb"\r\n|\r|\n", raw[: error.start])) + 1
        _fail(path, line, "UTF-8 deck required")
    control = re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]", text)
    if control:
        line = len(re.findall(r"\r\n|\r|\n", text[: control.start()])) + 1
        _fail(path, line, "unsupported text control")
    rows = raw.splitlines(keepends=True)
    residual = rows[:1]
    numbered = rows[:1]
    vectors: list[VoltageVector] = []
    print_lines: list[int] = []
    options = False
    settings = None
    end_line = None
    for line, row in enumerate(rows[1:], 2):
        statement = row.decode("utf-8").strip(" \t\r\n")
        words = re.split(r"[ \t]+", statement)
        op = words[0].upper()
        if op in {".INC", ".INCLUDE", ".LIB"}:
            _fail(path, line, "external circuit dependency", "UNSUPPORTED_CIRCUIT_DEPENDENCY")
        if op not in (".OPTIONS", ".TRAN", ".PRINT"):
            residual.append(row)
            numbered.append(row)
            if op == ".END":
                end_line = line
            continue
        if end_line is not None:
            _fail(path, line, "directive after .END")
        numbered.append(b"*" + row[len(row.rstrip(b"\r\n")) :])
        if op == ".OPTIONS":
            if options or [word.upper() for word in words[1:]] != ["NUMDGT=8"]:
                _fail(path, line, "expected one explicit NUMDGT=8")
            options = True
        elif op == ".TRAN":
            if settings is not None:
                _fail(path, line, "multiple transient analyses")
            settings = _transient(words, line, path)
        else:
            parts = re.split(r"[ \t]+", statement, maxsplit=2)
            if len(parts) != 3 or parts[1].upper() != "TRAN":
                _fail(path, line, "expected .PRINT TRAN and one signed voltage")
            try:
                vectors.append(parse_voltage_vector(parts[2], path, len(vectors)))
            except PlainEDAError as error:
                diagnostic = error.diagnostic
                raise PlainEDAError(
                    diagnostic.code, diagnostic.message, f"{path}:line {line}", diagnostic.remedy
                ) from error
            print_lines.append(line)

    circuit = parse_circuit(b"".join(numbered), path)
    for directive, present in (
        (".OPTIONS", options),
        (".TRAN", settings),
        (".PRINT TRAN", vectors),
    ):
        if not present:
            _fail(path, end_line, f"missing explicit {directive}")
    try:
        validate_vectors(tuple(vectors), frozenset({"0", circuit.observed_node}), path)
    except PlainEDAError as error:
        index = int(error.diagnostic.location.rsplit("[", 1)[1].removesuffix("]"))
        raise PlainEDAError(
            error.diagnostic.code,
            error.diagnostic.message,
            f"{path}:line {print_lines[index]}",
            error.diagnostic.remedy,
        ) from error
    if settings is None:
        _fail(path, end_line, "missing explicit .TRAN")
    state, intervals = settings
    manifest = [
        'schema = "plaineda/analysis/1"',
        'kind = "circuit-transient"',
        'circuit = "circuit.cir"',
        f'initial_state = "{state}"',
        "save = " + json.dumps([vector.authored for vector in vectors]),
        "",
        "[time]",
        *(f'{key} = "{value}"' for key, value in intervals.items()),
    ]
    return "\n".join([*manifest, ""]).encode("utf-8"), b"".join(residual)
