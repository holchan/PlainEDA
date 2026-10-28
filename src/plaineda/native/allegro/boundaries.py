"""Prove native boundary indexes from uniquely owned canonical geometry."""

from plaineda.footprint.artwork import Kind
from plaineda.native.allegro.observation import Foreign, Observation
from plaineda.native.allegro.source_reader import Decoded

LAYERS = {
    "keepinPlace": "PACKAGE KEEPIN/ALL",
    "keepinRoute": "ROUTE KEEPIN/ALL",
    "designOutline": "BOARD GEOMETRY/DESIGN_OUTLINE",
}


def owner(observed: Observation, decoded: Decoded, field: str) -> str | None:
    layer = LAYERS.get(field)
    if layer is None:
        return None
    locators = dict(decoded.locators)
    candidates = tuple(
        locators[entity.id]
        for artwork in decoded.sources.artworks
        for entity in artwork.entities
        if entity.layer == layer
        and entity.kind in {Kind.SHAPE, Kind.RECTANGLE}
        and entity.id in locators
    )
    if len(candidates) != 1:
        return None
    native = observed.object(candidates[0])
    fields = dict(native.attributes.entries)
    if fields.get("layer") != layer or fields.get("objType") not in {"shape", "polygon"}:
        return None
    return candidates[0]


def derived(observed: Observation, decoded: Decoded, field: str) -> bool:
    value = observed.object(observed.root).attributes.get(field)
    return isinstance(value, Foreign) and value.representation == owner(observed, decoded, field)
