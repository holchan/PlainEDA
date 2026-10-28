"""Test-only constructors for retained PlainEDA private-attachment formats."""

from __future__ import annotations

import base64
import hashlib
import zlib
from decimal import Decimal

from plaineda.core.document import Table, canonical_json, freeze, table
from plaineda.core.values import Units
from plaineda.footprint.artwork import (
    Cubic,
    Entity,
    geometry_data,
)
from plaineda.footprint.artwork import (
    Path as ArtworkPath,
)
from plaineda.native.allegro import metadata, state_transport
from plaineda.native.allegro.skill import string


def encode_legacy_state(frame: metadata.Frame) -> str:
    """Encode a historical attachment fixture; production has no state writer."""
    metadata.Catalog.read(frame.catalog.document())
    document = Table(
        (
            ("catalog", frame.catalog.document()),
            ("curves", frame.curves),
            ("schema", "plaineda/native-state/1"),
        )
    )
    raw = canonical_json(document).encode("utf-8")
    if len(raw) > metadata.MAX_RAW_BYTES:
        raise ValueError("Legacy fixture exceeds the bounded metadata payload.")
    compressor = zlib.compressobj(level=9, wbits=15, memLevel=8, strategy=zlib.Z_DEFAULT_STRATEGY)
    stored = compressor.compress(raw) + compressor.flush()
    result = canonical_json(
        table(
            freeze(
                {
                    "magic": "PLAINEDA",
                    "version": 1,
                    "flags": "zlib9-base64",
                    "raw_length": len(raw),
                    "stored_length": len(stored),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "payload": base64.b64encode(stored).decode("ascii"),
                }
            )
        )
    )
    if len(result.encode("ascii")) > state_transport.MAX_BYTES:
        raise ValueError("Legacy fixture exceeds the bounded attachment payload.")
    return result


def split_legacy_state(serialized: str) -> tuple[tuple[str, str], ...]:
    """Split a valid encoded fixture as an old multi-part writer did."""
    if not serialized.isascii() or not 0 < len(serialized) <= state_transport.MAX_BYTES:
        raise state_transport.invalid()
    if len(serialized) <= state_transport.PART_BYTES:
        return ((state_transport.NAME, serialized),)
    payloads = tuple(
        (
            f"{state_transport.PREFIX}P{index:03d}",
            serialized[start : start + state_transport.PART_BYTES],
        )
        for index, start in enumerate(range(0, len(serialized), state_transport.PART_BYTES))
    )
    manifest = canonical_json(
        table(
            freeze(
                {
                    "schema": state_transport.SCHEMA,
                    "bytes": len(serialized),
                    "sha256": hashlib.sha256(serialized.encode("ascii")).hexdigest(),
                    "parts": [
                        {
                            "name": name,
                            "bytes": len(payload),
                            "sha256": hashlib.sha256(payload.encode("ascii")).hexdigest(),
                        }
                        for name, payload in payloads
                    ],
                }
            )
        )
    )
    return (*payloads, (state_transport.NAME, manifest))


def legacy_attachment_plan(frame: metadata.Frame) -> list[str]:
    """Build old SKILL attachment commands inside a native compatibility test only."""
    return [
        code
        for name, payload in split_legacy_state(encode_legacy_state(frame))
        for code in (
            f"(when (greaterp {len(payload)} (axlDBControl 'maxAttachmentSize)) "
            '(error "STATE_ATTACHMENT_NATIVE_LIMIT"))',
            f"(unless (axlCreateAttachment {string(name)} nil 1 'string "
            f"{string(payload)}) (error \"STATE_ATTACHMENT_FAILED\"))",
        )
    ]


def legacy_curve_carrier(
    entities: tuple[Entity, ...], units: Units, tolerance: Decimal | None = None
) -> Table:
    """Build a curve table fixture that older decoder tests can still read."""
    from plaineda.native.allegro import curves

    records: list[Table] = []
    retraces = False
    for entity in entities:
        lowered = curves.lower(entity, units, tolerance)
        if lowered is entity:
            continue
        cubic = isinstance(entity.geometry, ArtworkPath) and any(
            isinstance(segment, Cubic) for segment in entity.geometry.segments
        )
        retraces = retraces or not cubic
        records.append(
            Table(
                tuple(
                    sorted(
                        {
                            "id": entity.id.value,
                            "source": geometry_data(entity.geometry),
                            "proxy": geometry_data(lowered.geometry),
                            "tolerance": (tolerance if tolerance is not None else units.quantum * 4)
                            if cubic
                            else Decimal(0),
                        }.items()
                    )
                )
            )
        )
    return Table(
        tuple(
            sorted(
                {
                    "schema": f"plaineda/native-exact-curves/{2 if retraces else 1}",
                    "unit": units.name,
                    "accuracy": units.accuracy,
                    "records": tuple(records),
                }.items()
            )
        )
    )
