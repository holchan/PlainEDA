"""Research-only reader for one observed Allegro 25.1 S010 DRA section layout.

This module is intentionally outside the PlainEDA runtime. A complete result means
that one *candidate section* was traversed; it does not certify that the section
contains the entire native property dictionary of an arbitrary DRA.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

Status = Literal["RECOGNIZED_COMPLETE", "RECOGNIZED_UNCERTAIN", "UNRECOGNIZED", "MALFORMED"]

_OBSERVED_HEADERS = frozenset(
    {
        bytes.fromhex("00001500030000000200000003000000"),
        # Allegro 25.1 S010's source-built output uses this envelope while retaining
        # the same independently observed property-name section layout.
        bytes.fromhex("00011600030000000200000003000000"),
    }
)
_TRAILER = b"allegro 25.1 S010 - 11/23/2025\x00\x00"
_SECTION_TAG = b"\x19\x00\x00\x00"
_SECTION_HEADER_SIZE = 20
_RECORD_SIZE = 108
_NAME_SIZE = 32
_MAX_FILE_BYTES = 256 * 1024 * 1024
_MAX_RECORDS = 4096


@dataclass(frozen=True)
class Result:
    status: Status
    names: tuple[str, ...]
    section_offset: int | None
    declared_count: int | None
    decoded_count: int
    record_size: int | None
    format_header_hex: str
    producer: str | None
    reason: str
    unknown_fields: tuple[str, ...]


def _result(
    status: Status,
    data: bytes,
    reason: str,
    *,
    names: tuple[str, ...] = (),
    offset: int | None = None,
    count: int | None = None,
) -> Result:
    producer = _TRAILER[:-2].decode("ascii") if data.endswith(_TRAILER) else None
    return Result(
        status=status,
        names=names,
        section_offset=offset,
        declared_count=count,
        decoded_count=len(names),
        record_size=_RECORD_SIZE if offset is not None else None,
        format_header_hex=data[:16].hex(),
        producer=producer,
        reason=reason,
        unknown_fields=(
            "section tag interpretation",
            "third header word semantics",
            "record bytes 32..107",
            "whether this is the only representation of user definitions",
        ),
    )


def parse_bytes(data: bytes) -> Result:
    """Walk a single structurally recognized candidate, never infer an empty dictionary."""
    if len(data) > _MAX_FILE_BYTES:
        return _result("UNRECOGNIZED", data, "File exceeds the research size limit.")
    if len(data) < 48 or bytes(data[:16]) not in _OBSERVED_HEADERS:
        return _result("UNRECOGNIZED", data, "Unrecognized DRA header.")
    declared_file_size = struct.unpack_from("<Q", data, 32)[0]
    if declared_file_size != len(data):
        return _result("MALFORMED", data, "File size disagrees with the observed header length.")
    if not data.endswith(_TRAILER):
        return _result("UNRECOGNIZED", data, "Unrecognized producer trailer.")

    plausible: list[tuple[int, int, int]] = []
    malformed: list[str] = []
    # The observed file envelope itself can contain a word 0x19 at offset 52.
    # No candidate in the measured corpus begins within its first 128 bytes.
    start = 128
    while (offset := data.find(_SECTION_TAG, start)) != -1:
        start = offset + len(_SECTION_TAG)
        if offset % 4 or offset + _SECTION_HEADER_SIZE > len(data):
            continue
        _, count, third, zero_a, zero_b = struct.unpack_from("<5I", data, offset)
        if zero_a != 0 or zero_b != 0 or count > _MAX_RECORDS:
            continue
        if count == 0 or third != count - 1:
            malformed.append(f"Candidate header at {offset} has inconsistent count/index.")
            continue
        end = offset + _SECTION_HEADER_SIZE + count * _RECORD_SIZE
        if end > len(data):
            malformed.append(f"Candidate section at {offset} exceeds file bounds.")
            continue
        plausible.append((offset, count, end))

    if len(plausible) > 1:
        return _result(
            "RECOGNIZED_UNCERTAIN", data, "Multiple matching sections; ownership is ambiguous."
        )
    if malformed:
        return _result("MALFORMED", data, "; ".join(malformed[:3]))
    if not plausible:
        return _result(
            "RECOGNIZED_UNCERTAIN",
            data,
            "Known file envelope, but no supported nonempty dictionary section was identified.",
        )

    offset, count, _ = plausible[0]
    names: list[str] = []
    seen: set[str] = set()
    for index in range(count):
        pos = offset + _SECTION_HEADER_SIZE + index * _RECORD_SIZE
        field = data[pos : pos + _NAME_SIZE]
        if b"\x00" not in field:
            return _result(
                "MALFORMED",
                data,
                f"Unterminated name in record {index}.",
                offset=offset,
                count=count,
            )
        raw, padding = field.split(b"\x00", 1)
        if not raw or any(byte < 32 or byte > 126 for byte in raw) or any(padding):
            return _result(
                "MALFORMED",
                data,
                f"Invalid name or padding in record {index}.",
                offset=offset,
                count=count,
            )
        name = raw.decode("ascii")
        key = name.casefold()
        if name != name.strip() or key in seen:
            return _result(
                "MALFORMED",
                data,
                f"Duplicate or padded name in record {index}.",
                offset=offset,
                count=count,
            )
        names.append(name)
        seen.add(key)

    return _result(
        "RECOGNIZED_COMPLETE",
        data,
        "One observed section was traversed; whole-dictionary completeness remains unproved.",
        names=tuple(names),
        offset=offset,
        count=count,
    )


def parse_file(path: Path) -> Result:
    """Read one ordinary file with an explicit allocation limit."""
    if path.is_symlink() or not path.is_file():
        return _result("UNRECOGNIZED", b"", "Not an ordinary DRA file.")
    if path.stat().st_size > _MAX_FILE_BYTES:
        return _result("UNRECOGNIZED", b"", "File exceeds the research size limit.")
    return parse_bytes(path.read_bytes())


def analyze_corpus(root: Path, *, include_manifest: bool = False) -> dict[str, object]:
    """Summarize each content hash once; file copies do not inflate diversity."""
    files = 0
    unreadable = 0
    unique: dict[str, tuple[Path, Result]] = {}
    for directory, _, filenames in os.walk(root, followlinks=False):
        for filename in filenames:
            if not filename.lower().endswith(".dra"):
                continue
            path = Path(directory) / filename
            if path.is_symlink():
                unreadable += 1
                continue
            try:
                if path.stat().st_size > _MAX_FILE_BYTES:
                    unreadable += 1
                    continue
                data = path.read_bytes()
            except OSError:
                unreadable += 1
                continue
            files += 1
            digest = hashlib.sha256(data).hexdigest()
            if digest not in unique:
                unique[digest] = (path, parse_bytes(data))
    statuses = Counter(result.status for _, result in unique.values())
    formats = Counter(result.format_header_hex for _, result in unique.values())
    reasons = Counter((result.status, result.reason) for _, result in unique.values())
    summary: dict[str, object] = {
        "root": str(root.resolve()),
        "files_read": files,
        "unreadable": unreadable,
        "unique_sha256": len(unique),
        "duplicate_copies": files - len(unique),
        "unique_statuses": dict(sorted(statuses.items())),
        "unique_format_headers": dict(sorted(formats.items())),
        "unique_status_reasons": [
            {"status": status, "reason": reason, "count": count}
            for (status, reason), count in sorted(reasons.items())
        ],
        "examples": {
            status: [
                {"sha256": digest, "path": str(path), "reason": result.reason}
                for digest, (path, result) in unique.items()
                if result.status == status
            ][:3]
            for status in sorted(statuses)
        },
    }
    if include_manifest:
        summary["unique_files"] = [
            {
                "sha256": digest,
                "path": str(path),
                "status": result.status,
                "reason": result.reason,
                "count": result.declared_count,
                "names": result.names,
                "format_header_hex": result.format_header_hex,
            }
            for digest, (path, result) in sorted(unique.items())
        ]
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument(
        "--corpus", action="store_true", help="Deduplicate and summarize a DRA tree"
    )
    parser.add_argument("--manifest", action="store_true", help="Include each unique hash")
    args = parser.parse_args()
    value = (
        analyze_corpus(args.path, include_manifest=args.manifest)
        if args.corpus
        else asdict(parse_file(args.path))
    )
    print(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
