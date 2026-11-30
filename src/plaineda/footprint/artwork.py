"""Model editable 2D geometry and compile freeform curves under an explicit error bound."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import Enum
from fractions import Fraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, sequence, table, text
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
from plaineda.core.geometry import stroke_path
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
    # Legacy source hints only. Canonical entities have no occurrence ID or
    # parent string; native ownership is represented by the direct reference.
    id: EntityId | None
    kind: Kind
    layer: str
    geometry: Geometry
    width: Decimal = Decimal(0)
    filled: bool = False
    net: str = ""
    parent: str = ""
    properties: Table = Table()
    segment_widths: tuple[Decimal, ...] = ()
    owner: Entity | None = field(default=None, compare=False, repr=False)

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
        if self.owner is not None and self.parent:
            raise PlainEDAError(
                "INVALID_VOID_PARENT", "A void cannot carry both a direct and legacy owner."
            )
        if (self.kind is Kind.VOID) != bool(self.parent or self.owner is not None):
            raise PlainEDAError(
                "INVALID_VOID_PARENT", "Only a void requires an explicit shape owner."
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
        identities = [entity.id.value for entity in self.entities if entity.id is not None]
        if len(identities) != len(set(identities)):
            raise PlainEDAError("DUPLICATE_ID", "Legacy Artwork source IDs are duplicated.")
        by_id = {entity.id.value: entity for entity in self.entities if entity.id is not None}
        normalized: list[Entity] = []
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
                        entity.id.value if entity.id is not None else entity.layer,
                    )
                entity = replace(entity, parent="", owner=parent)
            normalized.append(entity)
        members = tuple(normalized)
        occurrence_counts: dict[int, int] = {}
        for entity in members:
            occurrence_counts[id(entity)] = occurrence_counts.get(id(entity), 0) + 1
        for entity in members:
            if entity.owner is not None and (
                entity.kind is not Kind.VOID
                or not any(entity.owner is candidate for candidate in members)
                or entity.owner.kind not in {Kind.SHAPE, Kind.RECTANGLE, Kind.CIRCLE}
                or entity.owner.layer != entity.layer
            ):
                raise PlainEDAError(
                    "INVALID_VOID_PARENT",
                    "A void must reference one compatible shape in the same Artwork.",
                    entity.layer,
                )
            if entity.owner is not None and occurrence_counts[id(entity.owner)] != 1:
                raise PlainEDAError(
                    "INVALID_VOID_PARENT",
                    "A void owner must identify one occurrence; the same owner object "
                    "appears more than once.",
                    entity.layer,
                )
        object.__setattr__(self, "entities", members)

    def with_entities(self, entities: tuple[Entity, ...]) -> Artwork:
        """Keep explicit member edges; rewire stale owners through positional replacements."""
        members = {id(entity) for entity in entities}
        replacements: dict[int, Entity] = {}
        ambiguous: set[int] = set()
        for source, target in zip(self.entities, entities, strict=True):
            key = id(source)
            if key in replacements and replacements[key] is not target:
                ambiguous.add(key)
            replacements[key] = target
        rewired: list[Entity] = []
        for entity in entities:
            if entity.owner is not None and id(entity.owner) not in members:
                key = id(entity.owner)
                if key in ambiguous:
                    raise PlainEDAError(
                        "INVALID_VOID_PARENT",
                        "A replaced void owner must identify one occurrence.",
                        entity.layer,
                    )
                if key in replacements:
                    entity = replace(entity, owner=replacements[key])
            rewired.append(entity)
        return replace(self, entities=tuple(rewired))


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

    def length(entity: Entity, occurrence: int, field_path: str, value: Decimal) -> Decimal:
        entity_key = entity.id.value if entity.id is not None else f"entities[{occurrence}]"
        entity_location = entity.id.value if entity.id is not None else str(occurrence)
        key = (artwork.id, entity_key, field_path)
        policy = selected_policies.get(key)
        if key in selected_policies:
            if key in used_policies:
                raise PlainEDAError(
                    "AMBIGUOUS_QUANTIZATION_POLICY",
                    "An Artwork quantization address identifies more than one dimensional field.",
                    f"{owner}.entities[{entity_location}].{field_path}",
                )
            used_policies.add(key)
        result = convert_length(
            value,
            artwork.units,
            target,
            owner=owner,
            field=f"entities[{entity_location}].{field_path}",
            quantization=policy or default_quantization,
        )
        reports.append(result)
        return result.emitted

    def point(entity: Entity, occurrence: int, path: str, value: Point) -> Point:
        return Point(
            length(entity, occurrence, f"{path}.x", value.x),
            length(entity, occurrence, f"{path}.y", value.y),
        )

    def radius_squared(endpoint: Point, center: Point) -> Fraction:
        dx = Fraction(endpoint.x) - Fraction(center.x)
        dy = Fraction(endpoint.y) - Fraction(center.y)
        return dx * dx + dy * dy

    converted_entities: list[Entity] = []
    for occurrence, entity in enumerate(artwork.entities):
        geometry = entity.geometry
        if isinstance(geometry, Circle):
            converted_geometry: Geometry = Circle(
                point(entity, occurrence, "geometry.center", geometry.center),
                length(entity, occurrence, "geometry.radius", geometry.radius),
            )
        else:
            segments: list[Segment] = []
            for index, segment in enumerate(geometry.segments):
                prefix = f"geometry.segments[{index}]"
                fields = {
                    "start": point(entity, occurrence, f"{prefix}.start", segment.start),
                    "end": point(entity, occurrence, f"{prefix}.end", segment.end),
                }
                if isinstance(segment, Arc):
                    fields["center"] = point(entity, occurrence, f"{prefix}.center", segment.center)
                    source_start = radius_squared(segment.start, segment.center)
                    source_end = radius_squared(segment.end, segment.center)
                    converted_start = fields["start"]
                    converted_end = fields["end"]
                    converted_center = fields["center"]
                    converted_start_radius = radius_squared(converted_start, converted_center)
                    converted_end_radius = radius_squared(converted_end, converted_center)
                    if (
                        source_start == source_end
                        and converted_start_radius != converted_end_radius
                    ):
                        entity_location = (
                            entity.id.value if entity.id is not None else str(occurrence)
                        )
                        raise PlainEDAError(
                            "INVALID_ARC",
                            "Unit conversion changed a circular arc to unequal endpoint radii.",
                            f"artwork[{artwork.id}].entities[{entity_location}].{prefix}",
                        )
                elif isinstance(segment, Cubic):
                    fields["control1"] = point(
                        entity, occurrence, f"{prefix}.control1", segment.control1
                    )
                    fields["control2"] = point(
                        entity, occurrence, f"{prefix}.control2", segment.control2
                    )
                segments.append(replace(segment, **fields))
            converted_geometry = Path(tuple(segments), geometry.closed)

        converted_width = length(entity, occurrence, "width", entity.width)
        converted_segment_widths = tuple(
            length(entity, occurrence, f"segment_widths[{index}]", width)
            for index, width in enumerate(entity.segment_widths)
        )
        if converted_segment_widths and converted_width != converted_segment_widths[0]:
            entity_location = entity.id.value if entity.id is not None else str(occurrence)
            raise PlainEDAError(
                "CONFLICTING_WIDTH_QUANTIZATION",
                "Quantization produced different values for the path width and its first "
                "segment width; these source fields must remain equal.",
                f"artwork[{artwork.id}].entities[{entity_location}].width / segment_widths[0]",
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
        entity_location = entity_key
        matching_entities = [
            entity.id.value if entity.id is not None else str(occurrence)
            for occurrence, entity in enumerate(artwork.entities)
            if (entity.id.value if entity.id is not None else f"entities[{occurrence}]")
            == entity_key
        ]
        if len(matching_entities) == 1:
            entity_location = matching_entities[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a dimensional field in this Artwork owner.",
            f"artwork[{artwork_key}].entities[{entity_location}].{field_path}",
        )
    converted_artwork = replace(artwork, units=target).with_entities(tuple(converted_entities))
    return converted_artwork, tuple(reports)


def entity_data(entity: Entity) -> Table:
    fields: dict[str, Value] = {
        "kind": entity.kind.value,
        "layer": entity.layer,
        "geometry": geometry_data(entity.geometry),
        "width": entity.width,
        "filled": entity.filled,
        "net": entity.net,
        "properties": entity.properties,
    }
    if entity.id is not None:
        fields["id"] = entity.id.value
    if entity.parent:
        fields["parent"] = entity.parent
    result = Table(tuple(sorted(fields.items())))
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
    direct_owner: Entity | None = None,
) -> Entity:
    allowed = {"id", "kind", "layer", "geometry", "width", "filled", "net", "parent", "properties"}
    supplied = {key for key, _ in data.entries}
    if not {"kind", "layer", "geometry"} <= supplied or not supplied <= allowed | {
        "segment_widths"
    }:
        raise PlainEDAError("INVALID_ARTWORK_ENTITY", "Unexpected or missing entity fields.")
    raw_identity = data.get("id")
    raw_parent = data.get("parent")
    if (raw_parent is not None and parent is not None) or (
        direct_owner is not None and (raw_parent is not None or parent is not None)
    ):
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
        direct_owner,
    )


def artwork_data(artwork: Artwork) -> Table:
    rows: list[Table] = []
    for entity in artwork.entities:
        if entity.owner is not None:
            continue
        row = entity_data(entity)
        voids = tuple(entity_data(child) for child in artwork.entities if child.owner is entity)
        if voids:
            row = row.with_field("voids", voids)
        rows.append(row)
    result = Table(
        (
            ("accuracy", artwork.units.accuracy),
            ("entities", tuple(rows)),
            ("id", artwork.id),
            ("schema", "plaineda/artwork/1"),
            ("units", artwork.units.name),
        )
    )

    return result.with_field("layer", artwork.layer) if artwork.layer else result


def semantic_data(artwork: Artwork) -> Table:
    """Compare editable geometry as an occurrence multiset with nested ownership."""
    roots = tuple(entity for entity in artwork.entities if entity.owner is None)

    def semantic_occurrence(entity: Entity) -> Table:
        return entity_witness_data(entity)

    rows: list[Table] = []
    for entity in roots:
        row = semantic_occurrence(entity)
        voids = tuple(
            sorted(
                (semantic_occurrence(child) for child in artwork.entities if child.owner is entity),
                key=canonical_json,
            )
        )
        if voids:
            row = row.with_field("voids", voids)
        rows.append(row)
    rows.sort(key=canonical_json)
    return artwork_data(artwork).with_field("entities", tuple(rows))


def entity_witness_data(entity: Entity) -> Table:
    """Inspect effective stroke assignments without changing authored geometry or widths."""
    if isinstance(entity.geometry, Path) and entity.kind in {Kind.LINE, Kind.CLINE}:
        geometry, widths = stroke_path(
            entity.geometry,
            entity.segment_widths or (entity.width,) * len(entity.geometry.segments),
        )
        return entity_data(
            replace(entity, geometry=geometry, width=widths[0], segment_widths=widths)
        ).without("id", "parent")
    return (
        entity_data(entity)
        .without("id", "parent")
        .with_field("geometry", geometry_witness_data(entity.geometry))
    )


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
                        direct_owner=owner,
                    )
                )
            continue
        entities.append(entity_from_data(row))
    return Artwork(
        identity or text(data.get("id", layer)),
        Units(text(data.get("units", data.get("unit"))), accuracy),
        tuple(entities),
        layer,
    )
