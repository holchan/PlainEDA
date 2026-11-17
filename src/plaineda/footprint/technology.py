"""Ordered physical stackup and drawing layers, independent of native databases."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from hashlib import sha256

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import (
    EntityId,
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    integer,
)
from plaineda.footprint.contacts import scalar
from plaineda.footprint.schema import validate


def optional_number(row: Table, name: str) -> Decimal | None:
    return scalar(row, name) if row.get(name) is not None else None


def optional_text(row: Table, name: str) -> str | None:
    return text(row.require(name)) if row.get(name) is not None else None


def flag(row: Table, name: str) -> bool:
    value = row.get(name, False)
    if not isinstance(value, bool):
        raise PlainEDAError("INVALID_TECHNOLOGY_FLAG", "A Boolean flag is required.", name)
    return value


def locator(collection: str, name: str, ordinal: int = 0) -> EntityId:
    """Internal transport key derived from the actual natural/structural selector.

    This key is never authored source. A rename changes a named key; an unnamed
    physical layer is addressed by its position in the ordered stackup.
    """
    selector = "name=" + name if name else "index=" + str(ordinal)
    return EntityId("layer:" + collection + ":" + sha256(selector.encode()).hexdigest())


def _ordered(document: Table, collection: str) -> tuple[Table, ...]:
    rows = tuple(table(row) for row in sequence(document.get(collection, ())))
    if rows and all(row.get("index") is not None for row in rows):
        indices = tuple(integer(row.require("index")) for row in rows)
        if len(set(indices)) != len(indices):
            raise PlainEDAError("DUPLICATE_LAYER_INDEX", "Legacy layer indices must be unique.")
        return tuple(sorted(rows, key=lambda row: integer(row.require("index"))))
    if any(
        row.get("index") is not None and integer(row.require("index")) != ordinal
        for ordinal, row in enumerate(rows)
    ):
        raise PlainEDAError(
            "MIXED_LAYER_ORDER", "A mixed legacy/new collection must agree with array order."
        )
    return rows


@dataclass(frozen=True)
class DrawingLayer:
    id: EntityId
    index: int
    name: str
    kind: str = "NON_CONDUCTOR"
    is_etch: bool = False
    drc_photo_type: str = "positive"
    next_layer: str | None = None

    def __post_init__(self) -> None:
        if type(self.is_etch) is not bool:
            raise PlainEDAError("INVALID_DRAWING_LAYER_FLAG", "is_etch must be Boolean.", self.name)
        if type(self.drc_photo_type) is not str or self.drc_photo_type not in {
            "positive",
            "negative",
        }:
            raise PlainEDAError(
                "INVALID_DRAWING_LAYER_PHOTO_TYPE",
                "drc_photo_type must be positive or negative.",
                self.name,
            )
        if self.next_layer is not None and (
            type(self.next_layer) is not str
            or not self.next_layer
            or "/" in self.next_layer
            or "\\" in self.next_layer
        ):
            raise PlainEDAError(
                "INVALID_DRAWING_LAYER_RELATION",
                "next_layer must be a native sibling subclass name.",
                self.name,
            )


@dataclass(frozen=True)
class PhysicalLayer:
    id: EntityId
    index: int
    kind: str
    name: str
    material: str
    thickness: Decimal
    tolerance_minus: Decimal = Decimal(0)
    tolerance_plus: Decimal = Decimal(0)
    function: str | None = None
    label: str | None = None
    manufacturing_group: str | None = None
    constraint: str | None = None
    negative: bool = False
    suppress_unused_pins: bool = False
    suppress_unused_vias: bool = False
    embedded: str | None = None
    attachment: str | None = None
    conductivity: Decimal = Decimal(0)
    dielectric_constant: Decimal = Decimal(1)
    loss_tangent: Decimal = Decimal(0)
    etch_angle: int | None = None
    frequency_table: str | None = None
    shield: bool = False
    typical_width: Decimal | None = None
    ignore_in_analysis: bool = False
    differential_coupling: str | None = None
    differential_spacing: Decimal | None = None
    fill_material: str | None = None
    cut_layer: bool = False

    def __post_init__(self) -> None:
        if self.kind not in {"SURFACE", "CONDUCTOR", "PLANE", "DIELECTRIC", "MASK"}:
            raise PlainEDAError("INVALID_STACKUP_KIND", "Invalid physical layer kind.")
        if self.label is not None and len(self.label) > 3:
            raise PlainEDAError(
                "XSECTION_LAYER_ID_TOO_LONG",
                "The native XSection layer label supports at most three characters.",
                self.name or self.id.value,
            )
        if self.thickness < 0 or self.tolerance_minus < 0 or self.tolerance_plus < 0:
            raise PlainEDAError("INVALID_STACKUP_DIMENSION", "Layer dimensions cannot be negative.")
        if self.kind in {"CONDUCTOR", "PLANE", "MASK"} and not self.name:
            raise PlainEDAError("STACKUP_NAME_REQUIRED", "This layer kind needs a name.")
        if self.kind == "SURFACE" and (self.name or self.thickness):
            raise PlainEDAError("INVALID_STACKUP_SURFACE", "A surface has no name or thickness.")
        if self.differential_spacing is not None and self.differential_coupling != "EDGE":
            raise PlainEDAError(
                "STACKUP_COUPLING_REQUIRED", "Differential spacing needs EDGE coupling."
            )
        if self.negative and (self.suppress_unused_pins or self.suppress_unused_vias):
            raise PlainEDAError(
                "STACKUP_INCOMPATIBLE_FIELDS", "Negative artwork cannot suppress unused pads."
            )
        if self.etch_angle is not None and not (
            45 <= self.etch_angle <= 135 or 225 <= self.etch_angle <= 315
        ):
            raise PlainEDAError("INVALID_ETCH_ANGLE", "Etch angle is outside the legal ranges.")
        if self.attachment is not None and self.embedded in {None, "NOT_EMBEDDED"}:
            raise PlainEDAError(
                "STACKUP_EMBEDDED_REQUIRED", "An attachment needs an embedded layer."
            )

    @classmethod
    def read(cls, row: Table, ordinal: int = 0) -> PhysicalLayer:
        kind = text(row.require("kind"))
        conductor = kind in {"CONDUCTOR", "PLANE"}
        angle = row.get("etch_angle")
        index = integer(row.get("index", ordinal))
        name = text(row.get("name", ""))
        angle = integer(angle) if angle is not None else None
        return cls(
            EntityId(text(row.require("id")))
            if row.get("id") is not None
            else locator("stackup", name, ordinal),
            int(index),
            kind,
            name,
            text(row.require("material")),
            scalar(row, "thickness"),
            scalar(row, "tolerance_minus"),
            scalar(row, "tolerance_plus"),
            optional_text(row, "function") or kind,
            optional_text(row, "label"),
            optional_text(row, "manufacturing_group"),
            optional_text(row, "constraint"),
            flag(row, "negative"),
            flag(row, "suppress_unused_pins"),
            flag(row, "suppress_unused_vias"),
            optional_text(row, "embedded") or ("NOT_EMBEDDED" if conductor else None),
            optional_text(row, "attachment"),
            scalar(row, "conductivity", 596000 if conductor else 0),
            scalar(row, "dielectric_constant", 1),
            scalar(row, "loss_tangent"),
            int(angle) if angle is not None else (90 if conductor else None),
            optional_text(row, "frequency_table"),
            flag(row, "shield") if row.get("shield") is not None else kind == "PLANE",
            optional_number(row, "typical_width"),
            flag(row, "ignore_in_analysis"),
            optional_text(row, "differential_coupling"),
            optional_number(row, "differential_spacing"),
            optional_text(row, "fill_material"),
            flag(row, "cut_layer"),
        )


@dataclass(frozen=True)
class Technology:
    layers: tuple[DrawingLayer, ...]
    stackup: tuple[PhysicalLayer, ...]
    locks: tuple[str, ...] = ()

    def document(self, *, compact: bool = True) -> Table:
        rows: list[dict[str, object]] = []
        for layer in self.stackup:
            conductor = layer.kind in {"CONDUCTOR", "PLANE"}
            row: dict[str, object] = {
                "kind": layer.kind,
                "material": layer.material,
                "thickness": layer.thickness,
            }
            if layer.name:
                row["name"] = layer.name
            for name, value, default in (
                ("tolerance_minus", layer.tolerance_minus, Decimal(0)),
                ("tolerance_plus", layer.tolerance_plus, Decimal(0)),
                ("negative", layer.negative, False),
                ("suppress_unused_pins", layer.suppress_unused_pins, False),
                ("suppress_unused_vias", layer.suppress_unused_vias, False),
                ("conductivity", layer.conductivity, Decimal(596000) if conductor else Decimal(0)),
                ("dielectric_constant", layer.dielectric_constant, Decimal(1)),
                ("loss_tangent", layer.loss_tangent, Decimal(0)),
                ("shield", layer.shield, layer.kind == "PLANE"),
                ("ignore_in_analysis", layer.ignore_in_analysis, False),
                ("cut_layer", layer.cut_layer, False),
            ):
                if not compact or value != default:
                    row[name] = value
            for name, value, default in (
                ("function", layer.function or layer.kind, layer.kind),
                ("label", layer.label, None),
                ("manufacturing_group", layer.manufacturing_group, None),
                ("constraint", layer.constraint, None),
                ("embedded", layer.embedded, "NOT_EMBEDDED" if conductor else None),
                ("attachment", layer.attachment, None),
                ("etch_angle", layer.etch_angle, 90 if conductor else None),
                ("frequency_table", layer.frequency_table, None),
                ("typical_width", layer.typical_width, None),
                ("differential_coupling", layer.differential_coupling, None),
                ("differential_spacing", layer.differential_spacing, None),
                ("fill_material", layer.fill_material, None),
            ):
                if value is not None and (not compact or value != default):
                    row[name] = value
            rows.append(row)
        document = table(
            freeze(
                {
                    "schema": "plaineda/footprint-technology/1",
                    "layers": [
                        _drawing_layer_document(layer, compact=compact) for layer in self.layers
                    ],
                    "stackup": rows,
                    "locks": sorted(self.locks),
                }
            )
        )
        if compact:
            if not rows:
                document = document.without("stackup")
            if not self.locks:
                document = document.without("locks")
        return document

    def selectors(self) -> dict[str, str]:
        result = {layer.id.value: f"technology.layers[name={layer.name}]" for layer in self.layers}
        result.update(
            {
                layer.id.value: (
                    f"technology.stackup[name={layer.name}]"
                    if layer.name
                    else f"technology.stackup[index={index}]"
                )
                for index, layer in enumerate(self.stackup)
            }
        )
        return result

    def targets(self, document: Table, *, bind: bool = False) -> Table:
        """Translate only typed assignment targets at the source/native boundary."""
        aliases = self.selectors()
        if bind:
            aliases = {value: key for key, value in aliases.items()}
        if document.get("assignments") is None:
            return document
        return document.with_field(
            "assignments",
            tuple(
                row.with_field("target", aliases.get(text(target), text(target)))
                if isinstance((target := row.require("target")), str)
                else row
                for raw in sequence(document.require("assignments"))
                for row in (table(raw),)
            ),
        )

    @classmethod
    def read(cls, document: Table) -> Technology:
        validate(document)
        drawings: list[DrawingLayer] = []
        for ordinal, row in enumerate(_ordered(document, "layers")):
            kind = text(row.require("kind"))
            if kind not in {"NON_CONDUCTOR", "PAD_MASK"}:
                raise PlainEDAError(
                    "PHYSICAL_LAYER_IN_DRAWINGS", "Put physical layers in the ordered stackup."
                )
            index = integer(row.get("index", ordinal))
            name = text(row.require("name"))
            if "/" not in name or len(name.split("/")) != 2 or not all(name.split("/")):
                raise PlainEDAError("INVALID_LAYER_NAME", "Use CLASS/SUBCLASS for a drawing layer.")
            if kind == "PAD_MASK" and not name.startswith("PIN/"):
                raise PlainEDAError("INVALID_PAD_MASK_LAYER", "A pad mask belongs to PIN.")
            if name.split("/")[0].upper() == "ETCH":
                raise PlainEDAError("CONDUCTOR_IN_DRAWINGS", "ETCH layers belong to the stackup.")
            identity = (
                EntityId(text(row.require("id")))
                if row.get("id") is not None
                else locator("layers", name)
            )
            photo_type = text(row.get("drc_photo_type", "positive"))
            if photo_type not in {"positive", "negative"}:
                raise PlainEDAError(
                    "INVALID_DRAWING_LAYER_PHOTO_TYPE",
                    "drc_photo_type must be positive or negative.",
                    name,
                )
            next_layer_value = row.get("next_layer")
            next_layer = text(next_layer_value) if next_layer_value is not None else None
            drawings.append(
                DrawingLayer(
                    identity,
                    index,
                    name,
                    kind,
                    flag(row, "is_etch"),
                    photo_type,
                    next_layer,
                )
            )
        if len({layer.name.casefold() for layer in drawings}) != len(drawings):
            raise PlainEDAError("DUPLICATE_LAYER_NAME", "Drawing layer names must be unique.")
        stackup = tuple(
            PhysicalLayer.read(row, ordinal)
            for ordinal, row in enumerate(_ordered(document, "stackup"))
        )
        ids = [layer.id for layer in (*drawings, *stackup)]
        if len(set(ids)) != len(ids):
            raise PlainEDAError("DUPLICATE_TECHNOLOGY_ID", "Layer identities must be unique.")
        for rows in (drawings, stackup):
            if len({row.index for row in rows}) != len(rows):
                raise PlainEDAError("DUPLICATE_LAYER_INDEX", "Layer indices must be unique.")
        names = [layer.name.casefold() for layer in stackup if layer.name]
        if len(names) != len(set(names)):
            raise PlainEDAError("DUPLICATE_STACKUP_NAME", "Named stackup layers must be unique.")
        if stackup:
            if (
                len(stackup) < 4
                or stackup[0].kind != "SURFACE"
                or stackup[-1].kind != "SURFACE"
                or any(layer.kind == "SURFACE" for layer in stackup[1:-1])
            ):
                raise PlainEDAError(
                    "INVALID_STACKUP_SURFACES", "A stackup has two enclosing surfaces."
                )
            conductors = [layer for layer in stackup if layer.kind in {"CONDUCTOR", "PLANE"}]
            if (
                len(conductors) < 2
                or conductors[0].name != "TOP"
                or conductors[-1].name != "BOTTOM"
            ):
                raise PlainEDAError(
                    "INVALID_STACKUP_EXTERNALS", "External conductors must be TOP and BOTTOM."
                )
            top, bottom = stackup.index(conductors[0]), stackup.index(conductors[-1])
            if any(
                layer.name and layer.kind != "MASK"
                for layer in (*stackup[1:top], *stackup[bottom + 1 : -1])
            ):
                raise PlainEDAError(
                    "NAMED_EXTERNAL_LAYER", "Only masks can be named outside TOP/BOTTOM."
                )
        return cls(
            tuple(drawings),
            stackup,
            tuple(sorted(text(value) for value in sequence(document.get("locks", ())))),
        )


def _drawing_layer_document(layer: DrawingLayer, *, compact: bool) -> dict[str, object]:
    row: dict[str, object] = {"name": layer.name, "kind": layer.kind}
    if layer.is_etch or not compact:
        row["is_etch"] = layer.is_etch
    if layer.drc_photo_type != "positive" or not compact:
        row["drc_photo_type"] = layer.drc_photo_type
    if layer.next_layer is not None:
        row["next_layer"] = layer.next_layer
    return row


def convert_technology_units(
    technology: Technology,
    source: Units,
    target: Units,
    *,
    policies: Mapping[tuple[str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[Technology, tuple[LengthConversion, ...]]:
    """Convert typed stackup thicknesses and physical spacing fields.

    Policies are scoped to ``(stackup owner, field)``. Electrical material
    constants, angles, names, labels, layers and semantic flags are preserved.
    """
    selected = policies or {}
    used: set[tuple[str, str]] = set()
    reports: list[LengthConversion] = []
    converted: list[PhysicalLayer] = []
    for ordinal, layer in enumerate(technology.stackup):
        owner = (
            f"technology.stackup[name={layer.name}]"
            if layer.name
            else f"technology.stackup[index={ordinal}]"
        )
        changes: dict[str, Decimal | None] = {}
        for field_name in (
            "thickness",
            "tolerance_minus",
            "tolerance_plus",
            "typical_width",
            "differential_spacing",
        ):
            value = getattr(layer, field_name)
            if value is None:
                continue
            key = (owner, field_name)
            policy = selected.get(key)
            if key in selected:
                used.add(key)
            result = convert_length(
                value,
                source,
                target,
                owner=owner,
                field=field_name,
                quantization=policy or default_quantization,
            )
            reports.append(result)
            changes[field_name] = result.emitted
        converted.append(replace(layer, **changes))
    unused = set(selected) - used
    if unused:
        owner, field_name = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a dimensional stackup field.",
            f"{owner}.{field_name}",
        )
    return replace(technology, stackup=tuple(converted)), tuple(reports)
