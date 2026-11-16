"""Read legacy exact-curve carriers; new builds refuse lossy native projections."""

import re
from dataclasses import replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, equal, read_json, sequence, table, text
from plaineda.core.values import EntityId, Units, number
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Cubic,
    Entity,
    Geometry,
    Kind,
    Path,
    Segment,
    compile_curve,
    geometry_data,
    geometry_from_data,
    geometry_witness_data,
)
from plaineda.native.allegro import metadata
from plaineda.native.allegro.line_projection import terminal_retrace
from plaineda.native.allegro.observation import Observation

ATTACHMENT = "PLAINEDA_EXACT_CURVES_V1"


def lower(entity: Entity, units: Units, tolerance: Decimal | None = None) -> Entity:
    """Compile authored curves into certified native line proxies."""
    geometry = entity.geometry
    if not isinstance(geometry, Path):
        return entity
    if not any(isinstance(segment, Cubic) for segment in geometry.segments):
        projected = (
            terminal_retrace(geometry)
            if entity.kind is Kind.LINE and not entity.segment_widths
            else geometry
        )
        return entity if projected is geometry else replace(entity, geometry=projected)
    budget = tolerance if tolerance is not None else units.quantum * 4
    segments: list[Segment] = []
    projected_widths: list[Decimal] = []
    for index, segment in enumerate(geometry.segments):
        projected = (
            compile_curve(segment, budget, units.quantum)
            if isinstance(segment, Cubic)
            else (segment,)
        )
        segments.extend(projected)
        if entity.segment_widths:
            # A source width belongs to its authored segment. The certified
            # cubic approximation may expand that segment into several native
            # line edges; every edge keeps the same authored width. Native
            # per-edge width writes are separately characterized for paths.
            projected_widths.extend([entity.segment_widths[index]] * len(projected))
    return replace(
        entity,
        geometry=Path(tuple(segments), geometry.closed),
        segment_widths=tuple(projected_widths) if entity.segment_widths else (),
    )


def lower_artwork(
    artwork: Artwork, units: Units, tolerance: Decimal | None = None
) -> Artwork:
    """Project every entity while preserving its canonical source document."""
    entities = tuple(lower(entity, units, tolerance) for entity in artwork.entities)
    return artwork if entities == artwork.entities else artwork.with_entities(entities)


def requires_carrier(entity: Entity, units: Units, tolerance: Decimal | None = None) -> bool:
    """Recognize native projections used only by the legacy carrier reader."""
    if isinstance(entity.geometry, Path) and any(
        isinstance(segment, Cubic) for segment in entity.geometry.segments
    ):
        # New builds intentionally extract the native proxy primitives. The
        # legacy carrier reader remains for older databases that already have it.
        return False
    lowered = lower(entity, units, tolerance)
    return lowered is not entity or (
        entity.kind is Kind.LINE
        and isinstance(lowered.geometry, Path)
        and len(lowered.geometry.segments) == 1
        and isinstance(lowered.geometry.segments[0], Arc)
    )


def read(observation: Observation, units: Units) -> Table | None:
    """Validate an exact-curve carrier emitted by an older PlainEDA build."""
    frame = metadata.read(observation)
    value = dict(observation.inventory).get("exact_curves")
    if frame is not None and value is not None:
        raise PlainEDAError("NATIVE_STATE_CONFLICT", "Two competing owned native frames.")
    if frame is None and value is None:
        return None
    if frame is None and not isinstance(value, str):
        raise PlainEDAError(
            "INVALID_NATIVE_CURVE_CARRIER", "Exact curve attachment must contain JSON text."
        )
    if isinstance(value, str) and len(value.encode("utf-8")) > 500_000:
        raise PlainEDAError(
            "NATIVE_CURVE_CARRIER_LIMIT", "Exact curve metadata exceeds its attachment budget."
        )
    if frame is not None:
        data = frame.curves
    else:
        assert isinstance(value, str)
        data = table(read_json(value))
    if {key for key, _ in data.entries} != {"schema", "unit", "accuracy", "records"} or (
        data.get("schema")
        not in {"plaineda/native-exact-curves/1", "plaineda/native-exact-curves/2"}
        or data.get("unit") != units.name
        or data.get("accuracy") != units.accuracy
    ):
        raise PlainEDAError(
            "INVALID_NATIVE_CURVE_CARRIER", "Invalid legacy exact curve carrier contract."
        )
    seen: set[str] = set()
    for raw in sequence(data.require("records")):
        row = table(raw)
        if {key for key, _ in row.entries} != {"id", "source", "proxy", "tolerance"}:
            raise PlainEDAError(
                "INVALID_NATIVE_CURVE_CARRIER", "Invalid legacy exact curve record fields."
            )
        raw_identity = text(row.require("id"))
        # This compatibility carrier predates natural native names and its
        # record keys have always used the portable semantic-ID grammar.
        # EntityId now also carries lossless native-name aliases (which may
        # contain printable punctuation or spaces), so keep this legacy
        # attachment's narrower identity contract explicit here.
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,255}", raw_identity):
            raise PlainEDAError(
                "INVALID_NATIVE_CURVE_CARRIER", "Invalid legacy exact curve identity."
            )
        identity = EntityId(raw_identity).value
        if identity in seen:
            raise PlainEDAError("INVALID_NATIVE_CURVE_CARRIER", "Duplicate exact curve identity.")
        seen.add(identity)
        source = geometry_from_data(table(row.require("source")))
        if not isinstance(source, Path):
            raise PlainEDAError(
                "INVALID_NATIVE_CURVE_CARRIER", "Exact geometry records require a path source."
            )
        budget = number(row.require("tolerance"))
        cubic = any(isinstance(segment, Cubic) for segment in source.segments)
        if not cubic and (
            data.get("schema") != "plaineda/native-exact-curves/2"
            or budget != 0
            or terminal_retrace(source) is source
        ):
            raise PlainEDAError(
                "INVALID_NATIVE_CURVE_CARRIER",
                "A legacy line carrier requires a certified zero-error retrace.",
            )
        expected = lower(
            Entity(EntityId(identity), Kind.LINE, "DRAWING FORMAT/TITLE", source), units, budget
        )
        if not equal(geometry_data(expected.geometry), row.require("proxy")):
            raise PlainEDAError(
                "INVALID_NATIVE_CURVE_CARRIER", "Curve proxy does not match its certified source."
            )
    return data


def restore(identity: str, actual: Geometry, data: Table | None) -> Geometry:
    """Read old carrier geometry only when its identified live proxy is unchanged."""
    if data is not None:
        for raw in sequence(data.require("records")):
            row = table(raw)
            if row.require("id") == identity and equal(
                geometry_witness_data(actual),
                geometry_witness_data(geometry_from_data(table(row.require("proxy")))),
            ):
                return geometry_from_data(table(row.require("source")))
    return actual
