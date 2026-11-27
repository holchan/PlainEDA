"""Explicit material tables; native library XML is an adapter representation."""

from dataclasses import dataclass, replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import (
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    decimal_text,
    number,
)
from plaineda.footprint.schema import validate

MODEL_COLUMNS = {
    "dielectric": 3,
    "metal": 2,
    "thermal": 6,
    "elasticity": 3,
    "cte": 2,
    "anand": 9,
    "modified_anand": 14,
    "darveaux": 7,
    "solomon": 2,
    "tension": 1,
    "compression": 1,
    "max_pressure": 1,
    "effective_strain": 1,
    "max_strain": 1,
}
SWITCHED_MODELS = frozenset(
    {
        "anand",
        "modified_anand",
        "darveaux",
        "solomon",
        "tension",
        "compression",
        "max_pressure",
        "effective_strain",
        "max_strain",
    }
)


@dataclass(frozen=True)
class Model:
    kind: str
    rows: tuple[tuple[Decimal, ...], ...]
    enabled: bool | None = None
    reference_temperature: Decimal | None = None

    def __post_init__(self) -> None:
        columns = MODEL_COLUMNS.get(self.kind)
        if (
            columns is None
            or not self.rows
            or any(
                len(row) != columns or any(not value.is_finite() for value in row)
                for row in self.rows
            )
        ):
            raise PlainEDAError("INVALID_MATERIAL_MODEL", "Material coefficient rows are invalid.")
        if self.kind in {"metal", "dielectric"}:
            coordinates: set[Decimal] = set()
            axis = "temperature" if self.kind == "metal" else "frequency"
            for row in self.rows:
                coordinate = row[0]
                if coordinate in coordinates:
                    raise PlainEDAError(
                        "DUPLICATE_MATERIAL_COORDINATE",
                        f"Duplicate {self.kind} {axis} coordinate {decimal_text(coordinate)}.",
                    )
                coordinates.add(coordinate)
        if (self.enabled is not None) != (self.kind in SWITCHED_MODELS) or (
            self.enabled is not None and type(self.enabled) is not bool
        ):
            raise PlainEDAError("INVALID_MATERIAL_MODEL", "Material enable presence differs.")
        if (self.reference_temperature is not None) != (self.kind == "cte") or (
            self.reference_temperature is not None and not self.reference_temperature.is_finite()
        ):
            raise PlainEDAError("INVALID_MATERIAL_MODEL", "Reference temperature presence differs.")

    def document(self) -> Table:
        result = table(freeze({"type": self.kind})).with_field("rows", self.rows)
        if self.enabled is not None:
            result = result.with_field("enabled", self.enabled)
        if self.reference_temperature is not None:
            result = result.with_field("reference_temperature", self.reference_temperature)
        return result


@dataclass(frozen=True)
class Material:
    name: str
    flags: tuple[str, ...]
    models: tuple[Model, ...]
    thickness: Decimal | None = None
    thickness_unit: str = ""

    def __post_init__(self) -> None:
        if not self.name or any(ord(character) < 32 for character in self.name):
            raise PlainEDAError("INVALID_MATERIAL_NAME", "A material requires a readable name.")
        if self.flags not in {(), ("Used",)} or len({model.kind for model in self.models}) != len(
            self.models
        ):
            raise PlainEDAError(
                "INVALID_MATERIAL_MODEL", "Material flags or models are duplicated."
            )
        if (self.thickness is None and self.thickness_unit) or (
            self.thickness is not None
            and (
                not self.thickness.is_finite()
                or self.thickness < 0
                or self.thickness_unit not in {"mil", "mm", "in", "um"}
            )
        ):
            raise PlainEDAError("INVALID_MATERIAL_THICKNESS", "Material thickness is invalid.")
        object.__setattr__(self, "models", tuple(sorted(self.models, key=lambda item: item.kind)))

    def document(self) -> Table:
        result = table(freeze({"name": self.name, "flags": list(self.flags)})).with_field(
            "models", tuple(model.document() for model in self.models)
        )
        if self.thickness is not None:
            result = result.with_field("thickness", self.thickness).with_field(
                "thickness_unit", self.thickness_unit
            )
        return result


@dataclass(frozen=True)
class Library:
    materials: tuple[Material, ...] = ()
    removed: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len({material.name.casefold() for material in self.materials}) != len(self.materials):
            raise PlainEDAError("MATERIAL_NAME_CONFLICT", "Material names are duplicated.")
        if (
            len({name.casefold() for name in self.removed}) != len(self.removed)
            or any(
                not name or any(ord(character) < 32 for character in name) for name in self.removed
            )
            or {name.casefold() for name in self.removed}
            & {material.name.casefold() for material in self.materials}
        ):
            raise PlainEDAError("MATERIAL_NAME_CONFLICT", "Material removal names are ambiguous.")
        object.__setattr__(
            self, "materials", tuple(sorted(self.materials, key=lambda item: item.name.casefold()))
        )
        object.__setattr__(self, "removed", tuple(sorted(self.removed, key=str.casefold)))

    def document(self) -> Table:
        result = Table(
            (
                ("materials", tuple(item.document() for item in self.materials)),
                ("schema", "plaineda/footprint-materials/1"),
            )
        )
        return result.with_field("removed", self.removed) if self.removed else result

    @classmethod
    def read(cls, document: Table) -> "Library":
        validate(document)
        result: list[Material] = []
        for raw in sequence(document.require("materials")):
            row = table(raw)
            name = text(row.require("name"))
            models: list[Model] = []
            for raw_model in sequence(row.require("models")):
                model = table(raw_model)
                kind = text(model.require("type"))
                enabled = model.get("enabled")
                assert enabled is None or isinstance(enabled, bool)
                reference = model.get("reference_temperature")
                try:
                    decoded = Model(
                        kind,
                        tuple(
                            tuple(number(value) for value in sequence(values))
                            for values in sequence(model.require("rows"))
                        ),
                        enabled,
                        number(reference) if reference is not None else None,
                    )
                except PlainEDAError as exc:
                    diagnostic = exc.diagnostic
                    raise PlainEDAError(
                        diagnostic.code,
                        diagnostic.message,
                        f"material[name={name}].model[type={kind}]",
                        diagnostic.remedy,
                        diagnostic.report_path,
                    ) from exc
                models.append(decoded)
            thickness = row.get("thickness")
            result.append(
                Material(
                    name,
                    tuple(text(flag) for flag in sequence(row.require("flags"))),
                    tuple(models),
                    number(thickness) if thickness is not None else None,
                    text(row.get("thickness_unit", "")),
                )
            )
        return cls(
            tuple(result), tuple(text(name) for name in sequence(document.get("removed", ())))
        )

    def apply(self, defaults: "Library") -> "Library":
        """Definitions override the fixed profile; tombstones remove named defaults."""
        if defaults.removed or any(
            name.casefold() not in {item.name.casefold() for item in defaults.materials}
            for name in self.removed
        ):
            raise PlainEDAError(
                "MATERIAL_REMOVAL_MISSING", "A material tombstone target is absent."
            )
        values = {item.name.casefold(): item for item in defaults.materials}
        for name in self.removed:
            del values[name.casefold()]
        values.update((item.name.casefold(), item) for item in self.materials)
        return Library(tuple(values.values()))

    def delta(self, defaults: "Library") -> "Library":
        """Recover only complete named tables differing from the native factory profile."""
        if self.removed or defaults.removed:
            raise PlainEDAError(
                "INVALID_MATERIAL_BASELINE", "A material baseline must be complete."
            )
        reference = {item.name.casefold(): item for item in defaults.materials}
        values = {item.name.casefold(): item for item in self.materials}
        changed = tuple(
            item for item in self.materials if reference.get(item.name.casefold()) != item
        )
        removed = tuple(
            item.name for item in defaults.materials if item.name.casefold() not in values
        )
        return Library(changed, removed)


def convert_material_units(
    library: Library,
    target: Units,
    *,
    source_accuracy: int,
    policies: dict[tuple[str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[Library, tuple[LengthConversion, ...]]:
    """Convert explicit material thicknesses from their individually declared units."""
    selected = policies or {}
    used: set[tuple[str, str]] = set()
    reports: list[LengthConversion] = []
    converted: list[Material] = []
    for material in library.materials:
        if material.thickness is None:
            converted.append(material)
            continue
        owner, field = f"material[name={material.name}]", "thickness"
        key = (owner, field)
        if key in selected:
            used.add(key)
        result = convert_length(
            material.thickness,
            Units(material.thickness_unit, source_accuracy),
            target,
            owner=owner,
            field=field,
            quantization=selected.get(key, default_quantization),
        )
        reports.append(result)
        converted.append(replace(material, thickness=result.emitted, thickness_unit=target.name))
    unused = set(selected) - used
    if unused:
        owner, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a declared material thickness.",
            f"{owner}.{field}",
        )
    return Library(tuple(converted), library.removed), tuple(reports)
