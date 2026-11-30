"""Offline reader for the archived PSpice small-signal Print layout."""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from fractions import Fraction
from typing import cast

from plaineda.analysis.readback import (
    CoordinateSeries,
    bounded_frequency,
    scaled,
    stored_coordinate,
)
from plaineda.analysis.readback import (
    ReportError as ReportError,
)
from plaineda.analysis.readback import (
    parse_frequency as parse_frequency,
)
from plaineda.core.document import Table as Document
from plaineda.core.document import freeze, table

type Lines = list[tuple[int, str]]
type Columns = tuple[str, ...]


@dataclass(frozen=True)
class Identity:
    timestamp: str
    backend: str
    profile: str


@dataclass(frozen=True)
class Sweep:
    line: int
    directive: str
    density: int
    start: Decimal
    stop: Decimal


@dataclass(frozen=True)
class PrintRequest:
    columns: Columns
    line: int


@dataclass(frozen=True)
class PrintRow:
    line: int
    frequency: Decimal
    tokens: tuple[str, str, str]


@dataclass(frozen=True)
class Table:
    columns: Columns
    heading: int
    request: int
    rows: tuple[PrintRow, ...]


UNITS = {"IM": "A", "IP": "deg", "VM": "V", "VP": "deg"}
VECTOR = re.compile(r"(?:IM|IP|VM|VP)\([A-Za-z_][A-Za-z_0-9]*\)")
PRINTED = re.compile(r"[+-]?\d\.\d{3}E[+-]\d{2}")
PRINTED_FREQUENCY = re.compile(r"\+?[1-9]\.[0-9]{3}E[+-][0-9]{2}")
HEADER = re.compile(
    r"\*{4} (\d\d/\d\d/\d\d \d\d:\d\d:\d\d) \*+ "
    r"(PSpice (?:16\.6\.0|Lite) \(October 2012\)) \*+(?: ID# (\d+) \*+)?"
)
PROFILE = re.compile(r'\*\* Profile: "([^"]+)"(?:\s+\[(.*)\])?')
SECTION = re.compile(
    r"\*{4}\s+(AC ANALYSIS|SMALL SIGNAL BIAS SOLUTION|NOISE ANALYSIS)\s+"
    r"TEMPERATURE =\s+(-?\d+\.\d+) DEG C"
)
SOLVER_DIAGNOSTIC = re.compile(
    r"^(?:(?:ERROR|FATAL|ABORTED)(?:\s*\([^()]*\))?\s*:|"
    r"CONVERGENCE\s+PROBLEM(?:\s*\([^()]*\))?(?:\s*:)?)(?:\s*.*)?$",
    re.IGNORECASE,
)


def one[T](items: list[T], line: int, description: str) -> T:
    if len(items) != 1:
        raise ReportError(line, f"expected one {description}, found {len(items)}")
    return items[0]


def pages(text: str) -> list[Lines]:
    groups: list[Lines] = []
    group: Lines = []
    for number, raw in enumerate(text.split("\n"), 1):
        if "\f" in raw:
            if raw.strip("\r\f") or raw.count("\f") != 1:
                raise ReportError(number, "unsupported page break")
            if group:
                groups.append(group)
                group = []
        elif raw.strip():
            group.append((number, raw.strip()))
    if group:
        groups.append(group)
    return groups


def sweep_hz(token: str, line: int) -> Decimal:
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(k?)", token, re.IGNORECASE)
    if not match:
        raise ReportError(line, "unsupported sweep frequency")
    value = bounded_frequency(match[1], line, scale_exponent=3 if match[2] else 0)
    if match[2]:
        sign, digits, power = Decimal(match[1]).as_tuple()
        return Decimal((sign, digits + (0, 0, 0), cast(int, power)))
    return value


def read_deck(body: Lines) -> tuple[Sweep, tuple[PrintRequest, ...]]:
    if body[-1][1] != ".END" or sum(s == ".END" for _, s in body) != 1:
        raise ReportError(body[-1][0], "incomplete or repeated circuit description")
    for n, s in body:
        if s.startswith(".") and s.split()[0].upper() not in {
            ".AC",
            ".PRINT",
            ".LIB",
            ".OPTIONS",
            ".PROBE64",
            ".INC",
            ".NOISE",
            ".END",
        }:
            raise ReportError(n, "unsupported directive in circuit description")
    line, directive = one(
        [(n, s) for n, s in body if re.match(r"\.AC\b", s, re.IGNORECASE)],
        body[0][0],
        ".AC directive",
    )
    match = re.fullmatch(r"\.AC\s+DEC\s+([1-9]\d*)\s+(\S+)\s+(\S+)", directive, re.IGNORECASE)
    if not match:
        raise ReportError(line, "expected a DEC sweep")
    if len(match[1]) > 5 or int(match[1]) > 10000:
        raise ReportError(line, "unsupported sweep density: maximum 10000 points per decade")
    density, start, stop = int(match[1]), sweep_hz(match[2], line), sweep_hz(match[3], line)
    if stop < start:
        raise ReportError(line, "descending sweep")
    requests: dict[Columns, int] = {}
    for i, (n, s) in enumerate(body):
        if not re.match(r"\.PRINT\b", s, re.IGNORECASE):
            continue
        if not re.fullmatch(r"\.PRINT\s+AC", s, re.IGNORECASE):
            raise ReportError(n, "unsupported Print request")
        expressions: list[str] = []
        for operand_line, operand in body[i + 1 :]:
            if not operand.startswith("+"):
                break
            node = re.fullmatch(r"\+\s*(V[MP])\(\[([A-Za-z_]\w*)\]\)", operand)
            expr = f"{node[1]}({node[2]})" if node else operand[1:].strip()
            if not VECTOR.fullmatch(expr) or (expr.startswith("V") and not node):
                raise ReportError(operand_line, "unsupported Print operand")
            expressions.append(expr)
        if len(expressions) != 2 or len(set(expressions)) != 2:
            raise ReportError(n, "expected two distinct Print columns")
        pair = tuple(expressions)
        if any(set(pair) & set(previous) for previous in requests):
            raise ReportError(n, "ambiguous Print operand")
        requests[pair] = n
    if len(requests) != 2:
        raise ReportError(line, "expected two AC Print requests")
    return Sweep(line, directive, density, start, stop), tuple(
        PrintRequest(columns, number) for columns, number in requests.items()
    )


def read_table(body: Lines, requests: tuple[PrintRequest, ...], fallback: int) -> Table:
    if not body:
        raise ReportError(fallback, "missing FREQ heading")
    line, title = body[0]
    heading = re.fullmatch(r"FREQ\s+(.+)", title)
    if not heading:
        raise ReportError(line, "missing FREQ heading")
    names = tuple(VECTOR.findall(heading[1]))
    if "".join(names) != re.sub(r"\s+", "", heading[1]) or names not in {
        request.columns for request in requests
    }:
        raise ReportError(line, "columns disagree with echoed Print request")
    rows: list[PrintRow] = []
    if len(body) > 100001:
        raise ReportError(line, "unsupported table size: maximum 100000 samples")
    previous = Decimal(0)
    for n, row in body[1:]:
        values = row.split()
        if len(values) != 3 or not all(PRINTED.fullmatch(value) for value in values):
            raise ReportError(n, "expected three four-significant-digit Print values")
        frequency = Decimal(values[0])
        if frequency <= 0 or frequency < previous:
            raise ReportError(n, "frequencies must be positive and nondecreasing")
        if not PRINTED_FREQUENCY.fullmatch(values[0]):
            raise ReportError(n, "expected a normalized four-significant-digit frequency")
        for name, token in zip(names, values[1:], strict=True):
            if name[1] == "M" and Decimal(token) < 0:
                raise ReportError(n, "negative magnitude")
        rows.append(PrintRow(n, frequency, (values[0], values[1], values[2])))
        previous = frequency
    if not rows:
        raise ReportError(line, "empty AC table")
    request = next(request for request in requests if request.columns == names)
    return Table(names, line, request.line, tuple(rows))


def frequency_interval(frequency: Decimal) -> tuple[Decimal, Decimal]:
    """Return inclusive midpoints to neighboring normalized four-digit values."""
    step = scaled(Decimal(1), cast(int, frequency.as_tuple().exponent))
    preceding_step = step / 10 if frequency.as_tuple().digits == (1, 0, 0, 0) else step
    return frequency - preceding_step / 2, frequency + step / 2


def check_grid(rows: tuple[PrintRow, ...], sweep: Sweep) -> None:
    # An owned context fixes precision, exponent bounds, rounding and traps.
    with localcontext(
        Context(
            prec=160,
            Emin=-1000,
            Emax=1000,
            rounding=ROUND_HALF_EVEN,
            capitals=1,
            clamp=0,
            flags=[],
            traps=[InvalidOperation, DivisionByZero, Overflow],
        )
    ):
        for index, row in enumerate(rows):
            ideal = sweep.start * Decimal(10) ** (Decimal(index) / sweep.density)
            lower, upper = frequency_interval(row.frequency)
            if not lower <= ideal <= upper:
                raise ReportError(row.line, "printed frequency disagrees with DEC grid")
        lower, upper = frequency_interval(rows[-1].frequency)
        if not lower <= sweep.stop <= upper:
            raise ReportError(sweep.line, "missing or different sweep endpoint")
    # f(k) <= stop iff 10**k <= (stop/start)**density, using exact declared operands.
    ratio = Fraction(sweep.stop) / Fraction(sweep.start)
    numerator = ratio.numerator**sweep.density
    denominator = ratio.denominator**sweep.density
    last = denominator * 10 ** (len(rows) - 1)
    if numerator < last:
        low, high = 0, len(rows) - 1
        while low < high:
            middle = (low + high) // 2
            if numerator < denominator * 10**middle:
                high = middle
            else:
                low = middle + 1
        raise ReportError(rows[low].line, "surplus DEC sweep row count: nominal point exceeds stop")
    if numerator >= last * 10:
        raise ReportError(
            sweep.line, "incomplete DEC sweep row count: sweep contains another nominal point"
        )


@dataclass(frozen=True)
class StoredSample:
    report: Report
    quantity: str
    value: str
    unit: str
    at_hz: str
    request_line: int
    heading_line: int
    data_line: int
    column: int

    def document(self) -> Document:
        """Project the stored sample and its immutable report identity for public output."""
        result = self.report.inventory()
        for key, value in (
            ("quantity", self.quantity),
            ("value", self.value),
            ("unit", self.unit),
            ("at_hz", self.at_hz),
            ("sampling", "stored-ac-print"),
        ):
            result = result.with_field(key, value)
        return result.with_field(
            "origin",
            freeze(
                {
                    "request_line": self.request_line,
                    "heading_line": self.heading_line,
                    "data_line": self.data_line,
                    "column": self.column,
                }
            ),
        )


@dataclass(frozen=True)
class Report:
    raw: bytes
    identity: Identity
    temperature: str
    sweep: Sweep
    tables: tuple[Table, ...]

    @property
    def sha256(self) -> str:
        """Identify the exact byte snapshot used for all report observations."""
        return hashlib.sha256(self.raw).hexdigest()

    def coordinates(self) -> tuple[CoordinateSeries, ...]:
        """List the rows of each printed quantity table in file order."""
        return tuple(
            CoordinateSeries(
                kind="ac-print",
                unit="Hz",
                token_unit="Hz",
                heading_line=page.heading,
                quantities=page.columns,
                records=[stored_coordinate(r.frequency, r.tokens[0], r.line) for r in page.rows],
            )
            for page in self.tables
        )

    def inventory(self) -> Document:
        """Expose printed identity, declared sweep and supported saved quantities."""
        return table(
            freeze(
                {
                    "sha256": self.sha256,
                    "profile": self.identity.profile,
                    "backend": self.identity.backend,
                    "printed_timestamp": self.identity.timestamp,
                    "temperature_degC": self.temperature,
                    "sweep": {
                        "directive": self.sweep.directive,
                        "line": self.sweep.line,
                        "points_per_decade": self.sweep.density,
                        "start_hz": str(self.sweep.start),
                        "stop_hz": str(self.sweep.stop),
                        "samples": len(self.tables[0].rows),
                    },
                    "quantities": {
                        name: UNITS[name[:2]] for t in self.tables for name in t.columns
                    },
                }
            )
        )

    def _source(self, name: str) -> Table:
        candidates = [t for t in self.tables if name in t.columns]
        if not candidates:
            raise ReportError(
                self.sweep.line,
                f"quantity unavailable: {name}",
                "RESULT_QUANTITY_UNAVAILABLE",
                "Select an inventoried quantity or obtain a new report saving the quantity.",
            )
        return candidates[0]

    def query(self, name: str, hz: Decimal) -> StoredSample:
        """Select a unique printed coordinate; refuse ambiguity and interpolation."""
        source = self._source(name)
        if (
            not hz.is_finite()
            or hz <= 0
            or len(hz.as_tuple().digits) > 128
            or abs(hz.adjusted()) > 99
        ):
            raise ReportError(
                self.sweep.line,
                "expected a positive finite frequency in Hz",
                "RESULT_FREQUENCY_UNAVAILABLE",
                "Select a positive stored frequency.",
            )
        grid = tuple(row.frequency for row in source.rows)
        pos = bisect_left(grid, hz)
        if pos == len(grid) or grid[pos] != hz:
            neighbors = [row.tokens[0] for row in source.rows[max(0, pos - 1) : pos + 1]]
            raise ReportError(
                source.heading,
                f"frequency unavailable, adjacent printed Hz: {', '.join(neighbors)}",
                "RESULT_FREQUENCY_UNAVAILABLE",
                "Select an adjacent printed frequency or obtain a report saving that point.",
            )
        end = bisect_right(grid, hz)
        if end - pos > 1:
            lines = ", ".join(str(row.line) for row in source.rows[pos:end])
            raise ReportError(
                source.rows[pos].line,
                f"frequency ambiguous for {name}, matching data lines: {lines}",
                "RESULT_FREQUENCY_AMBIGUOUS",
                "Use --line with one matching data line from the requested quantity's table.",
            )
        return self._sample(name, source, source.rows[pos])

    def query_line(self, name: str, line: int) -> StoredSample:
        """Select a positive physical data line in the requested quantity's table."""
        if type(line) is not int or line <= 0:
            raise ReportError(
                self.sweep.line,
                "expected a positive integer data line",
                "RESULT_QUERY_INVALID",
                "Use --coordinates, then --line with a data line in the quantity's table.",
            )
        source = self._source(name)
        for row in source.rows:
            if row.line == line:
                return self._sample(name, source, row)
        raise ReportError(
            line,
            f"line is not a data row for {name}",
            "RESULT_QUERY_INVALID",
            "Use --coordinates, then --line with a data line in the requested quantity's table.",
        )

    def _sample(self, name: str, source: Table, row: PrintRow) -> StoredSample:
        col = source.columns.index(name) + 1
        return StoredSample(
            self,
            name,
            row.tokens[col],
            UNITS[name[:2]],
            row.tokens[0],
            source.request,
            source.heading,
            row.line,
            col + 1,
        )


def read(raw: bytes) -> Report:
    """Validate one immutable byte snapshot of the bounded archived Print layout."""
    if len(raw) > 16 * 1024 * 1024:
        raise ReportError(1, "unsupported report size: maximum 16 MiB")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as error:
        raise ReportError(1 + raw[: error.start].count(b"\n"), "expected ASCII report") from error
    text = text.replace("\r\n", "\n")
    control = re.search(r"[\x00-\x08\x0b\x0d-\x1f\x7f]", text)
    if control:
        raise ReportError(1 + text[: control.start()].count("\n"), "unsupported text control")
    identity: Identity | None = None
    banner_id: str | None = None
    profile_qualifier: str | None = None
    sweep: Sweep | None = None
    requests: tuple[PrintRequest, ...] = ()
    tables: dict[Columns, Table] = {}
    sections: list[str] = []
    temperature: Decimal | None = None
    concluded = False
    noise_pages = 0
    for page in pages(text):
        n, first = page[0]
        banner = HEADER.fullmatch(first)
        profile = PROFILE.fullmatch(page[1][1]) if len(page) > 1 else None
        if not banner or not profile or len(page) < 3:
            raise ReportError(n, "missing report page identity")
        key = Identity(banner[1], banner[2], profile[1])
        if identity and key != identity:
            raise ReportError(n, "foreign report page")
        identity = key
        if banner[3] is not None:
            if banner_id is not None and banner[3] != banner_id:
                raise ReportError(n, "conflicting report ID#")
            banner_id = banner[3]
        if profile[2] is not None:
            qualifier = profile[2].strip()
            if profile_qualifier is not None and qualifier != profile_qualifier:
                raise ReportError(page[1][0], "conflicting profile qualifier")
            profile_qualifier = qualifier
        line, section = page[2]
        details = SECTION.fullmatch(section)
        if not section.startswith("**** "):
            raise ReportError(line, "missing report section")
        kind = details[1] if details else section[4:].strip()
        if details:
            if len(details[2]) > 128:
                raise ReportError(line, "temperature literal out of range")
            observed = Decimal(details[2])
            if temperature is not None and observed != temperature:
                raise ReportError(line, "inconsistent temperature")
            temperature = observed
        elif kind not in {"CIRCUIT DESCRIPTION", "JOB STATISTICS SUMMARY"}:
            raise ReportError(line, "unknown section or missing temperature")
        if concluded and kind != "JOB STATISTICS SUMMARY":
            raise ReportError(line, "unexpected page after conclusion")
        sections.append(kind)
        if len(page) < 4 or not re.fullmatch(r"\*+", page[3][1]):
            raise ReportError(line, "missing section separator")
        body = page[4:]
        for i, (row_line, s) in enumerate(body):
            if SOLVER_DIAGNOSTIC.fullmatch(s):
                raise ReportError(row_line, f"solver failure: {s}")
            if s == "JOB CONCLUDED":
                if concluded or kind != "AC ANALYSIS" or i != len(body) - 1:
                    raise ReportError(row_line, "misplaced completion marker")
                concluded = True
                body = body[:-1]
        if kind == "CIRCUIT DESCRIPTION":
            if sweep or not body:
                raise ReportError(line, "ambiguous circuit description")
            sweep, requests = read_deck(body)
            noise_pages = sum(s.split()[0].upper() == ".NOISE" for _, s in body)
            if noise_pages > 1:
                raise ReportError(line, "multiple noise analyses")
        elif kind == "AC ANALYSIS":
            parsed_table = read_table(body, requests, line)
            names = parsed_table.columns
            if names in tables:
                raise ReportError(line, "repeated AC Print table")
            tables[names] = parsed_table
        elif kind == "JOB STATISTICS SUMMARY":
            if not concluded and len(tables) == 2:
                raise ReportError(line, "incomplete report: missing JOB CONCLUDED")
            if len(body) != 1 or not re.fullmatch(
                r"Total job time \(using Solver 1\)\s*=\s*(?:\d+|\d*\.\d+)", body[0][1]
            ):
                raise ReportError(line, "incomplete job statistics")
    expected = [
        "CIRCUIT DESCRIPTION",
        "SMALL SIGNAL BIAS SOLUTION",
        *(["NOISE ANALYSIS"] * noise_pages),
        "AC ANALYSIS",
        "AC ANALYSIS",
        "JOB STATISTICS SUMMARY",
    ]
    if sections != expected:
        raise ReportError(1, "incomplete or unsupported sequence of pages")
    if not concluded or not sweep or temperature is None or identity is None:
        raise ReportError(1, "incomplete report")
    if set(tables) != {request.columns for request in requests}:
        raise ReportError(sweep.line, "missing requested table")
    first, second = tables.values()
    if tuple(row.frequency for row in first.rows) != tuple(row.frequency for row in second.rows):
        raise ReportError(second.heading, "AC tables have different frequency coordinates")
    check_grid(first.rows, sweep)
    return Report(raw, identity, str(temperature), sweep, tuple(tables.values()))
