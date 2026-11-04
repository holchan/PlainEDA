"""Model editable 2D geometry and compile freeform curves under an explicit error bound."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import Enum
from hashlib import sha256

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, sequence, table, text
from plaineda.core.geometry import (
    Arc as Arc,
)
from plaineda.core.geometry import (
    Circle as Circle,
)
from plaineda.core.geometry import (
    Cubic as Cubic,
)
from plaineda.core.geometry import (
    Geometry as Geometry,
)
from plaineda.core.geometry import (
    Line as Line,
)
from plaineda.core.geometry import (
    Path as Path,
)
from plaineda.core.geometry import (
    Point as Point,
)
from plaineda.core.geometry import (
    Segment as Segment,
)
from plaineda.core.geometry import (
    area_geometry_data as area_geometry_data,
)
from plaineda.core.geometry import (
    compile_curve as compile_curve,
)
from plaineda.core.geometry import (
    geometry_data as geometry_data,
)
from plaineda.core.geometry import (
    geometry_from_data as geometry_from_data,
)
from plaineda.core.geometry import (
    geometry_witness_data as geometry_witness_data,
)
from plaineda.core.values import (
    EntityId,
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    number,
)


class Kind(Enum):
    LINE = "LINE"
    CLINE = "CLINE"
    SHAPE = "SHAPE"
    RECTANGLE = "RECTANGLE"
    CIRCLE = "CIRCLE"
    ARC = "ARC"
    VOID = "VOID"


@dataclass(frozen=True)
class Entity:
    id: EntityId
    kind: Kind
    layer: str
    geometry: Geometry
    width: Decimal = Decimal(0)
    filled: bool = False
    net: str = ""
    parent: str = ""
    properties: Table = Table()
    segment_widths: tuple[Decimal, ...] = ()

    def __post_init__(self) -> None:
        if (
            len(self.layer.split("/")) != 2
            or not all(self.layer.split("/"))
            or any(ord(c) < 32 for c in self.layer)
        ):
            raise PlainEDAError("INVALID_LAYER", "A layer requires a class/subclass name.")
        object.__setattr__(self, "width", number(self.width))
        if self.width < 0:
            raise PlainEDAError("INVALID_WIDTH", "Semantic width cannot be negative.")
        widths = tuple(number(value) for value in self.segment_widths)
        if widths:
            if (
                not isinstance(self.geometry, Path)
                or self.kind not in {Kind.LINE, Kind.CLINE}
                or len(widths) != len(self.geometry.segments)
                or any(value < 0 for value in widths)
            ):
                raise PlainEDAError(
                    "INVALID_SEGMENT_WIDTHS",
                    "Path widths require one nonnegative value per segment.",
                )
            if len(set(widths)) == 1:
                object.__setattr__(self, "width", widths[0])
                widths = ()
            elif self.width != widths[0]:
                raise PlainEDAError(
                    "INVALID_SEGMENT_WIDTHS", "The path default width must equal its first segment."
                )
        object.__setattr__(self, "segment_widths", widths)
        if (
            self.kind in {Kind.SHAPE, Kind.VOID, Kind.RECTANGLE}
            and isinstance(self.geometry, Path)
            and not self.geometry.closed
        ):
            raise PlainEDAError("OPEN_SHAPE", "A shape requires a closed boundary.")
        if (
            self.kind in {Kind.LINE, Kind.CLINE, Kind.ARC, Kind.RECTANGLE}
            and not isinstance(self.geometry, Path)
        ) or (self.kind is Kind.CIRCLE and not isinstance(self.geometry, Circle)):
            raise PlainEDAError(
                "GEOMETRY_KIND_MISMATCH", "The semantic kind requires compatible geometry."
            )
        if (
            self.kind is Kind.ARC
            and isinstance(self.geometry, Path)
            and (len(self.geometry.segments) != 1 or not isinstance(self.geometry.segments[0], Arc))
        ):
            raise PlainEDAError(
                "GEOMETRY_KIND_MISMATCH", "An ARC requires one circular arc segment."
            )
        if self.kind is Kind.CLINE and not self.layer.startswith("ETCH/"):
            raise PlainEDAError("INVALID_CLINE", "A cline requires a conductive ETCH layer.")
        if (self.kind is Kind.VOID) != bool(self.parent):
            raise PlainEDAError(
                "INVALID_VOID_PARENT", "Only a void requires an explicit parent shape."
            )


@dataclass(frozen=True)
class Artwork:
    id: str
    units: Units
    entities: tuple[Entity, ...]
    layer: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if self.id != self.layer or not self.layer:
            EntityId(self.id)
        if self.layer and (
            len(self.layer.split("/")) != 2
            or not all(self.layer.split("/"))
            or any(ord(c) < 32 for c in self.layer)
            or any(entity.layer != self.layer for entity in self.entities)
        ):
            raise PlainEDAError(
                "ARTWORK_LAYER_MISMATCH", "A layer source owns exactly its declared layer."
            )
        identities = [entity.id.value for entity in self.entities]
        if len(identities) != len(set(identities)):
            raise PlainEDAError("DUPLICATE_ID", "Artwork contains duplicated entity identities.")
        by_id = {entity.id.value: entity for entity in self.entities}
        for entity in self.entities:
            if entity.parent:
                parent = by_id.get(entity.parent)
                if (
                    parent is None
                    or parent.kind not in {Kind.SHAPE, Kind.RECTANGLE, Kind.CIRCLE}
                    or parent.layer != entity.layer
                ):
                    raise PlainEDAError(
                        "INVALID_VOID_PARENT",
                        "A void references a missing or incompatible shape.",
                        entity.id.value,
                    )


def convert_artwork_units(
    artwork: Artwork,
    target: Units,
    *,
    policies: Mapping[tuple[str, str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[Artwork, tuple[LengthConversion, ...]]:
    """Convert every modeled Artwork length, with evidence scoped per owner field.

    Policy keys are ``(artwork key, entity key, field path)``. Geometry
    coordinates, circle radii, entity widths, and variable segment widths are
    dimensional; identifiers, layer names, properties, and topology are copied
    exactly. An omitted policy refuses any conversion that loses target-grid
    precision.
    """
    selected_policies = policies or {}
    used_policies: set[tuple[str, str, str]] = set()
    reports: list[LengthConversion] = []
    owner = f"artwork[{artwork.id}]"

    def length(entity: Entity, field_path: str, value: Decimal) -> Decimal:
        key = (artwork.id, entity.id.value, field_path)
        policy = selected_policies.get(key)
        if key in selected_policies:
            used_policies.add(key)
        result = convert_length(
            value,
            artwork.units,
            target,
            owner=owner,
            field=f"entities[id={entity.id.value}].{field_path}",
            quantization=policy or default_quantization,
        )
        reports.append(result)
        return result.emitted

    def point(entity: Entity, path: str, value: Point) -> Point:
        return Point(
            length(entity, f"{path}.x", value.x),
            length(entity, f"{path}.y", value.y),
        )

    converted_entities: list[Entity] = []
    for entity in artwork.entities:
        geometry = entity.geometry
        if isinstance(geometry, Circle):
            converted_geometry: Geometry = Circle(
                point(entity, "geometry.center", geometry.center),
                length(entity, "geometry.radius", geometry.radius),
            )
        else:
            segments: list[Segment] = []
            for index, segment in enumerate(geometry.segments):
                prefix = f"geometry.segments[{index}]"
                fields = {
                    "start": point(entity, f"{prefix}.start", segment.start),
                    "end": point(entity, f"{prefix}.end", segment.end),
                }
                if isinstance(segment, Arc):
                    fields["center"] = point(entity, f"{prefix}.center", segment.center)
                elif isinstance(segment, Cubic):
                    fields["control1"] = point(entity, f"{prefix}.control1", segment.control1)
                    fields["control2"] = point(entity, f"{prefix}.control2", segment.control2)
                segments.append(replace(segment, **fields))
            converted_geometry = Path(tuple(segments), geometry.closed)

        converted_width = length(entity, "width", entity.width)
        converted_segment_widths = tuple(
            length(entity, f"segment_widths[{index}]", width)
            for index, width in enumerate(entity.segment_widths)
        )
        converted_entities.append(
            replace(
                entity,
                geometry=converted_geometry,
                width=converted_width,
                segment_widths=converted_segment_widths,
            )
        )

    unused = set(selected_policies) - used_policies
    if unused:
        artwork_key, entity_key, field_path = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a dimensional field in this Artwork owner.",
            f"artwork[{artwork_key}].entities[id={entity_key}].{field_path}",
        )

    return replace(artwork, units=target, entities=tuple(converted_entities)), tuple(reports)


def entity_data(entity: Entity) -> Table:
    result = Table(
        tuple(
            sorted(
                {
                    "id": entity.id.value,
                    "kind": entity.kind.value,
                    "layer": entity.layer,
                    "geometry": geometry_data(entity.geometry),
                    "width": entity.width,
                    "filled": entity.filled,
                    "net": entity.net,
                    "parent": entity.parent,
                    "properties": entity.properties,
                }.items()
            )
        )
    )
    return (
        result.with_field("segment_widths", entity.segment_widths)
        if entity.segment_widths
        else result
    )


def entity_from_data(
    data: Table,
    *,
    identity: EntityId | None = None,
    parent: str | None = None,
) -> Entity:
    allowed = {"id", "kind", "layer", "geometry", "width", "filled", "net", "parent", "properties"}
    supplied = {key for key, _ in data.entries}
    if not {"kind", "layer", "geometry"} <= supplied or not supplied <= allowed | {
        "segment_widths"
    }:
        raise PlainEDAError("INVALID_ARTWORK_ENTITY", "Unexpected or missing entity fields.")
    raw_identity = data.get("id")
    if raw_identity is None and identity is None:
        raise PlainEDAError("INVALID_ARTWORK_ENTITY", "An internal occurrence key is required.")
    raw_parent = data.get("parent")
    if raw_parent is not None and parent is not None:
        raise PlainEDAError("INVALID_ARTWORK_ENTITY", "A void cannot declare two owners.")
    width, filled = data.get("width", 0), data.get("filled", False)
    if (
        isinstance(width, bool)
        or not isinstance(width, int | Decimal)
        or not isinstance(filled, bool)
    ):
        raise PlainEDAError("INVALID_ARTWORK_ENTITY", "Invalid width or fill state.")
    try:
        kind = Kind(text(data.get("kind")))
    except ValueError as exc:
        raise PlainEDAError("INVALID_ARTWORK_KIND", "Unknown artwork kind.") from exc
    selected_identity = EntityId(text(raw_identity)) if raw_identity is not None else identity
    if selected_identity is None:
        raise PlainEDAError("INVALID_ARTWORK_ENTITY", "An internal occurrence key is required.")
    return Entity(
        selected_identity,
        kind,
        text(data.get("layer")),
        geometry_from_data(table(data.get("geometry"))),
        number(width),
        filled,
        text(data.get("net", "")),
        text(raw_parent) if raw_parent is not None else (parent or ""),
        table(data.get("properties", Table())),
        tuple(number(value) for value in sequence(data.get("segment_widths", ()))),
    )


def artwork_data(artwork: Artwork) -> Table:
    result = Table(
        (
            ("accuracy", artwork.units.accuracy),
            ("entities", tuple(entity_data(entity) for entity in artwork.entities)),
            ("id", artwork.id),
            ("schema", "plaineda/artwork/1"),
            ("units", artwork.units.name),
        )
    )

    return result.with_field("layer", artwork.layer) if artwork.layer else result


def semantic_data(artwork: Artwork) -> Table:
    """Compare editable geometry as an occurrence multiset with nested ownership."""
    children: dict[str, list[Entity]] = {}
    roots: list[Entity] = []
    for entity in artwork.entities:
        if entity.parent:
            children.setdefault(entity.parent, []).append(entity)
        else:
            roots.append(entity)

    def semantic_occurrence(entity: Entity) -> Table:
        return entity_data(entity).without("id", "parent").with_field(
            "geometry", geometry_witness_data(entity.geometry)
        )

    rows: list[Table] = []
    for entity in roots:
        row = semantic_occurrence(entity)
        voids = tuple(
            sorted(
                (semantic_occurrence(child) for child in children.get(entity.id.value, ())),
                key=canonical_json,
            )
        )
        if voids:
            row = row.with_field("voids", voids)
        rows.append(row)
    rows.sort(key=canonical_json)
    return artwork_data(artwork).with_field("entities", tuple(rows))


def artwork_from_data(data: Table, *, identity: str | None = None) -> Artwork:
    required = {"schema", "accuracy", "entities"}
    fields = {key for key, _ in data.entries}
    if (
        not required <= fields
        or not fields <= required | {"id", "layer", "unit", "units"}
        or not fields & {"id", "layer"}
        or ("unit" in fields) == ("units" in fields)
    ):
        raise PlainEDAError("INVALID_ARTWORK", "Unexpected or missing artwork document fields.")
    if data.get("schema") != "plaineda/artwork/1":
        raise PlainEDAError("UNKNOWN_SCHEMA", "Unsupported artwork schema.")
    accuracy = data.get("accuracy")
    if isinstance(accuracy, bool) or not isinstance(accuracy, int):
        raise PlainEDAError("INVALID_ACCURACY", "Accuracy requires an integer.")
    layer = text(data.get("layer", ""))
    # Masters retain a document key even when their geometry is scoped to a
    # layer. Prefer that key so two masters on the same layer do not receive
    # colliding in-memory occurrence keys. Ordinary layer documents omit id.
    scope = identity or text(data.get("id", "")) or layer
    scope_digest = sha256(scope.encode("utf-8")).hexdigest()[:16]
    occurrence = 0

    def next_identity() -> EntityId:
        nonlocal occurrence
        occurrence += 1
        return EntityId(f"entity:source:{scope_digest}:{occurrence}")

    entities: list[Entity] = []
    for raw in sequence(data.get("entities")):
        row = table(raw)
        if layer:
            if row.get("layer") is not None and row.get("layer") != layer:
                raise PlainEDAError(
                    "ARTWORK_LAYER_MISMATCH", "An entity contradicts its layer source."
                )
            row = row.with_field("layer", layer)
        raw_voids = row.get("voids")
        if raw_voids is not None:
            if row.get("parent") is not None or row.get("kind") == Kind.VOID.value:
                raise PlainEDAError(
                    "INVALID_VOID_PARENT", "A void is nested under exactly one shape owner."
                )
            owner = entity_from_data(
                row.without("voids"),
                identity=None if row.get("id") is not None else next_identity(),
            )
            if owner.kind not in {Kind.SHAPE, Kind.RECTANGLE, Kind.CIRCLE}:
                raise PlainEDAError("INVALID_VOID_PARENT", "Only a closed shape can own voids.")
            entities.append(owner)
            for child_raw in sequence(raw_voids):
                child = table(child_raw)
                if child.get("voids") is not None or child.get("kind") != Kind.VOID.value:
                    raise PlainEDAError("INVALID_VOID_PARENT", "A nested void must be a leaf.")
                if layer:
                    if child.get("layer") is not None and child.get("layer") != layer:
                        raise PlainEDAError(
                            "ARTWORK_LAYER_MISMATCH", "A void contradicts its layer source."
                        )
                    child = child.with_field("layer", layer)
                entities.append(
                    entity_from_data(
                        child,
                        identity=None if child.get("id") is not None else next_identity(),
                        parent=owner.id.value,
                    )
                )
            continue
        entities.append(
            entity_from_data(
                row, identity=None if row.get("id") is not None else next_identity()
            )
        )
    return Artwork(
        identity or text(data.get("id", layer)),
        Units(text(data.get("units", data.get("unit"))), accuracy),
        tuple(entities),
        layer,
    )
