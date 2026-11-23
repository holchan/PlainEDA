"""Explicit STEP assets and authored placement; native geometry caches are derived."""

from dataclasses import dataclass, replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import (
    EntityId,
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    number,
)
from plaineda.footprint.schema import validate

type Vector3 = tuple[Decimal, Decimal, Decimal]
ZERO: Vector3 = (Decimal(0), Decimal(0), Decimal(0))


@dataclass(frozen=True)
class Model:
    id: EntityId
    file: str
    mapping: str
    offset: Vector3 = ZERO
    rotation: Vector3 = ZERO
    color: int | None = None

    def __post_init__(self) -> None:
        if not self.file or any(ord(character) < 32 for character in self.file):
            raise PlainEDAError(
                "INVALID_STEP_REFERENCE", "A STEP model needs an explicit asset reference."
            )
        if self.mapping not in {"primary", "alt"}:
            raise PlainEDAError(
                "INVALID_STEP_MAPPING", "Choose the primary or alternative STEP mapping."
            )
        for values in (self.offset, self.rotation):
            if len(values) != 3 or any(
                type(value) is not Decimal or not value.is_finite() for value in values
            ):
                raise PlainEDAError(
                    "INVALID_STEP_PLACEMENT", "STEP placement needs three finite exact values."
                )
            for value in values:
                number(value)
        if self.color is not None and (type(self.color) is not int or not 0 <= self.color <= 255):
            raise PlainEDAError("INVALID_STEP_COLOR", "STEP color must be an indexed native color.")

    def document(self) -> Table:
        result = table(freeze({"id": self.id.value, "file": self.file, "mapping": self.mapping}))
        for prefix, values in (("offset", self.offset), ("rotation", self.rotation)):
            for axis, value in zip(("x", "y", "z"), values, strict=True):
                result = result.with_field(prefix + "_" + axis, value)
        return result.with_field("color", self.color) if self.color is not None else result

    @classmethod
    def read(cls, row: Table) -> "Model":
        offset = tuple(number(row.require("offset_" + axis)) for axis in ("x", "y", "z"))
        rotation = tuple(number(row.require("rotation_" + axis)) for axis in ("x", "y", "z"))
        color = row.get("color")
        if color is not None and type(color) is not int:
            raise PlainEDAError("INVALID_STEP_COLOR", "STEP color must be an integer.")
        return cls(
            EntityId(text(row.require("id"))),
            text(row.require("file")),
            text(row.require("mapping")),
            (offset[0], offset[1], offset[2]),
            (rotation[0], rotation[1], rotation[2]),
            color,
        )


@dataclass(frozen=True)
class Step:
    models: tuple[Model, ...] = ()

    def __post_init__(self) -> None:
        if len({model.id for model in self.models}) != len(self.models) or len(
            {model.mapping for model in self.models}
        ) != len(self.models):
            raise PlainEDAError(
                "STEP_MAPPING_CONFLICT", "STEP identities and mapping labels must be unique."
            )
        object.__setattr__(
            self, "models", tuple(sorted(self.models, key=lambda model: model.mapping))
        )

    def document(self) -> Table:
        return table(
            freeze(
                {
                    "schema": "plaineda/footprint-step/1",
                    "models": tuple(model.document() for model in self.models),
                }
            )
        )

    @classmethod
    def read(cls, document: Table) -> "Step":
        validate(document)
        return cls(tuple(Model.read(table(row)) for row in sequence(document.require("models"))))


def convert_step_units(
    step: Step,
    source: Units,
    target: Units,
    *,
    policies: dict[tuple[str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[Step, tuple[LengthConversion, ...]]:
    """Convert STEP placement offsets while retaining authored rotations."""
    selected = policies or {}
    used: set[tuple[str, str]] = set()
    reports: list[LengthConversion] = []
    models: list[Model] = []
    for model in step.models:
        owner = f"step_model[id={model.id.value}]"
        offset: list[Decimal] = []
        for axis, value in zip(("x", "y", "z"), model.offset, strict=True):
            field = "offset_" + axis
            key = (owner, field)
            policy = selected.get(key)
            if key in selected:
                used.add(key)
            result = convert_length(
                value,
                source,
                target,
                owner=owner,
                field=field,
                quantization=policy or default_quantization,
            )
            reports.append(result)
            offset.append(result.emitted)
        models.append(replace(model, offset=(offset[0], offset[1], offset[2])))
    unused = set(selected) - used
    if unused:
        owner, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a STEP placement offset.",
            f"{owner}.{field}",
        )
    return Step(tuple(models)), tuple(reports)
