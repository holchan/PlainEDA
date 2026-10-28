"""Judge live artwork independently of native construction plans."""

from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.footprint.artwork import Kind
from plaineda.footprint.artwork_io import by_layer
from plaineda.footprint.package import Footprint
from plaineda.native.allegro import artwork_reader, curves, source_comparator, voids
from plaineda.native.allegro.contacts import numeric as _native_number
from plaineda.native.allegro.contacts import related as objects_related
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.geometry_comparator import verify as verify_geometry
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import Foreign, NativeObject, Observation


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
    entities = tuple(entity for _, artwork in footprint.artworks for entity in artwork.entities)
    keyed_ids = {entity.id.value for entity in entities if entity.id.value in identified}
    keyed_entities = tuple(entity for entity in entities if entity.id.value in keyed_ids)
    voids.verify(keyed_entities, observation, identified)
    normalizations: list[Normalization] = []
    for entity in entities:
        if entity.id.value not in keyed_ids:
            continue
        entity = curves.lower(entity, units, curve_tolerance)
        item = identified[entity.id.value]
        actual = geometry(item, observation, units)
        normalization = verify_geometry(entity.geometry, actual, units, entity.id.value)
        if normalization is not None:
            normalizations.append(normalization)
        fields = item.attributes
        if fields.get("layer") != entity.layer:
            raise PlainEDAError(
                "NATIVE_LAYER_MISMATCH", "Reopened geometry changed layer.", entity.id.value
            )
        native_fields = dict(fields.entries)
        if entity.kind in {Kind.LINE, Kind.CLINE, Kind.ARC, Kind.CIRCLE} and (
            native_fields.get("isEtch") is True
        ) != (entity.kind is Kind.CLINE):
            raise PlainEDAError(
                "NATIVE_KIND_MISMATCH",
                "Reopened path changed its electrical or drawing semantics.",
                entity.id.value,
            )
        native_net = native_fields.get("net")
        net_name = ""
        if native_net is not None:
            if not isinstance(native_net, Foreign):
                raise PlainEDAError("INVALID_NATIVE_NET", "Invalid native net association.")
            net = observation.object(native_net.representation).attributes
            if net.get("objType") != "net" or not isinstance(net_name := net.get("name"), str):
                raise PlainEDAError("INVALID_NATIVE_NET", "Missing native net name.")
        if net_name != entity.net:
            raise PlainEDAError(
                "NATIVE_NET_MISMATCH", "Reopened artwork changed net assignment.", entity.id.value
            )
        if entity.kind in {Kind.SHAPE, Kind.RECTANGLE}:
            if fields.get("objType") != ("shape" if entity.filled else "polygon"):
                raise PlainEDAError(
                    "NATIVE_KIND_MISMATCH", "A native shape became a path.", entity.id.value
                )
            if (dict(fields.entries).get("fill") is True) != entity.filled:
                raise PlainEDAError(
                    "NATIVE_FILL_MISMATCH", "Reopened shape changed fill.", entity.id.value
                )
            if (fields.get("isRect") is True) != (entity.kind is Kind.RECTANGLE):
                raise PlainEDAError(
                    "NATIVE_KIND_MISMATCH",
                    "Reopened shape changed primitive identity.",
                    entity.id.value,
                )
        segments = (
            objects_related(fields.get("segments"), observation)
            if fields.get("objType") in {"path", "shape", "polygon"}
            else (item,)
        )
        actual_widths = tuple(
            _native_number(segment.attributes.get("width"), units) for segment in segments
        )
        expected_widths = entity.segment_widths or (entity.width,) * len(segments)
        if actual_widths != expected_widths:
            raise PlainEDAError(
                "NATIVE_WIDTH_MISMATCH", "Reopened geometry changed width.", entity.id.value
            )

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
        # This independent multiset/ownership comparison covers keyed and
        # unkeyed occurrences. Private IDs remain only an auxiliary route for
        # relations that still need migration, never the artwork comparator.
        records = source_comparator.artwork(source, actual_by_layer[layer])
        normalizations.extend(
            record for record in records if record.identity not in keyed_ids
        )
    return tuple(normalizations)
