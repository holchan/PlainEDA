"""Encode SKILL literals and parse data without evaluating native code."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import TextIO

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import decimal_text, number


@dataclass(frozen=True)
class Symbol:
    name: str


@dataclass(frozen=True)
class NativeHandle:
    value: str


@dataclass(frozen=True)
class ByteString:
    """Native string octets with no assumed legacy character encoding."""

    data: bytes


type SkillValue = (
    str | int | Decimal | Symbol | NativeHandle | ByteString | tuple[SkillValue, ...] | None
)

RECORD_LIMIT = 32_000_000
FRAME_LIMIT = 512_000_000


def string(value: str) -> str:
    """Quote text without stripping author data or permitting code injection."""
    if any(ord(c) < 32 and c not in "\n\r\t" or ord(c) == 127 for c in value):
        raise PlainEDAError("INVALID_NATIVE_STRING", "Unsupported control character in text.")
    return (
        '"'
        + value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        + '"'
    )


def byte_string(value: bytes) -> str:
    """Construct exact octets through SKILL escapes, without a guessed codec."""
    if any(byte < 32 and byte not in (9, 10, 13) or byte == 127 for byte in value):
        raise PlainEDAError("INVALID_NATIVE_STRING", "Unsupported control byte in text.")
    escaped = {9: "\\t", 10: "\\n", 13: "\\r", 34: '\\"', 92: "\\\\"}
    return (
        '"'
        + "".join(
            f"\\{byte:03o}" if byte >= 128 else escaped.get(byte, chr(byte)) for byte in value
        )
        + '"'
    )


def literal(value: SkillValue) -> str:
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "t" if value else "nil"
    if isinstance(value, str):
        return string(value)
    if isinstance(value, ByteString):
        return byte_string(value.data)
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Symbol):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_?]*", value.name):
            raise PlainEDAError("INVALID_NATIVE_SYMBOL", "Invalid native symbol.")
        return "'" + value.name
    if isinstance(value, NativeHandle):
        raise PlainEDAError("EPHEMERAL_HANDLE", "Native handles cannot be serialized as source.")
    return "(list " + " ".join(literal(item) for item in value) + ")"


def parse(text: str) -> SkillValue:
    """Read one bounded native data expression, rejecting trailing or incomplete data."""
    if len(text) > RECORD_LIMIT:
        raise PlainEDAError("NATIVE_RECORD_TOO_LARGE", "Native record exceeds the parser limit.")
    position = 0

    def read(depth: int) -> SkillValue:
        nonlocal position
        if depth > 128:
            raise PlainEDAError("NATIVE_NESTING_LIMIT", "Native data is nested too deeply.")
        while position < len(text) and text[position].isspace():
            position += 1
        if position == len(text):
            raise PlainEDAError("TRUNCATED_NATIVE_DATA", "Incomplete native expression.")
        token = text[position]
        position += 1
        if token == "(":
            items: list[SkillValue] = []
            while True:
                while position < len(text) and text[position].isspace():
                    position += 1
                if position == len(text):
                    raise PlainEDAError("TRUNCATED_NATIVE_DATA", "Unclosed native list.")
                if text[position] == ")":
                    position += 1
                    return tuple(items)
                items.append(read(depth + 1))
        if token == '"':
            parts = bytearray()
            while position < len(text):
                char = text[position]
                position += 1
                if char == '"':
                    try:
                        return parts.decode("utf-8")
                    except UnicodeDecodeError:
                        return ByteString(bytes(parts))
                if char == "\\":
                    if position == len(text):
                        break
                    char = text[position]
                    position += 1
                    if char in "01234567":
                        octal = char
                        while position < len(text) and len(octal) < 3:
                            if text[position] not in "01234567":
                                break
                            octal += text[position]
                            position += 1
                        byte = int(octal, 8)
                        if byte > 255:
                            raise PlainEDAError(
                                "INVALID_NATIVE_ESCAPE", "Octal escape exceeds one byte."
                            )
                        parts.append(byte)
                        continue
                    escapes = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
                    if char not in escapes:
                        raise PlainEDAError("INVALID_NATIVE_ESCAPE", f"Unknown escape \\{char}.")
                    char = escapes[char]
                parts.extend(char.encode("utf-8"))
            raise PlainEDAError("TRUNCATED_NATIVE_DATA", "Unclosed native string.")
        if token == ")":
            raise PlainEDAError("INVALID_NATIVE_DATA", "Unexpected closing parenthesis.")
        start = position - 1
        while position < len(text) and not text[position].isspace() and text[position] not in "()":
            position += 1
        atom = text[start:position]
        if atom == "nil":
            return None
        if re.fullmatch(r"[+-]?\d+", atom):
            return int(atom)
        if re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", atom):
            return number(atom)
        if re.fullmatch(r"dbid:[0-9A-Fa-f]+", atom):
            return NativeHandle(atom)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_?:.-]*", atom):
            raise PlainEDAError("INVALID_NATIVE_DATA", f"Invalid native atom {atom!r}.")
        return Symbol(atom)

    result = read(0)
    if text[position:].strip():
        raise PlainEDAError("EXTRA_NATIVE_DATA", "Trailing data after native expression.")
    return result


def parse_frame(
    stream: TextIO,
    *,
    record_limit: int = RECORD_LIMIT,
    frame_limit: int = FRAME_LIMIT,
) -> Iterator[SkillValue]:
    """Read members of one framed list with bounded, independent record parsing.

    Native inventories can exceed the single-expression limit through many small
    object records. The frame is consumed completely; neither an early completion
    marker nor a newline inside a quoted string can conceal trailing content.
    """
    if not 0 < record_limit <= RECORD_LIMIT or frame_limit < record_limit:
        raise ValueError("Invalid native frame limits.")
    delimiters = re.compile(r'[()"]')
    quoted_delimiters = re.compile(r'["\\]')
    atom_end = re.compile(r"[\s()]")
    mode = ""
    opened = closed = quoted = escaped = False
    depth = total = size = 0
    parts: list[str] = []
    while chunk := stream.read(65_536):
        total += len(chunk)
        if total > frame_limit:
            raise PlainEDAError("NATIVE_FRAME_TOO_LARGE", "Native frame exceeds its limit.")
        position = 0
        while position < len(chunk):
            if closed:
                if chunk[position:].strip():
                    raise PlainEDAError("EXTRA_NATIVE_DATA", "Trailing data after native frame.")
                break
            if not mode:
                while position < len(chunk) and chunk[position].isspace():
                    position += 1
                if position == len(chunk):
                    break
                token = chunk[position]
                if not opened:
                    if token != "(":
                        raise PlainEDAError("INVALID_NATIVE_DATA", "Expected a native frame.")
                    opened = True
                    position += 1
                    continue
                if token == ")":
                    closed = True
                    position += 1
                    continue
                mode = "list" if token == "(" else "string" if token == '"' else "atom"
                depth = 1 if mode == "list" else 0
                quoted = mode == "string"
                escaped = False
                start = position
                position += 1
            else:
                start = position
            complete = False
            if mode == "atom":
                end = atom_end.search(chunk, position)
                position = end.start() if end else len(chunk)
                complete = end is not None
            else:
                while position < len(chunk):
                    if escaped:
                        escaped = False
                        position += 1
                        continue
                    match = (quoted_delimiters if quoted else delimiters).search(chunk, position)
                    if match is None:
                        position = len(chunk)
                        break
                    token = match.group()
                    position = match.end()
                    if quoted:
                        if token == "\\":
                            escaped = True
                        else:
                            quoted = False
                            if mode == "string":
                                complete = True
                                break
                    elif token == '"':
                        quoted = True
                    elif token == "(":
                        depth += 1
                        if depth > 129:
                            raise PlainEDAError(
                                "NATIVE_NESTING_LIMIT", "Native data is nested too deeply."
                            )
                    else:
                        depth -= 1
                        if depth == 0:
                            complete = True
                            break
            size += position - start
            if size > record_limit:
                raise PlainEDAError("NATIVE_RECORD_TOO_LARGE", "Native record exceeds its limit.")
            parts.append(chunk[start:position])
            if complete:
                value = parse("".join(parts))
                parts.clear()
                size = 0
                mode = ""
                yield value
    if not opened or not closed or mode:
        raise PlainEDAError("TRUNCATED_NATIVE_DATA", "Incomplete native frame.")


def one_handle(value: SkillValue, *, pair: bool = False) -> NativeHandle:
    """Normalize a documented handle or handle/status return without recursive guessing."""
    if isinstance(value, NativeHandle) and not pair:
        return value
    if pair and isinstance(value, tuple) and len(value) == 2:
        handle, status = value
        if isinstance(handle, NativeHandle) and status is None:
            return handle
    raise PlainEDAError("NATIVE_CREATE_FAILED", "Native creation did not return a valid object.")
