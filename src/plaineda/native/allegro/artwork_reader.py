"""Decode live native artwork into the shared model without copying a native seed."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Entity,
    Kind,
    Path,
    entity_data,
    geometry_witness_data,
)
from plaineda.native.allegro import curves, families, metadata
from plaineda.native.allegro.contacts import numeric, related
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.identities import entity_identity
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    NativeValue,
    Observation,
)
from plaineda.native.allegro.property_reader import ADMINISTRATIVE
from plaineda.native.allegro.property_values import decode as property_value


@dataclass(frozen=True)
class Snapshot:
    documents: tuple[Artwork, ...]
    locators: tuple[tuple[EntityId, str], ...]
    members: frozenset[str]


def properties(value: NativeValue) -> Table:
    """Keep every scalar assignment; reserved metadata is classified separately."""
    if value is None:
        return Table()
    if not isinstance(value, tuple):
        raise PlainEDAError("INVALID_NATIVE_PROPERTIES", "Expected property associations.")
    fields: list[tuple[str, str | int | Decimal | bool]] = []
    names: set[str] = set()
    for raw in value:
        if not isinstance(raw, tuple) or len(raw) != 2 or not isinstance(raw[0], str):
            raise PlainEDAError("INVALID_NATIVE_PROPERTIES", "Invalid property association.")
        name, data = raw[0], raw[1]
        if name.casefold() in names:
            raise PlainEDAError("INVALID_NATIVE_PROPERTIES", "Duplicate native property name.")
        names.add(name.casefold())
        if name == "PLAINEDA_ENTITY_ID":
            continue
        if name.upper().startswith("PLAINEDA_"):
            raise PlainEDAError("NATIVE_METADATA_UNSUPPORTED", "Unknown owned property.", name)
        if not isinstance(data, str | int | Decimal | bool):
            raise PlainEDAError(
                "NATIVE_PROPERTY_UNSUPPORTED", "A property needs a scalar value.", name
            )
        fields.append((name, data))
    return Table(tuple(sorted(fields)))


def descendants(owner: NativeObject, observed: Observation) -> frozenset[str]:
    """Partition nested geometry by its native owner, never by layer or filename."""
    members: set[str] = set()

    def visit(item: NativeObject, trail: frozenset[str]) -> None:
        if item.locator in trail:
            raise PlainEDAError(
                "NATIVE_PARENT_CYCLE", "Native artwork contains an ownership cycle."
            )
        if item.locator in members:
            return
        members.add(item.locator)
        fields = dict(item.attributes.entries)
        for key in ("children", "segments", "voids"):
            for child in related(fields.get(key), observed):
                visit(child, trail | {item.locator})

    visit(owner, frozenset())
    return frozenset(members)


def read(
    observed: Observation,
    units: Units,
    artifact: EntityId,
    *,
    owner: NativeObject | None = None,
    catalog: metadata.ArtworkIdentity | None = None,
    derived_members: frozenset[str] = frozenset(),
) -> Snapshot:
    if not (
        observed.design_type[0] == "SYMBOL" and observed.design_type[1] in families.FAMILIES
    ) and not (owner is not None and observed.design_type == ("LAYOUT", "BOARD")):
        raise PlainEDAError("NATIVE_TYPE_MISMATCH", "Artwork extraction needs a Footprint symbol.")
    root = observed.object(observed.root)
    frame = metadata.read(observed) if owner is None else None
    if frame is not None and frame.catalog.artifact != artifact:
        raise PlainEDAError(
            "NATIVE_ARTIFACT_ID_MISMATCH", "The identity catalog belongs to another artifact."
        )
    carrier = curves.read(observed, units) if owner is None else None
    catalogs = frame.catalog.artworks if frame else ((catalog,) if catalog else ())
    excluded = (
        frozenset[str]().union(
            *(
                descendants(item, observed)
                for item in related(root.attributes.get("symdefs"), observed)
            )
        )
        if owner is None
        else frozenset[str]()
    )
    included = descendants(owner, observed) if owner is not None else None

    def native_geometry(item: NativeObject) -> Circle | Path:
        return geometry(item, observed, units, extra_digits=1 if owner is not None else 0)

    source_kinds = {
        member.id.value: member.kind for document in catalogs for member in document.entities
    }
    child_ids: set[str] = set()
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        for name in ("segments", "voids"):
            child_ids.update(child.locator for child in related(fields.get(name), observed))
    native_roots = tuple(
        item
        for item in observed.objects
        if item.attributes.get("objType") in {"line", "arc", "path", "shape", "polygon"}
        and item.locator not in child_ids
        and item.locator not in excluded
        and item.locator not in derived_members
        and (included is None or item.locator in included)
    )
    namespace = uuid5(NAMESPACE_URL, artifact.value)
    counters: Counter[str] = Counter()
    identities: set[EntityId] = set()
    members: set[str] = set()
    entities: dict[str, Entity] = {}
    locators: dict[EntityId, str] = {}
    holes: list[tuple[NativeObject, EntityId]] = []
    dictionaries: dict[str, Fields] = {}
    records = dict(observed.inventory).get("property_definitions")
    for record in records if isinstance(records, tuple) else ():
        definition = Fields.from_native(record)
        name = definition.get("name")
        if not isinstance(name, str) or name.casefold() in dictionaries:
            raise PlainEDAError(
                "INVALID_NATIVE_PROPERTY", "Invalid or duplicate dictionary name."
            )
        dictionaries[name.casefold()] = definition

    def assignments(item: NativeObject) -> Table:
        raw = properties(item.properties)
        values: list[tuple[str, str | int | Decimal | bool]] = []
        for name, value in raw.entries:
            if name.upper() in ADMINISTRATIVE:
                continue
            if not isinstance(value, str | int | Decimal | bool):
                raise PlainEDAError(
                    "INVALID_NATIVE_PROPERTY", "A scalar assignment is required.", name
                )
            definition = dictionaries.get(name.casefold())
            if definition is None or not isinstance(data_type := definition.get("dataType"), str):
                raise PlainEDAError(
                    "NATIVE_PROPERTY_DICTIONARY_MISSING", "Missing master artwork dictionary.", name
                )
            unit_label = definition.get("units")
            if unit_label is not None and not isinstance(unit_label, str):
                raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Invalid property unit label.", name)
            values.append((name, property_value(value, data_type, units, unit_label or "")))
        return Table(tuple(values))

    def net_name(item: NativeObject) -> str:
        value = dict(item.attributes.entries).get("net")
        if value is None:
            return ""
        if not isinstance(value, Foreign):
            raise PlainEDAError("INVALID_NATIVE_NET", "Invalid artwork net relation.")
        fields = observed.object(value.representation).attributes
        if fields.get("objType") != "net" or not isinstance(name := fields.get("name"), str):
            raise PlainEDAError("INVALID_NATIVE_NET", "Missing artwork net name.")
        return name

    def decode(item: NativeObject, parent: str = "") -> Entity:
        fields = dict(item.attributes.entries)
        native_kind = fields["objType"]
        actual = native_geometry(item)
        if parent:
            kind = Kind.VOID
        elif native_kind in {"shape", "polygon"}:
            kind = Kind.RECTANGLE if fields.get("isRect") is True else Kind.SHAPE
        elif fields.get("isEtch") is True:
            kind = Kind.CLINE
        elif isinstance(actual, Circle):
            kind = Kind.CIRCLE
        elif native_kind == "arc" or (
            len(actual.segments) == 1 and isinstance(actual.segments[0], Arc)
        ):
            kind = Kind.ARC
        else:
            kind = Kind.LINE
        native_identity = entity_identity(item)
        if native_identity and source_kinds.get(native_identity) is Kind.LINE and kind is Kind.ARC:
            kind = Kind.LINE
        segments = (
            related(fields.get("segments"), observed)
            if native_kind in {"path", "shape", "polygon"}
            else (item,)
        )
        if not segments:
            raise PlainEDAError("NATIVE_EMPTY_ARTWORK", "Artwork has no observed boundary.")
        ordered_widths = tuple(
            numeric(segment.attributes.get("width"), units) for segment in segments
        )
        widths = set(ordered_widths)
        if len(widths) != 1 and kind not in {Kind.LINE, Kind.CLINE}:
            raise PlainEDAError(
                "NATIVE_VARIABLE_WIDTH_UNSUPPORTED",
                "Variable area-boundary strokes need their own route.",
            )
        layer = fields.get("layer")
        if not isinstance(layer, str):
            raise PlainEDAError("INVALID_NATIVE_LAYER", "Missing artwork layer.")
        for segment in segments:
            if segment.attributes.get("layer") != layer:
                raise PlainEDAError(
                    "NATIVE_SEGMENT_LAYER_MISMATCH", "Boundary members changed layer."
                )
            if segment != item and segment.properties is not None:
                raise PlainEDAError(
                    "NATIVE_SEGMENT_PROPERTIES_UNSUPPORTED",
                    "Boundary properties need a segment owner.",
                )
            members.add(segment.locator)
        for unsupported in (
            "fillPatterns",
            "dynamicGroup",
            "taper",
            "fillet",
            "region",
            "cavity",
            "shapeAuto",
            "autoObject",
            "autoKeepoutType",
            "priority",
        ):
            if fields.get(unsupported) is not None:
                raise PlainEDAError(
                    "NATIVE_ARTWORK_STATE_UNSUPPORTED",
                    "Artwork needs a dedicated state decoder.",
                    unsupported,
                )
        value = Entity(
            EntityId("entity:pending"),
            kind,
            layer,
            actual,
            ordered_widths[0],
            fields.get("fill") is True if not parent else False,
            net_name(item),
            parent,
            assignments(item),
            ordered_widths if len(widths) > 1 else (),
        )
        if native_identity:
            identity = EntityId(native_identity)
        else:
            signature = digest(
                entity_data(value)
                .without("id")
                .with_field("geometry", geometry_witness_data(actual))
            )
            ordinal = counters[signature]
            counters[signature] += 1
            identity = EntityId("entity:" + str(uuid5(namespace, f"artwork/{signature}/{ordinal}")))
        if identity in identities:
            raise PlainEDAError(
                "NATIVE_ID_COLLISION", "Native objects share an identity.", identity.value
            )
        identities.add(identity)
        actual = curves.restore(identity.value, actual, carrier)
        members.add(item.locator)
        locators[identity] = item.locator
        return Entity(
            identity,
            value.kind,
            value.layer,
            actual,
            value.width,
            value.filled,
            value.net,
            value.parent,
            value.properties,
            value.segment_widths,
        )

    # Handles affect neither initial identities nor serialization order.
    def sort_key(item: NativeObject) -> str:
        return digest(
            Table(
                (
                    ("geometry", geometry_witness_data(native_geometry(item))),
                    ("kind", str(item.attributes.get("objType"))),
                    ("layer", str(item.attributes.get("layer"))),
                    ("properties", properties(item.properties)),
                )
            )
        )

    for item in sorted(native_roots, key=sort_key):
        entity = decode(item)
        entities[entity.id.value] = entity
        for hole in related(dict(item.attributes.entries).get("voids"), observed):
            holes.append((hole, entity.id))
    for item, parent in sorted(holes, key=lambda pair: (pair[1].value, sort_key(pair[0]))):
        entity = decode(item, parent.value)
        entities[entity.id.value] = entity
    if frame is not None and not catalogs and not entities:
        return Snapshot(
            (), tuple(sorted(locators.items(), key=lambda pair: pair[0].value)), frozenset(members)
        )
    document_ids = tuple(document.key for document in catalogs) or tuple(
        sorted({entity.layer for entity in entities.values() if entity.kind is not Kind.VOID})
    )
    groups: list[list[Entity]] = [[] for _ in document_ids]
    assigned: dict[str, int] = {}
    group_index: dict[str, int] = {layer: index for index, layer in enumerate(document_ids)}
    if catalogs:
        for index, document in enumerate(catalogs):
            for member in document.entities:
                if member.id.value in entities:
                    assigned[member.id.value] = index
                    groups[index].append(entities[member.id.value])
    else:
        for key, entity in entities.items():
            if entity.kind is not Kind.VOID:
                index = group_index[entity.layer]
                assigned[key] = index
                groups[index].append(entity)
    additions = sorted(entities.keys() - assigned.keys())
    document_layers: dict[str, set[int]] = {}
    if catalogs:
        for index, document in enumerate(catalogs):
            if "/" in document.key:
                document_layers.setdefault(document.key, set()).add(index)
            for member in document.entities:
                entity = entities.get(member.id.value)
                if entity is not None:
                    document_layers.setdefault(entity.layer, set()).add(index)
    for key in additions:
        if entities[key].kind is not Kind.VOID:
            if not catalogs:
                index = group_index[entities[key].layer]
            else:
                candidates = document_layers.get(entities[key].layer, set())
                if not candidates and len(catalogs) == 1:
                    candidates = {0}
                if len(candidates) != 1:
                    raise PlainEDAError(
                        "NATIVE_ARTWORK_LAYER_UNAVAILABLE",
                        "A native occurrence cannot be assigned to one source layer document.",
                        entities[key].layer,
                    )
                index = next(iter(candidates))
            assigned[key] = index
            groups[index].append(entities[key])
    for key in additions:
        entity = entities[key]
        if entity.kind is Kind.VOID:
            index = assigned[entity.parent]
            assigned[key] = index
            groups[index].append(entity)
    documents: list[Artwork] = []
    for identity, rows in zip(document_ids, groups, strict=True):
        if "/" not in identity:
            documents.append(Artwork(identity, units, tuple(rows)))
            continue
        # Layer changes are read from live entities. The catalog is not a cached
        # replacement for the native layer; empty scopes retain their declaration.
        layers = sorted({entity.layer for entity in rows} or {identity})
        documents.extend(
            Artwork(layer, units, tuple(entity for entity in rows if entity.layer == layer), layer)
            for layer in layers
        )
    return Snapshot(
        tuple(documents),
        tuple(sorted(locators.items(), key=lambda pair: pair[0].value)),
        frozenset(members),
    )
