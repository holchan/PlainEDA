"""Offline readback of the observed PSpice mixed-signal transient ASCII CSDF layout."""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from plaineda.analysis.readback import CoordinateSeries, ReportError, scaled, stored_coordinate

type Kind = Literal["analog", "digital"]

ANALOG = "0 VOLTSorAMPS;EFLOAT : NODEorBRANCH;NODE"
DIGITAL = "+ STRENGTHandLEVEL;TEXT : NODE;NODE"
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
HEADER = re.compile(r"([A-Z]+)='([^']*)'")
NAME = re.compile(r"'([^']+)'")
REQUIRED = frozenset(
    [
        "SOURCE",
        "VERSION",
        "TITLE",
        "SUBTITLE",
        "TIME",
        "DATE",
        "TEMPERATURE",
        "ANALYSIS",
        "ALLVALUES",
        "COMPLEXVALUES",
        "NODES",
        "SWEEPVAR",
        "SWEEPMODE",
        "XBEGIN",
        "XEND",
        "FORMAT",
        "DGTLDATA",
    ]
)


def invalid(line: int, message: str) -> ReportError:
    """Locate malformed or unsupported saved waveform evidence."""
    return ReportError(
        line,
        message,
        "RESULT_CSDF_INVALID",
        "Provide complete observed ASCII transient CSDF analog and digital sections.",
    )


def number(token: str, line: int, *, scale_exponent: int = 0) -> Decimal:
    """Read a bounded literal and check its exact normalized decimal order."""
    if len(token) > 160 or NUMBER.fullmatch(token) is None:
        raise invalid(line, "invalid decimal token or literal longer than 160 characters")
    exponent = re.search(r"[eE]([+-]?[0-9]+)$", token)
    if exponent and abs(int(exponent[1])) > 300:
        raise invalid(line, "decimal exponent out of range")
    literal = Decimal(token)
    if len(literal.as_tuple().digits) > 128:
        raise invalid(line, "decimal exceeds 128 significant digits")
    value = scaled(literal, scale_exponent)
    if value and abs(value.adjusted()) > 99:
        raise invalid(line, "decimal order outside -99 through 99")
    return value


def parse_time(token: str, *, bare_seconds: bool = False) -> Decimal:
    """Parse an exact nonnegative time with s, ms, us, ns or ps units."""
    parts = token.split(" ")
    literal = token if bare_seconds else parts[0]
    unit = "s" if bare_seconds else parts[-1]
    try:
        if not bare_seconds and (
            len(parts) < 2 or any(parts[1:-1]) or unit not in ("s", "ms", "us", "ns", "ps")
        ):
            raise invalid(1, "unsupported time syntax")
        value = number(
            literal,
            1,
            scale_exponent={"s": 0, "ms": -3, "us": -6, "ns": -9, "ps": -12}[unit],
        )
        if value < 0:
            raise invalid(1, "time outside supported range")
        return value
    except ReportError as error:
        raise ReportError(
            1,
            "expected a finite nonnegative time in seconds"
            if bare_seconds
            else "expected a finite nonnegative time with s, ms, us, ns or ps units",
            "RESULT_TIME_UNAVAILABLE",
            "Select an exact stored time, for example '46 ns'.",
        ) from error


@dataclass(frozen=True)
class HeaderField:
    name: str
    token: str
    line: int
    column: int

    @property
    def value(self) -> str:
        """Use the observed padded header values without changing their tokens."""
        return self.token.strip()


@dataclass(frozen=True)
class Alias:
    name: str
    line: int
    column: int


@dataclass(frozen=True)
class Channel:
    index: int
    aliases: tuple[Alias, ...]
    kind: Kind
    unit: str

    def document(self) -> dict[str, object]:
        """Expose section-local column ownership and each original name location."""
        return {
            "column": self.index,
            "kind": self.kind,
            "unit": self.unit,
            "aliases": tuple(a.name for a in self.aliases),
            "alias_origins": tuple({"line": a.line, "column": a.column} for a in self.aliases),
        }


@dataclass(frozen=True)
class Word:
    token: str
    column_token: str
    line: int
    column: int
    index: int


@dataclass(frozen=True)
class Record:
    line: int
    time_token: str
    time: Decimal
    words: tuple[Word, ...]


@dataclass(frozen=True)
class Section:
    kind: Kind
    line: int
    header: tuple[HeaderField, ...]
    channels: tuple[Channel, ...]
    records: tuple[Record, ...]

    def field(self, name: str) -> HeaderField:
        """Return a validated header field with its source location."""
        return next(field for field in self.header if field.name == name)

    def channel(self, name: str) -> Channel:
        """Resolve an alias case-insensitively only within this section."""
        for channel in self.channels:
            if any(alias.name.casefold() == name.casefold() for alias in channel.aliases):
                return channel
        raise ReportError(
            self.line,
            f"{self.kind} quantity unavailable: {name}",
            "RESULT_QUANTITY_UNAVAILABLE",
            "Select an alias from this section's inventory.",
        )

    def at(self, seconds: Decimal) -> tuple[Record, ...]:
        """Retain every record at an exact stored coordinate in file order."""
        if (
            not seconds.is_finite()
            or seconds < 0
            or len(seconds.as_tuple().digits) > 128
            or (seconds and abs(seconds.adjusted()) > 99)
        ):
            raise ReportError(
                self.line,
                "expected a bounded finite nonnegative time in seconds",
                "RESULT_TIME_UNAVAILABLE",
                "Select an exact stored time.",
            )
        grid = tuple(record.time for record in self.records)
        start, stop = bisect_left(grid, seconds), bisect_right(grid, seconds)
        if start == stop:
            neighbors = ", ".join(
                record.time_token for record in self.records[max(0, start - 1) : start + 1]
            )
            raise ReportError(
                self.line,
                f"{self.kind} time unavailable; neighboring stored seconds: {neighbors}",
                "RESULT_TIME_UNAVAILABLE",
                "Select an adjacent stored coordinate; interpolation is unsupported.",
            )
        return self.records[start:stop]


@dataclass(frozen=True)
class Sample:
    waveform: Waveform
    record: Record
    channel: Channel
    word: Word
    requested: str

    @property
    def value(self) -> str:
        """Return the original stored numeric token."""
        return self.word.token

    def operand(self) -> dict[str, object]:
        """Project the stored word and its exact column/name ownership."""
        return {
            **self.channel.document(),
            "requested": self.requested,
            "token": self.word.token,
            "column_token": self.word.column_token,
            "origin": {"line": self.word.line, "column": self.word.column},
            "basis": "stored",
        }

    def document(self) -> dict[str, object]:
        """Link the stored sample to one immutable report and record."""
        return {
            **self.waveform.inventory(),
            **self.operand(),
            "value": self.value,
            "at_s": str(self.record.time),
            "time_token": self.record.time_token,
            "record_line": self.record.line,
            "sampling": "stored-csdf-analog",
        }


@dataclass(frozen=True)
class Ground:
    """An explicitly requested SPICE reference node, independent of stored columns."""

    value: str = "0"

    def operand(self) -> dict[str, object]:
        """Expose ground as an explicit zero operand rather than a stored sample."""
        return {"requested": "0", "token": "0", "basis": "SPICE ground", "unit": "V"}


def difference(positive: str, negative: str) -> str:
    """Subtract bounded decimal coefficients exactly, independently of Decimal context."""
    left, right = Decimal(positive).as_tuple(), Decimal(negative).as_tuple()
    exponent = min(cast(int, left.exponent), cast(int, right.exponent))

    def coefficient(value: Decimal) -> int:
        sign, digits, power = value.as_tuple()
        return (
            (-1 if sign else 1)
            * int("".join(map(str, digits)))
            * 10 ** (cast(int, power) - exponent)
        )

    value = coefficient(Decimal(positive)) - coefficient(Decimal(negative))
    return str(Decimal((int(value < 0), tuple(map(int, str(abs(value)))), exponent)))


@dataclass(frozen=True)
class VoltageSample:
    waveform: Waveform
    record: Record
    operands: tuple[Sample | Ground, Sample | Ground]

    @property
    def value(self) -> str:
        """Return positive minus negative with no interpolation or physical-pin inference."""
        return difference(self.operands[0].value, self.operands[1].value)

    def document(self) -> dict[str, object]:
        """Mark the ordered subtraction as derived from exact stored-time operands."""
        return {
            **self.waveform.inventory(),
            "value": self.value,
            "unit": "V",
            "at_s": str(self.record.time),
            "time_token": self.record.time_token,
            "record_line": self.record.line,
            "sampling": "derived",
            "method": "positive-minus-negative at stored analog time",
            "operands": tuple(operand.operand() for operand in self.operands),
        }


@dataclass(frozen=True)
class Events:
    waveform: Waveform
    records: tuple[Record, ...]

    def document(self) -> dict[str, object]:
        """Preserve duplicate-time records and their explicit updates in file order."""
        return {
            **self.waveform.inventory(),
            "at_s": str(self.records[0].time),
            "sampling": "stored-csdf-digital-updates",
            "records": tuple(
                {
                    "line": record.line,
                    "time_token": record.time_token,
                    "words": tuple(
                        {
                            **self.waveform.digital.channels[word.index - 1].document(),
                            "token": word.token,
                            "column_token": word.column_token,
                            "origin": {"line": word.line, "column": word.column},
                        }
                        for word in record.words
                    ),
                }
                for record in self.records
            ),
        }


@dataclass(frozen=True)
class Waveform:
    raw: bytes
    analog: Section
    digital: Section

    def coordinates(self) -> tuple[CoordinateSeries, ...]:
        """List section-local #C records, including repeated digital times."""
        return tuple(
            CoordinateSeries(
                kind="csdf-analog" if section.kind == "analog" else "csdf-digital",
                unit="s",
                token_unit="s",
                heading_line=section.line,
                records=[stored_coordinate(r.time, r.time_token, r.line) for r in section.records],
            )
            for section in (self.analog, self.digital)
        )

    def inventory(self) -> dict[str, object]:
        """Expose section-local quantities, coverage, provenance and byte identity."""
        return {
            "sha256": hashlib.sha256(self.raw).hexdigest(),
            "writer": self.analog.field("VERSION").value,
            "solver_samples": "unknown",
            "sections": tuple(
                {
                    "kind": section.kind,
                    "line": section.line,
                    "header": tuple(
                        {
                            "name": field.name,
                            "token": field.token,
                            "line": field.line,
                            "column": field.column,
                        }
                        for field in section.header
                    ),
                    "channels": tuple(channel.document() for channel in section.channels),
                    "records": len(section.records),
                    "updates": sum(len(record.words) for record in section.records),
                    "distinct_times": len({record.time for record in section.records}),
                    "start_s": section.field("XBEGIN").value,
                    "stop_s": section.field("XEND").value,
                }
                for section in (self.analog, self.digital)
            ),
        }

    def query(self, name: str, seconds: Decimal) -> Sample:
        """Read a stored analog voltage, current or power alias at an exact time."""
        channel = self.analog.channel(name)
        (record,) = self.analog.at(seconds)
        word = next(word for word in record.words if word.index == channel.index)
        return Sample(self, record, channel, word, name)

    def voltage(self, positive: str, negative: str, seconds: Decimal) -> VoltageSample:
        """Derive only the explicitly requested ordered voltage difference."""
        (record,) = self.analog.at(seconds)

        def operand(node: str) -> Sample | Ground:
            if node == "0":
                return Ground()
            return self.query(f"V({node})", seconds)

        return VoltageSample(self, record, (operand(positive), operand(negative)))

    def events(self, seconds: Decimal) -> Events:
        """Return explicit digital updates without reconstructing an unstored state."""
        return Events(self, self.digital.at(seconds))


def _header(rows: list[tuple[int, str]]) -> tuple[HeaderField, ...]:
    fields: dict[str, HeaderField] = {}
    for line, text in rows:
        pos = 0
        while pos < len(text):
            if text[pos].isspace():
                pos += 1
                continue
            match = HEADER.match(text, pos)
            if not match:
                raise invalid(line, "invalid header field")
            name, token = match.groups()
            if name not in REQUIRED | {"SERIALNO"}:
                raise invalid(line, f"unsupported header field: {name}")
            if name in fields:
                raise invalid(line, f"repeated header field: {name}")
            fields[name] = HeaderField(name, token, line, pos + 1)
            pos = match.end()
            if pos < len(text) and not text[pos].isspace():
                raise invalid(line, "missing header field delimiter")
    missing = REQUIRED - fields.keys()
    if missing:
        raise invalid(
            rows[0][0] if rows else 1, f"missing header fields: {', '.join(sorted(missing))}"
        )
    return tuple(fields.values())


def _unit(name: str, line: int) -> str:
    match = re.fullmatch(r"(W|I|V[12BCDEHLR]?)\([^()]+\)", name, re.IGNORECASE)
    if not match:
        raise invalid(line, f"unsupported analog quantity: {name}")
    return {"W": "W", "I": "A", "V": "V"}[match[1][0].upper()]


def _channels(rows: list[tuple[int, str]], kind: Kind, count: int) -> tuple[Channel, ...]:
    tokens: list[tuple[str, int, int]] = []
    for line, text in rows:
        pos = 0
        while pos < len(text):
            if text[pos].isspace():
                pos += 1
                continue
            match = NAME.match(text, pos)
            if match:
                tokens.append((match[1], line, pos + 1))
                pos = match.end()
                if pos < len(text) and not text[pos].isspace() and text[pos] != ";":
                    raise invalid(line, "missing alias delimiter")
            elif text[pos] == ";":
                tokens.append((";", line, pos + 1))
                pos += 1
            else:
                raise invalid(line, "expected a quoted channel alias")
    groups: list[list[Alias]] = []
    names: set[str] = set()
    joined = False
    for name, line, column in tokens:
        if name == ";":
            if not groups or joined:
                raise invalid(line, "misplaced alias separator")
            joined = True
            continue
        if name.casefold() in names:
            raise invalid(line, f"ambiguous alias: {name}")
        names.add(name.casefold())
        if not joined:
            groups.append([])
        groups[-1].append(Alias(name, line, column))
        joined = False
    line = rows[-1][0] if rows else 1
    if joined or len(groups) != count:
        raise invalid(line, "alias group count differs from NODES or unfinished alias group")
    channels: list[Channel] = []
    for index, group in enumerate(groups, 1):
        units = {_unit(a.name, a.line) for a in group} if kind == "analog" else {"logic"}
        if len(units) != 1:
            raise invalid(group[0].line, "conflicting analog alias units")
        channels.append(Channel(index, tuple(group), kind, next(iter(units))))
    return tuple(channels)


def _section(rows: list[tuple[int, str]], kind: Kind, header_line: int) -> Section:
    name_index = next((i for i, (_, text) in enumerate(rows) if text.strip() == "#N"), None)
    if name_index is None:
        raise invalid(header_line, f"{kind} section missing #N")
    header = _header(rows[:name_index])
    fields = {field.name: field for field in header}
    expected = {
        "SOURCE": "PSPICE",
        "ANALYSIS": "Transient Analysis",
        "SWEEPVAR": "Time",
        "SWEEPMODE": "VAR_STEP",
        "COMPLEXVALUES": "NO",
        "ALLVALUES": "NO",
        "FORMAT": ANALOG if kind == "analog" else DIGITAL,
        "DGTLDATA": "YES" if kind == "analog" else "NO",
    }
    for key, value in expected.items():
        if fields[key].value != value:
            raise invalid(fields[key].line, f"unsupported {kind} {key}")
    if not fields["TITLE"].value:
        raise invalid(fields["TITLE"].line, "empty title")
    if fields["VERSION"].value != "PSpice 16.2.0 (JUNE 2008)":
        raise invalid(fields["VERSION"].line, "unsupported writer version")
    number(fields["TEMPERATURE"].value, fields["TEMPERATURE"].line)
    node = fields["NODES"]
    if not re.fullmatch(r"[1-9][0-9]{0,3}", node.value) or int(node.value) > 4096:
        raise invalid(node.line, "NODES must be from 1 through 4096")
    count = int(node.value)
    start = number(fields["XBEGIN"].value, fields["XBEGIN"].line)
    stop = number(fields["XEND"].value, fields["XEND"].line)
    if not 0 <= start < stop:
        raise invalid(fields["XBEGIN"].line, "invalid time range")
    i = next(
        (i for i in range(name_index + 1, len(rows)) if rows[i][1].lstrip().startswith("#")),
        len(rows),
    )
    channels = _channels(rows[name_index + 1 : i], kind, count)
    records: list[Record] = []
    while i < len(rows):
        line, text = rows[i]
        match = re.fullmatch(r"\s*#C +([^ ]+) +([1-9][0-9]{0,3})\s*", text)
        if not match:
            raise invalid(line, "expected #C time and count")
        time_token, slots_token = match.groups()
        time = number(time_token, line)
        if not start <= time <= stop or (records and time < records[-1].time):
            raise invalid(line, "time outside range or decreasing")
        if kind == "analog" and records and time == records[-1].time:
            raise invalid(line, "repeated analog time")
        slots = int(slots_token)
        if slots > count or (kind == "analog" and slots != count):
            raise invalid(line, "invalid record count or sparse analog record")
        words: list[Word] = []
        indices: set[int] = set()
        i += 1
        while i < len(rows) and not rows[i][1].lstrip().startswith("#"):
            word_line, text = rows[i]
            for item in re.finditer(r"\S+", text):
                token, sep, column_token = item[0].rpartition(":")
                if not sep or not re.fullmatch(r"[0-9a-fA-F]{1,4}", column_token):
                    raise invalid(word_line, "invalid hexadecimal column token")
                index = int(column_token, 16)
                if not 1 <= index <= count or index in indices:
                    raise invalid(word_line, "duplicate or out-of-range column")
                if kind == "analog":
                    number(token, word_line)
                elif not re.fullmatch(r"\+[0-9]{2}[01XRF]", token):
                    raise invalid(word_line, "unsupported digital word")
                words.append(Word(token, column_token, word_line, item.start() + 1, index))
                indices.add(index)
            i += 1
        if len(words) != slots:
            raise invalid(line, "#C count differs from stored words")
        if len(records) >= 100000:
            raise invalid(line, "unsupported section size: maximum 100000 records")
        records.append(Record(line, time_token, time, tuple(words)))
    if not records or records[0].time != start or records[-1].time != stop:
        raise invalid(header_line, f"{kind} section missing coverage endpoint")
    return Section(kind, header_line, header, channels, tuple(records))


def read(raw: bytes) -> Waveform:
    """Validate an entire immutable ASCII snapshot before serving inventory or samples."""
    raw = bytes(raw)
    if len(raw) > 16 * 1024 * 1024:
        raise invalid(1, "unsupported waveform size: maximum 16 MiB")
    control = re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\xff]", raw)
    if control:
        prefix = raw[: control.start()].replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        raise invalid(1 + prefix.count(b"\n"), "expected ASCII without text controls")
    rows = [
        (line, text)
        for line, text in enumerate(raw.decode("ascii").splitlines(), 1)
        if text.strip()
    ]
    sections: list[Section] = []
    i = 0
    for kind in ("analog", "digital"):
        line = rows[i][0] if i < len(rows) else len(raw.splitlines()) + 1
        if i >= len(rows) or rows[i][1].strip() != "#H":
            raise invalid(line, f"{kind} section missing #H")
        end = next((j for j in range(i + 1, len(rows)) if rows[j][1].strip() == "#;"), None)
        if end is None:
            raise invalid(line, f"{kind} section missing terminator")
        sections.append(_section(rows[i + 1 : end], kind, line))
        i = end + 1
    if i != len(rows):
        raise invalid(rows[i][0], "trailing section or data")
    analog, digital = sections
    for field in analog.header:
        if field.name in {"NODES", "FORMAT", "DGTLDATA"}:
            continue
        other = next((f for f in digital.header if f.name == field.name), None)
        if other is None:
            raise invalid(digital.line, f"section mismatch: {field.name}")
        if field.name in {"TEMPERATURE", "XBEGIN", "XEND"}:
            agrees = Decimal(field.value) == Decimal(other.value)
        else:
            agrees = field.value == other.value
        if not agrees:
            raise invalid(other.line, f"section mismatch: {field.name}")
    if {f.name for f in analog.header} != {f.name for f in digital.header}:
        raise invalid(digital.line, "section header field mismatch")
    return Waveform(raw, analog, digital)
