"""Canonical editable Footprint artwork as deterministic TOML."""

from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, dumps
from plaineda.core.geometry import geometry_source_data
from plaineda.core.source_graph import SourceGraph
from plaineda.footprint.artwork import (
    Artwork,
    Entity,
    Kind,
    artwork_data,
    artwork_from_data,
    entity_data,
)


def by_layer(artworks: tuple[Artwork, ...]) -> tuple[Artwork, ...]:
    """Group ordinary geometry by its exact layer, never by paths or byte counts."""
    entities: dict[str, list[Entity]] = {}
    owners: dict[str, list[Artwork]] = {}
    for artwork in artworks:
        layers = {entity.layer for entity in artwork.entities}
        if artwork.layer:
            layers.add(artwork.layer)
        for layer in layers:
            owners.setdefault(layer, []).append(artwork)
            entities.setdefault(layer, []).extend(
                entity for entity in artwork.entities if entity.layer == layer
            )
    result: list[Artwork] = []
    for layer in sorted(entities):
        inputs = owners[layer]
        if any(artwork.units != inputs[0].units for artwork in inputs[1:]):
            raise PlainEDAError(
                "ARTWORK_UNIT_MISMATCH",
                "Artwork grouped on one layer must share its unit/accuracy contract.",
                layer,
            )
        result.append(Artwork(layer, inputs[0].units, tuple(entities[layer]), layer))
    return tuple(result)


def source_data(artwork: Artwork, *, scoped: bool = True, preserve_id: bool = False) -> Table:
    """Write occurrences without private IDs and nest voids under their shape owner."""
    document = artwork_data(artwork)
    layers = {entity.layer for entity in artwork.entities}
    layer = (artwork.layer or (next(iter(layers)) if len(layers) == 1 else "")) if scoped else ""

    def occurrence(entity: Entity) -> Table:
        row = entity_data(entity)
        row = row.without("id", "parent")
        if layer:
            row = row.without("layer")
        for field, default in (
            ("width", 0),
            ("filled", False),
            ("net", ""),
            ("properties", Table()),
        ):
            if row.get(field) == default:
                row = row.without(field)
        geometry = geometry_source_data(entity.geometry)
        if geometry.get("closed") is False:
            geometry = geometry.without("closed")
        return row.with_field("geometry", geometry)

    entities: list[Table] = []
    for entity in artwork.entities:
        if entity.owner is not None:
            continue
        row = occurrence(entity)
        owned_voids = [child for child in artwork.entities if child.owner is entity]
        if owned_voids:
            if entity.kind not in {Kind.SHAPE, Kind.RECTANGLE, Kind.CIRCLE}:
                raise PlainEDAError(
                    "INVALID_VOID_PARENT", "Only a closed shape can own artwork voids."
                )
            void_rows = [occurrence(void) for void in owned_voids]
            void_rows.sort(key=canonical_json)
            row = row.with_field("voids", tuple(void_rows))
        entities.append(row)
    # Canonicalize by authored facts only. Equal occurrences remain repeated
    # rows and acquire no occurrence rank or persistent identity.
    entities.sort(key=canonical_json)
    document = document.with_field("entities", tuple(entities))
    if layer:
        document = document.with_field("layer", layer)
        if not preserve_id:
            document = document.without("id")
    return document


def read(path: Path) -> Artwork:
    return SourceGraph().resolve(path, artwork_from_data).value


def write(path: Path, artwork: Artwork, *, preserve_id: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        dumps(source_data(artwork, preserve_id=preserve_id)), encoding="utf-8", newline="\n"
    )


def write_sources(path: Path, artwork: Artwork, *, preserve_id: bool = False) -> None:
    """Write one logical artwork source without byte-driven partitions."""
    write(path, artwork, preserve_id=preserve_id)
