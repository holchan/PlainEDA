"""Authored text and its presentation, independent from native text handles."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, sequence, table, text
from plaineda.core.textbytes import content, octets
from plaineda.core.values import (
    EntityId,
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    integer,
)
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import scalar
from plaineda.footprint.schema import validate


@dataclass(frozen=True)
class Text:
    id: EntityId
    index: int
    value: str
    position: Point
    rotation: Decimal
    mirrored: bool
    layer: str
    block: EntityId
    justify: str = "LEFT"
    encoding: str = "utf-8"
    block_number: int | None = None

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    "id": self.id.value,
                    "index": self.index,
                    "value": self.value,
                    "x": self.position.x,
                    "y": self.position.y,
                    "rotation": self.rotation,
                    "mirrored": self.mirrored,
                    "layer": self.layer,
                    "text_block": (
                        self.block_number
                        if self.block_number is not None
                        else self.block.value
                    ),
                    "justify": self.justify,
                }
            )
        )
        return result if self.encoding == "utf-8" else result.with_field("encoding", self.encoding)

    def source_document(self, *, include_id: bool = False) -> Table:
        """Write authored text without native enumeration or unreferenced identity."""
        result = self.document().without("id", "index")
        return result.with_field("id", self.id.value) if include_id else result

    @classmethod
    def read_all(cls, document: Table) -> tuple[Text, ...]:
        validate(document)
        result: list[Text] = []
        occurrences: dict[str, int] = {}
        for ordinal, raw in enumerate(sequence(document.require("texts"))):
            row = table(raw)
            index = integer(row.get("index", ordinal))
            mirrored = row.require("mirrored")
            assert isinstance(mirrored, bool)
            value = text(row.require("value"))
            raw = octets(value, text(row.get("encoding", "utf-8")))
            value, encoding = content(raw)
            if any(byte in raw for byte in (13, 10, 0)):
                raise PlainEDAError(
                    "INVALID_TEXT_LINE",
                    "A text record requires one line without control characters.",
                )
            layer = text(row.require("layer"))
            if len(layer.split("/")) != 2 or not all(layer.split("/")):
                raise PlainEDAError("INVALID_LAYER", "Text requires a class/subclass layer.")
            block = row.require("text_block")
            if isinstance(block, int | Decimal) and not isinstance(block, bool):
                block_number = integer(block)
                if not 1 <= block_number <= 128:
                    raise PlainEDAError(
                        "INVALID_TEXT_BLOCK_NUMBER",
                        "Text requires a native text block number from 1 through 128.",
                    )
                block_id = EntityId(f"text-block:{block_number}")
            else:
                block_number = None
                block_id = EntityId(text(block))
            source_identity = row.without("id", "index")
            fingerprint = hashlib.sha256(
                canonical_json(source_identity).encode("utf-8")
            ).hexdigest()[:24]
            occurrence = occurrences.get(fingerprint, 0)
            occurrences[fingerprint] = occurrence + 1
            identity = (
                EntityId(text(row.require("id")))
                if row.get("id") is not None
                else EntityId(f"text:occurrence:{fingerprint}:{occurrence}")
            )
            result.append(
                cls(
                    identity,
                    index,
                    value,
                    Point(scalar(row, "x"), scalar(row, "y")),
                    scalar(row, "rotation"),
                    mirrored,
                    layer,
                    block_id,
                    text(row.get("justify", "LEFT")),
                    encoding,
                    block_number,
                )
            )
        return tuple(sorted(result, key=lambda item: item.index))


def convert_text_units(
    texts: tuple[Text, ...],
    source: Units,
    target: Units,
    *,
    policies: Mapping[tuple[int, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[tuple[Text, ...], tuple[LengthConversion, ...]]:
    """Convert typed text anchor coordinates without changing presentation.

    Policies are keyed by native text index and exact coordinate path. The
    text index is the acquired native owner locator; source identity, content,
    rotation, mirroring, layer, and text-block relationship remain untouched.
    """
    selected_policies = policies or {}
    used_policies: set[tuple[int, str]] = set()
    reports: list[LengthConversion] = []
    converted: list[Text] = []
    for item in texts:
        owner = f"text[index={item.index}]"
        coordinates: dict[str, Decimal] = {}
        for field, value in (("position.x", item.position.x), ("position.y", item.position.y)):
            key = (item.index, field)
            if key in selected_policies:
                used_policies.add(key)
            change = convert_length(
                value,
                source,
                target,
                owner=owner,
                field=field,
                quantization=selected_policies.get(key, default_quantization),
            )
            reports.append(change)
            coordinates[field] = change.emitted
        converted.append(
            replace(
                item,
                position=Point(coordinates["position.x"], coordinates["position.y"]),
            )
        )

    unused = set(selected_policies) - used_policies
    if unused:
        index, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a text coordinate field.",
            f"text[index={index}].{field}",
        )
    return tuple(converted), tuple(reports)
