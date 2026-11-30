"""Offline readback of explicit common-reference one-port and two-port S RI exports."""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from plaineda.analysis.quantities import decimal_from_rational
from plaineda.analysis.readback import CoordinateSeries, ReportError, scaled, stored_coordinate
from plaineda.core.diagnostics import PlainEDAError

ORDER = ("S11", "S21", "S12", "S22")
UNITS = {"HZ": 0, "KHZ": 3, "MHZ": 6, "GHZ": 9}
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


def invalid(line: int, message: str) -> ReportError:
    """Locate unsupported or malformed export evidence."""
    return ReportError(
        line,
        message,
        "RESULT_TOUCHSTONE_INVALID",
        "Provide a complete ASCII export with 1 or 2 ports and one explicit "
        "common positive R and S RI option.",
    )


def number(token: str, line: int, shift: int = 0) -> Decimal:
    """Read a bounded finite decimal without caller-context arithmetic."""
    if len(token) > 160 or not NUMBER.fullmatch(token):
        raise invalid(line, "invalid decimal token or literal longer than 160 characters")
    exponent = re.search(r"[eE]([+-]?[0-9]+)$", token)
    if exponent and abs(int(exponent[1])) > 300:
        raise invalid(line, "decimal exponent out of range")
    value = Decimal(token)
    if len(value.as_tuple().digits) > 128:
        raise invalid(line, "decimal literal exceeds 128 significant digits")
    value = scaled(value, shift)
    if value and abs(value.adjusted()) > 99:
        raise invalid(line, "normalized decimal order must be from -99 through 99")
    return value


@dataclass(frozen=True)
class Basis:
    line: int
    reference: str
    frequency_unit: str
    labels: tuple[str, ...]
    ports: int


@dataclass(frozen=True)
class Row:
    line: int
    frequency: Decimal
    tokens: tuple[str, ...]


@dataclass(frozen=True)
class Sample:
    network: Network
    quantity: str
    row: Row
    pair_index: int

    @property
    def value(self) -> tuple[str, str]:
        """Retain both original component tokens in real, imaginary order."""
        return self.row.tokens[self.pair_index], self.row.tokens[self.pair_index + 1]

    @property
    def unit(self) -> str:
        """S coefficients are dimensionless."""
        return "1"

    @property
    def at_hz(self) -> str:
        """Expose the exactly normalized stored coordinate."""
        return str(self.row.frequency)

    def document(self) -> dict[str, object]:
        """Project the sample with its immutable basis and byte identity."""
        additions: dict[str, object] = {
            "quantity": self.quantity,
            "unit": self.unit,
            "value": self.value,
            "encoding": "real-imaginary",
            "outgoing_port": int(self.quantity[1]),
            "incident_port": int(self.quantity[2]),
            "frequency_token": self.row.tokens[0],
            "at_hz": self.at_hz,
            "sampling": "stored-export",
            "origin": {
                "data_line": self.row.line,
                "columns": (self.pair_index + 1, self.pair_index + 2),
            },
        }
        return {**self.network.inventory(), **additions}


@dataclass(frozen=True)
class InputImpedance:
    operand: Sample
    port: int
    value: tuple[str, str]
    rounded: tuple[bool, bool]

    def document(self) -> dict[str, object]:
        """Retain the measured diagonal and any applicable matched termination."""
        return {
            **self.operand.network.inventory(),
            "quantity": "input_impedance",
            "sampling": "derived",
            "unit": "ohm",
            "encoding": "real-imaginary",
            "value": self.value,
            "rounded": self.rounded,
            "selected_port": self.port,
            **({"terminated_port": 3 - self.port} if self.operand.network.basis.ports == 2 else {}),
            "at_hz": self.operand.at_hz,
            "frequency_token": self.operand.row.tokens[0],
            "operand": self.operand.document(),
        }


@dataclass(frozen=True)
class Network:
    raw: bytes
    basis: Basis
    rows: tuple[Row, ...]

    @property
    def quantities(self) -> tuple[str, ...]:
        """Expose coefficients in the declared matrix's stored order."""
        return ORDER if self.basis.ports == 2 else ORDER[:1]

    def input_impedance(self, port: int, hz: Decimal) -> InputImpedance:
        """Derive impedance, terminating the other port when one exists."""
        if type(port) is not int or not 1 <= port <= self.basis.ports:
            selection = "1 or 2" if self.basis.ports == 2 else "1"
            raise PlainEDAError(
                "RESULT_QUERY_INVALID",
                f"expected port ordinal {selection}",
                f"line {self.basis.line}",
                f"Select input port {selection}.",
            )
        operand = self.query(f"S{port}{port}", hz)
        real, imaginary = (Fraction(Decimal(token)) for token in operand.value)
        denominator = (1 - real) ** 2 + imaginary**2
        if not denominator:
            raise ReportError(
                operand.row.line,
                "input impedance is singular for reflection 1 + 0j",
                "RESULT_QUANTITY_UNAVAILABLE",
                "Query the stored reflection coefficient instead.",
            )
        reference = Fraction(Decimal(self.basis.reference))
        components = (
            reference * (1 - real**2 - imaginary**2) / denominator,
            reference * 2 * imaginary / denominator,
        )
        values: list[str] = []
        flags: list[bool] = []
        for name, component in zip(("real", "imaginary"), components, strict=True):
            try:
                value, rounded = decimal_from_rational(component, round_terminating_over_limit=True)
            except PlainEDAError as error:
                raise ReportError(
                    operand.row.line,
                    f"input impedance {name} component is outside reportable numerical range",
                    "RESULT_QUANTITY_UNAVAILABLE",
                    "Query the stored reflection coefficient instead.",
                ) from error
            values.append(str(value))
            flags.append(rounded)
        return InputImpedance(operand, port, (values[0], values[1]), (flags[0], flags[1]))

    def coordinates(self) -> tuple[CoordinateSeries, ...]:
        """List the exact Hz coordinates shared by the matrix coefficients."""
        return (
            CoordinateSeries(
                kind="touchstone",
                unit="Hz",
                token_unit=self.basis.frequency_unit,
                heading_line=self.basis.line,
                quantities=self.quantities,
                records=[stored_coordinate(r.frequency, r.tokens[0], r.line) for r in self.rows],
            ),
        )

    def inventory(self) -> dict[str, object]:
        """Expose only the recorded ordinal basis, labels and stored sample count."""
        return {
            "sha256": hashlib.sha256(self.raw).hexdigest(),
            "quantities": dict.fromkeys(self.quantities, "1"),
            "ports": self.basis.labels or (None,) * self.basis.ports,
            "reference_ohm": self.basis.reference,
            "frequency_unit": self.basis.frequency_unit,
            "samples": len(self.rows),
            "option_line": self.basis.line,
            "matrix_axes": ("outgoing", "incident"),
            "phasor_time_convention": "unspecified",
            "solver_samples": "unknown",
        }

    def query(self, name: str, hz: Decimal) -> Sample:
        """Select an exact stored frequency without interpolation or basis transformation."""
        if name not in self.quantities:
            raise ReportError(
                self.basis.line,
                f"quantity unavailable: {name}",
                "RESULT_QUANTITY_UNAVAILABLE",
                "Select S11, S21, S12 or S22." if self.basis.ports == 2 else "Select S11.",
            )
        if (
            not hz.is_finite()
            or hz < 0
            or len(hz.as_tuple().digits) > 128
            or (hz and abs(hz.adjusted()) > 99)
        ):
            raise ReportError(
                self.basis.line,
                "expected a finite nonnegative frequency in Hz",
                "RESULT_FREQUENCY_UNAVAILABLE",
                "Select a stored frequency.",
            )
        grid = tuple(row.frequency for row in self.rows)
        pos = bisect_left(grid, hz)
        if pos == len(grid) or grid[pos] != hz:
            neighbors = ", ".join(
                str(row.frequency) for row in self.rows[max(0, pos - 1) : pos + 1]
            )
            raise ReportError(
                self.basis.line,
                f"frequency unavailable; neighboring stored Hz: {neighbors}",
                "RESULT_FREQUENCY_UNAVAILABLE",
                "Select an adjacent stored coordinate.",
            )
        return Sample(self, name, self.rows[pos], 1 + 2 * self.quantities.index(name))


def read(raw: bytes, ports: int = 2) -> Network:
    """Validate the entire immutable snapshot before exposing any stored matrix."""
    if type(ports) is not int or ports not in (1, 2):
        raise invalid(1, f"unsupported declared port count {ports!r}; supported counts are 1 and 2")
    if len(raw) > 16 * 1024 * 1024:
        raise invalid(1, "unsupported export size: maximum 16 MiB")
    control = re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", raw)
    if control:
        prefix = raw[: control.start()].replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        raise invalid(1 + prefix.count(b"\n"), "unsupported text control")
    basis: Basis | None = None
    rows: list[Row] = []
    labels: list[str] = []
    flag = False
    for line, data in enumerate(raw.splitlines(), 1):
        try:
            text = data.decode("ascii")
        except UnicodeDecodeError as error:
            raise invalid(line, "expected an ASCII export") from error
        content, _, comment = text.partition("!")
        comment = comment.strip()
        if re.match(r"Port\d+::", comment, re.IGNORECASE):
            index = len(labels) + 1
            if (
                basis
                or content.strip()
                or index > ports
                or not re.fullmatch(rf"Port{index}::\S+", comment)
            ):
                raise invalid(line, "incomplete, late, or out-of-order port label")
            labels.append(comment)
        elif comment.lower().startswith("touchstoneformatflag"):
            if (
                basis
                or content.strip()
                or flag
                or not re.fullmatch(r"TouchstoneFormatFlag\s*=\s*1", comment, re.IGNORECASE)
            ):
                raise invalid(line, "unsupported or repeated export format flag")
            flag = True
        elif re.match(
            r"(?:port\s+impedance|port\s*\[|gamma\b|data is not renormalized|"
            r"modal data|\.diffchannels|mixed.mode)",
            comment,
            re.IGNORECASE,
        ):
            raise invalid(line, "unsupported port or wave basis")
        fields = content.split()
        if not fields:
            continue
        if fields[0] == "#":
            option = tuple(f.upper() for f in fields)
            if (
                basis
                or len(option) != 6
                or option[1] not in UNITS
                or option[2:5] != ("S", "RI", "R")
            ):
                raise invalid(line, "expected one explicit common positive R and S RI option")
            if number(fields[-1], line) <= 0:
                raise invalid(line, "expected a common positive real reference")
            if labels and len(labels) != ports:
                raise invalid(line, "incomplete port labels")
            basis = Basis(line, fields[-1], option[1], tuple(labels), ports)
        else:
            if not basis or len(fields) != 1 + 2 * ports**2:
                pairs = "one RI pair" if ports == 1 else "four RI pairs"
                raise invalid(line, f"expected a frequency and {pairs} after the option")
            hz = number(fields[0], line, UNITS[basis.frequency_unit])
            if hz < 0 or (rows and hz <= rows[-1].frequency):
                raise invalid(line, "frequencies must be nonnegative and strictly increasing")
            for token in fields[1:]:
                number(token, line)
            if len(rows) >= 100000:
                raise invalid(line, "unsupported table size: maximum 100000 samples")
            rows.append(Row(line, hz, tuple(fields)))
    if basis is None or not rows:
        raise invalid(basis.line if basis else 1, f"no complete {ports}-port matrices")
    return Network(raw, basis, tuple(rows))
