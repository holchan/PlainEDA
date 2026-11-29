"""Read the explicitly bounded passive RC subset without invoking a solver."""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import NoReturn, cast

from plaineda.analysis.model import (
    Capacitor,
    CircuitScalar,
    ParsedCircuit,
    Resistor,
    VoltageVector,
)
from plaineda.core.diagnostics import PlainEDAError

_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_ELEMENT_VALUE: re.Pattern[str] = re.compile(rf"(?P<number>{_NUMBER})(?P<suffix>[A-Za-z]*)\Z")
_VECTOR: re.Pattern[str] = re.compile(
    r"V\([ \t]*([^,\s]+)[ \t]*,[ \t]*([^,\s]+)[ \t]*\)\Z", re.IGNORECASE | re.ASCII
)
_NODE: re.Pattern[str] = re.compile(r"[A-Za-z0-9_.$!#%?\[\]-]+\Z")
_SPICE_SCALE: dict[str, tuple[int, int]] = {
    "": (1, 0),
    "t": (1, 12),
    "g": (1, 9),
    "meg": (1, 6),
    "k": (1, 3),
    "m": (1, -3),
    "u": (1, -6),
    "n": (1, -9),
    "p": (1, -12),
    "f": (1, -15),
    "mil": (254, -7),
}
_COMPETING_DIRECTIVES = frozenset(
    {
        ".AC",
        ".DC",
        ".FOUR",
        ".MEAS",
        ".NOISE",
        ".OP",
        ".OPTIONS",
        ".PRINT",
        ".PROBE",
        ".SAVE",
        ".SENS",
        ".TF",
        ".TRAN",
    }
)


def _location(path: Path, line: int | None = None) -> str:
    return str(path) if line is None else f"{path}:line {line}"


def _fail(
    code: str,
    message: str,
    path: Path,
    line: int | None = None,
    remedy: str = "",
) -> NoReturn:
    raise PlainEDAError(code, message, _location(path, line), remedy)


def _decimal(token: str, path: Path, line: int, *, positive: bool = False) -> Decimal:
    try:
        value = Decimal(token)
    except InvalidOperation as exc:
        raise PlainEDAError(
            "CIRCUIT_VALUE_INVALID",
            "A circuit value must be a finite decimal literal.",
            _location(path, line),
            "Use a finite decimal or scientific literal with a supported SPICE suffix.",
        ) from exc
    _check_decimal(value, path, line)
    if positive and value <= 0:
        _fail(
            "CIRCUIT_VALUE_NOT_POSITIVE",
            "Passive resistor and capacitor values must be positive.",
            path,
            line,
            "Give the device a positive literal value.",
        )
    return value


def _check_decimal(value: Decimal, path: Path, line: int) -> None:
    if not value.is_finite():
        _fail("NONFINITE_CIRCUIT_VALUE", "Circuit values must be finite.", path, line)
    if len(value.as_tuple().digits) > 128 or abs(value.adjusted()) > 100:
        _fail(
            "CIRCUIT_VALUE_OUT_OF_RANGE",
            "Circuit values must use a bounded decimal literal.",
            path,
            line,
        )


def _scale(value: Decimal, coefficient: int, exponent: int, path: Path, line: int) -> Decimal:
    sign, digits, source_exponent = value.as_tuple()
    magnitude = int("".join(str(digit) for digit in digits) or "0") * coefficient
    scaled_digits = tuple(int(digit) for digit in str(magnitude))
    result = Decimal((sign, scaled_digits, cast(int, source_exponent) + exponent))
    _check_decimal(result, path, line)
    return result


def _spice_value(token: str, path: Path, line: int, *, positive: bool = False) -> CircuitScalar:
    match = _ELEMENT_VALUE.fullmatch(token)
    if match is None:
        _fail(
            "CIRCUIT_VALUE_INVALID",
            "Use a literal decimal or scientific value with a supported SPICE suffix.",
            path,
            line,
            "Remove expressions, parameters, and trailing unit text.",
        )
    suffix = match.group("suffix").casefold()
    scale = _SPICE_SCALE.get(suffix)
    if scale is None:
        _fail(
            "CIRCUIT_SUFFIX_UNSUPPORTED",
            f"SPICE suffix {match.group('suffix')!r} is outside the supported literal grammar.",
            path,
            line,
        )
    value = _scale(_decimal(match.group("number"), path, line), scale[0], scale[1], path, line)
    if positive and value <= 0:
        _fail(
            "CIRCUIT_VALUE_NOT_POSITIVE",
            "Passive resistor and capacitor values must be positive.",
            path,
            line,
            "Give the device a positive literal value.",
        )
    return CircuitScalar(token, value)


def normalize_node(value: str, path: Path, line: int | None = None) -> str:
    if not _NODE.fullmatch(value):
        _fail("CIRCUIT_NODE_INVALID", f"Invalid SPICE node {value!r}.", path, line)
    return "0" if value == "0" else value.casefold()


def parse_voltage_vector(value: str, path: Path, index: int) -> VoltageVector:
    match = _VECTOR.fullmatch(value.strip(" \t"))
    if match is None:
        raise PlainEDAError(
            "SAVE_VECTOR_INVALID",
            "A saved circuit vector must be an explicit signed V(positive,negative) expression.",
            f"{path}:save[{index}]",
            "Use a vector such as V(out,0); exchange its operands to reverse the sign.",
        )
    try:
        positive = normalize_node(match.group(1), path)
        negative = normalize_node(match.group(2), path)
    except PlainEDAError as exc:
        diagnostic = exc.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            f"{path}:save[{index}]",
            diagnostic.remedy,
            diagnostic.report_path,
        ) from exc
    return VoltageVector(value, positive, negative)


def physical_lines(raw: bytes) -> tuple[bytes, ...]:
    """Retain circuit bytes split only at CRLF, CR or LF terminators."""
    return tuple(raw.splitlines(keepends=True))


def validate_circuit_text(
    lines: tuple[bytes, ...], path: Path, *, encoding_code: str = "CIRCUIT_ENCODING_UNSUPPORTED"
) -> None:
    """Refuse invalid UTF-8 and prohibited controls at their physical source line."""
    for line, raw in enumerate(lines, 1):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PlainEDAError(
                encoding_code,
                "The bounded RC reader accepts UTF-8 circuit text.",
                _location(path, line),
                "Save the literal RC deck as UTF-8 text.",
            ) from exc
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]", text):
            _fail(
                "CIRCUIT_DECK_INVALID",
                "The circuit contains an unsupported text control.",
                path,
                line,
                "Remove the text control; use printable UTF-8, tabs and CR/LF line endings.",
            )


def parse_circuit(raw: bytes, path: Path) -> ParsedCircuit:
    physical = physical_lines(raw)
    validate_circuit_text(physical, path)
    if not physical:
        _fail("CIRCUIT_TITLE_REQUIRED", "A SPICE title line is required.", path, 1)
    title = physical[0].decode("utf-8").rstrip("\r\n")
    if not title.strip():
        _fail("CIRCUIT_TITLE_REQUIRED", "A nonempty SPICE title line is required.", path, 1)

    devices: list[tuple[str, list[str], int]] = []
    end_indexes: list[int] = []
    ended = False
    for index, physical_line in enumerate(physical[1:], start=1):
        source_line = physical_line.decode("utf-8").rstrip("\r\n")
        stripped = source_line.strip()
        line_number = index + 1
        if not stripped or stripped.startswith("*"):
            continue
        if ended:
            _fail(
                "CIRCUIT_END_NOT_FINAL",
                "The single .END statement must be the final circuit statement.",
                path,
                line_number,
            )
        words = stripped.split()
        first = words[0]
        if first.startswith("."):
            directive = first.upper()
            if directive in {".INCLUDE", ".LIB"}:
                _fail(
                    "UNSUPPORTED_CIRCUIT_DEPENDENCY",
                    f"{directive} introduces an unsupported transitive circuit dependency.",
                    path,
                    line_number,
                    "Inline the supported passive RC devices and remove external dependencies.",
                )
            if directive in _COMPETING_DIRECTIVES:
                _fail(
                    "COMPETING_ANALYSIS_DIRECTIVE",
                    f"{directive} competes with the study-owned transient plan.",
                    path,
                    line_number,
                    "Remove the deck directive; the study supplies the effective analysis "
                    "directives.",
                )
            if directive == ".END":
                if len(words) != 1:
                    _fail("CIRCUIT_END_INVALID", ".END takes no arguments.", path, line_number)
                ended = True
                end_indexes.append(index)
                continue
            _fail(
                "UNSUPPORTED_CIRCUIT_DIRECTIVE",
                f"Circuit directive {first!r} is outside the bounded passive RC subset.",
                path,
                line_number,
            )
        device = first[0].upper() if first else ""
        if device not in {"R", "C"}:
            _fail(
                "UNSUPPORTED_CIRCUIT_DEVICE",
                f"Circuit device {first!r} is outside the passive RC subset.",
                path,
                line_number,
            )
        devices.append((device, words, line_number))

    if not ended:
        _fail(
            "CIRCUIT_END_REQUIRED",
            "A supported RC deck requires one final .END statement.",
            path,
            len(physical),
        )
    if len(end_indexes) != 1:
        _fail("CIRCUIT_END_INVALID", "A supported RC deck has exactly one .END.", path)
    if (
        len(devices) != 2
        or sum(item[0] == "R" for item in devices) != 1
        or sum(item[0] == "C" for item in devices) != 1
    ):
        _fail(
            "RC_TOPOLOGY_UNSUPPORTED",
            "The supported deck contains exactly one resistor and one capacitor.",
            path,
            remedy="Use one positive resistor and one positive linear capacitor in parallel "
            "to node 0.",
        )

    names: set[str] = set()
    resistor: Resistor | None = None
    capacitor: Capacitor | None = None
    for device, words, line_number in devices:
        expected = 4 if device == "R" else 5
        if len(words) != expected:
            _fail(
                "CIRCUIT_DEVICE_SYNTAX",
                f"{device} devices in this profile require {expected} fields.",
                path,
                line_number,
                "Use a name, two nodes, one literal value, and IC=literal for a capacitor.",
            )
        name = words[0]
        if len(name) < 2 or not name[1:].replace("_", "a").isalnum():
            _fail(
                "CIRCUIT_DEVICE_NAME_INVALID", "Use a natural SPICE device name.", path, line_number
            )
        folded_name = name.casefold()
        if folded_name in names:
            _fail("DUPLICATE_CIRCUIT_DEVICE", f"Device {name!r} is repeated.", path, line_number)
        names.add(folded_name)
        positive = normalize_node(words[1], path, line_number)
        negative = normalize_node(words[2], path, line_number)
        if device == "R":
            resistor = Resistor(
                name,
                positive,
                negative,
                _spice_value(words[3], path, line_number, positive=True),
            )
        else:
            key, separator, initial = words[4].partition("=")
            if not separator or key.casefold() != "ic" or not initial:
                _fail(
                    "CAPACITOR_IC_REQUIRED",
                    "The supported linear capacitor needs one explicit IC=literal value.",
                    path,
                    line_number,
                )
            capacitor = Capacitor(
                name,
                positive,
                negative,
                _spice_value(words[3], path, line_number, positive=True),
                _spice_value(initial, path, line_number),
            )

    if resistor is None or capacitor is None:
        _fail("RC_TOPOLOGY_UNSUPPORTED", "The RC devices could not be resolved.", path)
    resistor_nodes = {resistor.positive, resistor.negative}
    capacitor_nodes = {capacitor.positive, capacitor.negative}
    if (
        "0" not in resistor_nodes
        or "0" not in capacitor_nodes
        or len(resistor_nodes) != 2
        or len(capacitor_nodes) != 2
        or resistor_nodes != capacitor_nodes
    ):
        _fail(
            "RC_TOPOLOGY_UNSUPPORTED",
            "The resistor and capacitor must be in parallel from one observed node to ground "
            "node 0.",
            path,
            remedy="Connect both passive devices across the same non-ground node and node 0.",
        )
    observed_node = next(node for node in resistor_nodes if node != "0")
    line_bytes = physical[end_indexes[0]]
    line_ending = (
        b"\r\n"
        if line_bytes.endswith(b"\r\n")
        else b"\n"
        if line_bytes.endswith(b"\n")
        else b"\r"
        if line_bytes.endswith(b"\r")
        else b"\n"
    )
    return ParsedCircuit(
        title,
        observed_node,
        resistor,
        capacitor,
        end_indexes[0],
        line_ending,
        next(line for device, _, line in devices if device == "R"),
        next(line for device, _, line in devices if device == "C"),
    )


def validate_vectors(vectors: tuple[VoltageVector, ...], nodes: frozenset[str], path: Path) -> None:
    seen: set[tuple[str, str]] = set()
    for index, vector in enumerate(vectors):
        key = (vector.positive, vector.negative)
        if vector.positive not in nodes or vector.negative not in nodes:
            raise PlainEDAError(
                "SAVE_NODE_NOT_FOUND",
                f"Saved vector {vector.authored!r} names a node not present in the circuit.",
                f"{path}:save[{index}]",
                "Select existing nodes from the resolved circuit semantics.",
            )
        if key in seen:
            raise PlainEDAError(
                "DUPLICATE_SAVE_VECTOR",
                f"Saved vector {vector.authored!r} duplicates an equivalent signed request.",
                f"{path}:save[{index}]",
                "Keep one vector for each signed node pair; reverse its operands only when the "
                "opposite sign is intended.",
            )
        seen.add(key)


def plan_circuit(circuit: ParsedCircuit, raw: bytes, *, directives: tuple[str, ...]) -> bytes:
    """Insert already selected directives into an immutable deck byte sequence."""
    lines = physical_lines(raw)
    if circuit.end_line >= len(lines):
        raise PlainEDAError("CIRCUIT_PLAN_INVALID", "The parsed .END line is no longer present.")
    current_end = lines[circuit.end_line].rstrip(b"\r\n").decode("utf-8", errors="strict")
    if current_end.strip().casefold() != ".end":
        raise PlainEDAError("CIRCUIT_PLAN_INVALID", "The parsed .END statement changed.")
    inserted = b"".join(item.encode("ascii") + circuit.line_ending for item in directives)
    return b"".join((*lines[: circuit.end_line], inserted, *lines[circuit.end_line :]))
