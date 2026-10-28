"""Bounded native attachment transport; the authenticated state codec owns its contents."""

from __future__ import annotations

import hashlib
import hmac

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import read_json, sequence, table
from plaineda.native.allegro.observation import NativeValue

NAME = "PLAINEDA_STATE_V1"
PREFIX = NAME + "_"
SCHEMA = "plaineda/native-state-parts/1"
MAX_BYTES = 8_000_000
PART_BYTES = 400_000
MAX_PARTS = MAX_BYTES // PART_BYTES
LEGACY_BYTES = 500_000


def invalid() -> PlainEDAError:
    return PlainEDAError(
        "INVALID_NATIVE_STATE", "Invalid or incomplete owned attachment transport."
    )


def resolve(main: NativeValue, observed_parts: NativeValue) -> str | None:
    if observed_parts is not None and not isinstance(observed_parts, tuple):
        raise invalid()
    if main is None:
        if observed_parts:
            raise invalid()
        return None
    if not isinstance(main, str) or not main.isascii() or not 0 < len(main) <= LEGACY_BYTES:
        raise invalid()
    header = table(read_json(main))
    if header.get("schema") != SCHEMA:
        if observed_parts:
            raise invalid()
        return main
    if {key for key, _ in header.entries} != {"schema", "bytes", "sha256", "parts"}:
        raise invalid()
    total, digest = header.get("bytes"), header.get("sha256")
    declared = sequence(header.require("parts"))
    if type(total) is not int or not PART_BYTES < total <= MAX_BYTES:
        raise invalid()
    if not isinstance(digest, str) or not _digest(digest):
        raise invalid()
    if (
        not 2 <= len(declared) <= MAX_PARTS
        or not isinstance(observed_parts, tuple)
        or len(observed_parts) != len(declared)
    ):
        raise invalid()
    acquired: dict[str, str] = {}
    for row in observed_parts:
        if not isinstance(row, tuple) or len(row) != 2:
            raise invalid()
        name, payload = row
        if (
            not isinstance(name, str)
            or name in acquired
            or not isinstance(payload, str)
            or not payload.isascii()
            or not 0 < len(payload) <= PART_BYTES
        ):
            raise invalid()
        acquired[name] = payload
    if len(acquired) != len(declared):
        raise invalid()
    assembled: list[str] = []
    for index, raw in enumerate(declared):
        row = table(raw)
        name, size, checksum = row.get("name"), row.get("bytes"), row.get("sha256")
        expected_name = f"{PREFIX}P{index:03d}"
        expected_size = min(PART_BYTES, total - PART_BYTES * index)
        if (
            {key for key, _ in row.entries} != {"name", "bytes", "sha256"}
            or name != expected_name
            or type(size) is not int
            or size != expected_size
            or not isinstance(checksum, str)
            or not _digest(checksum)
            or expected_name not in acquired
        ):
            raise invalid()
        payload = acquired[expected_name]
        if len(payload) != size or not hmac.compare_digest(
            checksum, hashlib.sha256(payload.encode("ascii")).hexdigest()
        ):
            raise invalid()
        assembled.append(payload)
    result = "".join(assembled)
    if len(result) != total or not hmac.compare_digest(
        digest, hashlib.sha256(result.encode("ascii")).hexdigest()
    ):
        raise invalid()
    return result


def _digest(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)
