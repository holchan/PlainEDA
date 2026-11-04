"""Judge live artwork independently of native construction plans."""

from collections import Counter
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.footprint.artwork import Artwork, entity_data
from plaineda.footprint.artwork_io import by_layer
from plaineda.footprint.package import Footprint
from plaineda.native.allegro import artwork_reader, curves, source_comparator
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.observation import NativeObject, Observation


def _bundles(artwork: Artwork, omitted: frozenset[str]) -> Counter[str]:
    result: Counter[str] = Counter()
    for owner in artwork.entities:
        if owner.owner is not None:
            continue
        root = entity_data(owner).without("id", "parent", *omitted)
        voids = tuple(
            sorted(
                canonical_json(entity_data(child).without("id", "parent", *omitted))
                for child in artwork.entities
                if child.owner is owner
            )
        )
        result[canonical_json((root, voids))] += 1
    return result


def _simple_state_mismatch(source: Artwork, observed: Artwork) -> str | None:
    full = _bundles(source, frozenset())
    if full == _bundles(observed, frozenset()):
        return None
    for field, code in (("kind", "NATIVE_KIND_MISMATCH"), ("net", "NATIVE_NET_MISMATCH")):
        if _bundles(source, frozenset({field})) == _bundles(observed, frozenset({field})):
            return code
    return None


def verify(
    footprint: Footprint,
    observation: Observation,
    identified: dict[str, NativeObject],
    curve_tolerance: Decimal | None = None,
    *,
    snapshot: artwork_reader.Snapshot | None = None,
    derived_members: frozenset[str] = frozenset(),
) -> tuple[Normalization, ...]:
    units = footprint.units
    normalizations: list[Normalization] = []

    live = snapshot or artwork_reader.read(
        observation,
        units,
        footprint.id,
        derived_members=derived_members,
    )
    expected_artworks = tuple(
        curves.lower_artwork(artwork, units, curve_tolerance)
        for artwork in by_layer(tuple(artwork for _, artwork in footprint.artworks))
        if artwork.entities
    )
    actual_artworks = tuple(artwork for artwork in by_layer(live.documents) if artwork.entities)
    expected_by_layer = {artwork.layer: artwork for artwork in expected_artworks}
    actual_by_layer = {artwork.layer: artwork for artwork in actual_artworks}
    if set(expected_by_layer) != set(actual_by_layer):
        raise PlainEDAError(
            "NATIVE_SOURCE_MISMATCH", "Artwork layer membership differs."
        )
    for layer, source in expected_by_layer.items():
        mismatch = _simple_state_mismatch(source, actual_by_layer[layer])
        if mismatch is not None:
            raise PlainEDAError(mismatch, "Native Artwork changed a typed owner fact.", layer)
        # This independent multiset/ownership comparison covers every
        # occurrence directly; it has no auxiliary per-occurrence identity path.
        records = source_comparator.artwork(source, actual_by_layer[layer])
        normalizations.extend(
            records
        )
    return tuple(normalizations)
