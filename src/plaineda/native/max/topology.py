"""Conservative topology guards for edited closed linear artwork."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal, localcontext
from fractions import Fraction

from plaineda.core.boundaries import strictly_contains
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, number
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Cubic,
    Entity,
    Geometry,
    Kind,
    Line,
    Point,
    Segment,
)
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.native.max.projection import project, project_entity

MAX_CERTIFIED_RING_SEGMENTS = 512
_OWNER_KINDS = {Kind.SHAPE, Kind.RECTANGLE, Kind.CIRCLE}
_AREA_KINDS = _OWNER_KINDS | {Kind.VOID}


def _unproven(message: str, location: str = "") -> PlainEDAError:
    return PlainEDAError("MAX_TOPOLOGY_UNPROVEN", message, location)


def _changed(message: str, location: str = "") -> PlainEDAError:
    return PlainEDAError("MAX_TOPOLOGY_CHANGED", message, location)


def _key(entity: Entity | None) -> str | None:
    return entity.id.value if entity is not None and entity.id is not None else None


def _semantic_key(entity: Entity) -> tuple[object, ...]:
    """Facts available in source without inventing per-occurrence identity."""
    return (
        entity.kind,
        entity.layer,
        entity.width,
        entity.filled,
        entity.net,
        entity.properties,
        entity.segment_widths,
    )


def _coarse_key(entity: Entity) -> tuple[Kind, str]:
    return entity.kind, entity.layer


def _match_baseline(baseline: Artwork, candidate: Artwork) -> tuple[dict[int, int], set[int]]:
    """Match only by declared IDs, unique semantic facts, or exact projection."""
    matches: dict[int, int] = {}
    ambiguous: set[int] = set()
    used: set[int] = set()
    base_ids: dict[str, list[int]] = {}
    candidate_ids: dict[str, list[int]] = {}
    for index, entity in enumerate(baseline.entities):
        if _key(entity) is not None:
            base_ids.setdefault(_key(entity) or "", []).append(index)
    for index, entity in enumerate(candidate.entities):
        if _key(entity) is not None:
            candidate_ids.setdefault(_key(entity) or "", []).append(index)
    for key, candidate_indices in candidate_ids.items():
        source_indices = base_ids.get(key, [])
        if len(candidate_indices) == 1 and len(source_indices) == 1:
            matches[candidate_indices[0]] = source_indices[0]
            used.add(source_indices[0])
        elif source_indices:
            ambiguous.update(candidate_indices)

    base_signatures: dict[tuple[object, ...], list[int]] = {}
    candidate_signatures: dict[tuple[object, ...], list[int]] = {}
    for index, entity in enumerate(baseline.entities):
        if index not in used:
            base_signatures.setdefault(_semantic_key(entity), []).append(index)
    for index, entity in enumerate(candidate.entities):
        if index not in matches:
            candidate_signatures.setdefault(_semantic_key(entity), []).append(index)
    for signature, candidate_indices in candidate_signatures.items():
        source_indices = base_signatures.get(signature, [])
        if len(candidate_indices) == 1 and len(source_indices) == 1:
            matches[candidate_indices[0]] = source_indices[0]
            used.add(source_indices[0])

    # An attribute-only edit may change the semantic key while retaining the
    # complete projected geometry. Use this only when the geometric match is unique.
    projected: dict[tuple[Kind, str, Geometry], list[int]] = {}
    candidate_projected: dict[tuple[Kind, str, Geometry], list[int]] = {}
    for index, entity in enumerate(baseline.entities):
        if index in used:
            continue
        key = _coarse_key(entity)
        geometry = _quantized_geometry(project(entity.geometry, baseline.units), baseline.units)
        projected.setdefault((key[0], key[1], geometry), []).append(index)
    for index, entity in enumerate(candidate.entities):
        if index in matches or index in ambiguous:
            continue
        proj_key = (
            entity.kind,
            entity.layer,
            _quantized_geometry(entity.geometry, baseline.units),
        )
        candidate_projected.setdefault(proj_key, []).append(index)
    for proj_key, candidate_indices in candidate_projected.items():
        source_indices = projected.get(proj_key, [])
        if len(candidate_indices) == 1 and len(source_indices) == 1:
            matches[candidate_indices[0]] = source_indices[0]
            used.add(source_indices[0])
        elif source_indices:
            ambiguous.update(candidate_indices)

    remaining_candidates: dict[tuple[Kind, str], list[int]] = {}
    remaining_sources: dict[tuple[Kind, str], list[int]] = {}
    for index, entity in enumerate(candidate.entities):
        if index in matches or index in ambiguous:
            continue
        remaining_candidates.setdefault(_coarse_key(entity), []).append(index)
    for source_index, entity in enumerate(baseline.entities):
        if source_index not in used:
            remaining_sources.setdefault(_coarse_key(entity), []).append(source_index)
    for coarse, candidate_indices in remaining_candidates.items():
        source_indices = remaining_sources.get(coarse, [])
        if len(candidate_indices) == len(source_indices) == 1:
            matches[candidate_indices[0]] = source_indices[0]
            used.add(source_indices[0])
        elif source_indices:
            ambiguous.update(candidate_indices)
    return matches, ambiguous


def _quantize(value: Decimal, units: Units) -> Decimal:
    with localcontext() as context:
        from decimal import Inexact, Rounded

        context.prec = 1024
        context.traps[Inexact] = False
        context.traps[Rounded] = False
        return number(value).quantize(units.quantum)


def _quantized_point(point: Point, units: Units) -> Point:
    return Point(_quantize(point.x, units), _quantize(point.y, units))


def _quantized_geometry(geometry: Geometry, units: Units) -> Geometry:
    if isinstance(geometry, Circle):
        return Circle(_quantized_point(geometry.center, units), _quantize(geometry.radius, units))
    segments: list[Segment] = []
    for segment in geometry.segments:
        fields = {
            "start": _quantized_point(segment.start, units),
            "end": _quantized_point(segment.end, units),
        }
        if isinstance(segment, Arc):
            fields["center"] = _quantized_point(segment.center, units)
        elif isinstance(segment, Cubic):
            fields["control1"] = _quantized_point(segment.control1, units)
            fields["control2"] = _quantized_point(segment.control2, units)
        segments.append(replace(segment, **fields))
    return GeometryPath(tuple(segments), geometry.closed)


def _same_projected_entity(source: Entity, candidate: Entity, units: Units) -> bool:
    """Recognize an unedited, grid-quantized Max projection without reversing loops."""
    projected = project_entity(source, units)
    expected = _quantized_geometry(projected.geometry, units)
    actual = _quantized_geometry(candidate.geometry, units)
    widths = projected.segment_widths
    actual_widths = candidate.segment_widths
    if expected == actual and widths == actual_widths:
        return True
    if (
        not isinstance(expected, GeometryPath)
        or not isinstance(actual, GeometryPath)
        or not expected.closed
        or not actual.closed
        or len(expected.segments) != len(actual.segments)
    ):
        return False
    count = len(expected.segments)
    return any(
        expected.segments == actual.segments[offset:] + actual.segments[:offset]
        and widths == actual_widths[offset:] + actual_widths[:offset]
        for offset in range(count)
    )


def _restore_unedited_projections(baseline: Artwork, candidate: Artwork) -> Artwork:
    """Keep authored geometry exact when Max returns an unedited projection."""
    matches, _ = _match_baseline(baseline, candidate)
    normalized: list[Entity] = []
    for index, entity in enumerate(candidate.entities):
        source_index = matches.get(index)
        if source_index is not None:
            original = baseline.entities[source_index]
            if not isinstance(original.geometry, Circle) and _same_projected_entity(
                original, entity, baseline.units
            ):
                entity = replace(
                    entity,
                    geometry=original.geometry,
                    width=original.segment_widths[0] if original.segment_widths else entity.width,
                    segment_widths=original.segment_widths,
                )
        normalized.append(entity)
    return candidate.with_entities(tuple(normalized))


def _cross(a: Point, b: Point, c: Point) -> Decimal:
    with localcontext() as context:
        context.prec = 1024
        return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)


def _on_segment(a: Point, b: Point, point: Point) -> bool:
    return min(a.x, b.x) <= point.x <= max(a.x, b.x) and min(a.y, b.y) <= point.y <= max(a.y, b.y)


def _intersects(a: Line, b: Line) -> bool:
    first, second = _cross(a.start, a.end, b.start), _cross(a.start, a.end, b.end)
    third, fourth = _cross(b.start, b.end, a.start), _cross(b.start, b.end, a.end)
    return (
        ((first > 0 > second) or (second > 0 > first))
        and ((third > 0 > fourth) or (fourth > 0 > third))
        or (first == 0 and _on_segment(a.start, a.end, b.start))
        or (second == 0 and _on_segment(a.start, a.end, b.end))
        or (third == 0 and _on_segment(b.start, b.end, a.start))
        or (fourth == 0 and _on_segment(b.start, b.end, a.end))
    )


def _point_segment_within(point: Point, segment: Line, clearance: Decimal) -> bool:
    with localcontext() as context:
        context.prec = 1024
        dx, dy = segment.end.x - segment.start.x, segment.end.y - segment.start.y
        px, py = point.x - segment.start.x, point.y - segment.start.y
        length_squared = dx * dx + dy * dy
        projection = px * dx + py * dy
        clearance_squared = clearance * clearance
        if projection <= 0:
            return px * px + py * py <= clearance_squared
        if projection >= length_squared:
            qx, qy = point.x - segment.end.x, point.y - segment.end.y
            return qx * qx + qy * qy <= clearance_squared
        cross = dx * py - dy * px
        return cross * cross <= clearance_squared * length_squared


def _too_close(first: Line, second: Line, clearance: Decimal) -> bool:
    return any(
        (
            _point_segment_within(first.start, second, clearance),
            _point_segment_within(first.end, second, clearance),
            _point_segment_within(second.start, first, clearance),
            _point_segment_within(second.end, first, clearance),
        )
    )


def _line_ring(entity: Entity) -> tuple[Line, ...]:
    geometry = entity.geometry
    if (
        not isinstance(geometry, GeometryPath)
        or not geometry.closed
        or len(geometry.segments) < 3
        or len(geometry.segments) > MAX_CERTIFIED_RING_SEGMENTS
        or any(not isinstance(segment, Line) for segment in geometry.segments)
    ):
        raise _unproven(
            "Only closed linear rings up to 512 segments have an offline topology oracle.",
            _key(entity) or entity.layer,
        )
    return geometry.segments  # type: ignore[return-value]


def _trivial_circle_addition(
    baseline: Artwork, candidate: Artwork, entity: Entity, original: Entity | None
) -> bool:
    """Allow a lone new Circle when there is no existing area topology to affect.

    A single Circle has one simple closed boundary by construction. Once another owner
    or void participates, the interaction is no longer covered by this trivial oracle.
    """
    if (
        original is not None
        or entity.kind is not Kind.CIRCLE
        or not isinstance(entity.geometry, Circle)
    ):
        return False
    if any(item.kind in _AREA_KINDS for item in baseline.entities):
        return False
    area_items = [item for item in candidate.entities if item.kind in _AREA_KINDS]
    return len(area_items) == 1 and area_items[0] is entity


def _ring_failure(entity: Entity, message: str, *, baseline: bool) -> PlainEDAError:
    error = _unproven if baseline else _changed
    return error(message, _key(entity) or entity.layer)


def _validate_ring(
    entity: Entity, units: Units, *, baseline: bool = False
) -> tuple[tuple[Line, ...], int]:
    segments = _line_ring(entity)
    vertices = tuple(segment.start for segment in segments)
    if len(set(vertices)) != len(vertices):
        raise _ring_failure(entity, "A ring repeats a vertex.", baseline=baseline)
    with localcontext() as context:
        context.prec = 1024
        area_twice = sum(
            segment.start.x * segment.end.y - segment.end.x * segment.start.y
            for segment in segments
        )
    if area_twice == 0:
        raise _ring_failure(entity, "A closed ring has zero area.", baseline=baseline)
    for index, vertex in enumerate(vertices):
        previous, following = vertices[index - 1], vertices[(index + 1) % len(vertices)]
        incoming = (vertex.x - previous.x, vertex.y - previous.y)
        outgoing = (following.x - vertex.x, following.y - vertex.y)
        with localcontext() as context:
            context.prec = 1024
            reverses = (
                incoming[0] * outgoing[1] == incoming[1] * outgoing[0]
                and incoming[0] * outgoing[0] + incoming[1] * outgoing[1] < 0
            )
        if reverses:
            raise _ring_failure(
                entity, "Adjacent ring edges overlap by reversing direction.", baseline=baseline
            )
    clearance = units.quantum * 2
    count = len(segments)
    for first in range(count):
        for second in range(first + 1, count):
            if second == first + 1 or (first == 0 and second == count - 1):
                continue
            a, b = segments[first], segments[second]
            if _intersects(a, b):
                raise _ring_failure(entity, "A closed ring self-intersects.", baseline=baseline)
            if _too_close(a, b, clearance):
                raise _unproven(
                    "Nonadjacent ring edges are within two design-grid quanta.",
                    _key(entity) or entity.layer,
                )
    return segments, 1 if area_twice > 0 else -1


def _inside(point: Point, ring: tuple[Line, ...]) -> bool:
    winding = 0
    for edge in ring:
        if edge.start.y <= point.y:
            if edge.end.y > point.y and _cross(edge.start, edge.end, point) > 0:
                winding += 1
        elif edge.end.y <= point.y and _cross(edge.start, edge.end, point) < 0:
            winding -= 1
    return winding != 0


def _require_contained_void(entity: Entity, owner: Entity, units: Units) -> None:
    if isinstance(entity.geometry, Circle) and isinstance(owner.geometry, Circle):
        if not strictly_contains(owner.geometry, entity.geometry):
            raise _changed(
                "A circular void touches or crosses its explicit owner.",
                f"{_key(owner) or owner.layer} / {_key(entity) or entity.layer}",
            )
        return
    void_segments, _ = _validate_ring(entity, units)
    owner_segments, _ = _validate_ring(owner, units)
    for void_edge in void_segments:
        for owner_edge in owner_segments:
            if _intersects(void_edge, owner_edge):
                raise _changed("A void boundary touches or crosses its explicit owner.")
            if _too_close(void_edge, owner_edge, units.quantum * 2):
                raise _unproven("A void boundary is within two design-grid quanta of its owner.")
    if not _inside(void_segments[0].start, owner_segments):
        raise _changed("A void is not strictly contained in its explicit owner.")


def validate_edit(baseline: Artwork, candidate: Artwork) -> Artwork:
    """Normalize no-op projections and guard closed linear owner/void rings."""
    if candidate is baseline:
        return candidate
    candidate = _restore_unedited_projections(baseline, candidate)
    matches, ambiguous = _match_baseline(baseline, candidate)
    candidate_indices = {id(entity): index for index, entity in enumerate(candidate.entities)}
    changed_owners: set[int] = set()
    changed_voids: set[int] = set()

    for index, entity in enumerate(candidate.entities):
        source_index = matches.get(index)
        original = baseline.entities[source_index] if source_index is not None else None
        if index in ambiguous and entity.kind in _AREA_KINDS:
            raise _unproven(
                "The edited owner cannot be matched to its source occurrence "
                "without private identity.",
                entity.layer,
            )
        if entity.kind in _AREA_KINDS and original is not None and original.kind is not entity.kind:
            raise _changed(
                "An edited area owner cannot change its semantic kind.",
                _key(entity) or entity.layer,
            )
        if (
            original is not None
            and original.kind in _AREA_KINDS
            and entity.kind is not original.kind
        ):
            raise _changed(
                "An edited area owner cannot change its semantic kind.",
                _key(entity) or entity.layer,
            )
        if entity.kind not in _OWNER_KINDS | {Kind.VOID}:
            continue
        geometry_changed = original is None or original.geometry != entity.geometry
        if not geometry_changed:
            continue
        if (
            original is not None
            and isinstance(original.geometry, Circle)
            and isinstance(entity.geometry, Circle)
            and entity.kind in {Kind.CIRCLE, Kind.SHAPE, Kind.VOID}
        ):
            (changed_voids if entity.kind is Kind.VOID else changed_owners).add(id(entity))
            continue
        if entity.kind in _OWNER_KINDS:
            if _trivial_circle_addition(baseline, candidate, entity, original):
                continue
            before_orientation = 0
            if original is not None:
                _, before_orientation = _validate_ring(original, baseline.units, baseline=True)
            _, after_orientation = _validate_ring(entity, candidate.units)
            if before_orientation and before_orientation != after_orientation:
                raise _changed(
                    "A closed ring edit reverses its authored orientation.",
                    _key(entity) or entity.layer,
                )
            changed_owners.add(id(entity))
        elif entity.kind is Kind.VOID:
            before_orientation = 0
            if original is not None:
                _, before_orientation = _validate_ring(original, baseline.units, baseline=True)
            _, after_orientation = _validate_ring(entity, candidate.units)
            if before_orientation and before_orientation != after_orientation:
                raise _changed(
                    "A void edit reverses its authored orientation.", _key(entity) or entity.layer
                )
            changed_voids.add(id(entity))

    for index, entity in enumerate(candidate.entities):
        if entity.kind is not Kind.VOID:
            continue
        source_index = matches.get(index)
        original = baseline.entities[source_index] if source_index is not None else None
        owner = entity.owner
        if original is not None and original.kind is Kind.VOID:
            owner_index = candidate_indices.get(id(owner)) if owner is not None else None
            source_owner_index = matches.get(owner_index) if owner_index is not None else None
            if owner_index in ambiguous:
                raise _unproven(
                    "The void owner cannot be matched to its source occurrence.", entity.layer
                )
            if source_owner_index is None and original.owner is not None:
                raise _unproven(
                    "The void owner cannot be matched without private identity.", entity.layer
                )
            if (
                original.owner is not None
                and source_owner_index is not None
                and baseline.entities[source_owner_index] is not original.owner
            ):
                raise _changed(
                    "An existing void cannot be reassigned to another owner.",
                    _key(entity) or entity.layer,
                )
        if (
            id(entity) in changed_voids
            or original is None
            or (owner is not None and id(owner) in changed_owners)
        ):
            if owner is None:
                raise _unproven(
                    "A changed void has no explicit owner.", _key(entity) or entity.layer
                )
            _require_contained_void(entity, owner, candidate.units)

        if id(entity) in changed_voids and isinstance(entity.geometry, Circle):
            first = entity.geometry
            for sibling in candidate.entities:
                if sibling is entity or sibling.kind is not Kind.VOID or sibling.owner is not owner:
                    continue
                second = sibling.geometry
                if not isinstance(second, Circle):
                    raise _unproven("Circular void edit requires circular siblings.", entity.layer)
                dx = Fraction(first.center.x) - Fraction(second.center.x)
                dy = Fraction(first.center.y) - Fraction(second.center.y)
                radii = Fraction(first.radius) + Fraction(second.radius)
                if dx * dx + dy * dy <= radii * radii:
                    raise _changed(
                        "Circular sibling voids touch or overlap.",
                        f"{_key(owner) or entity.layer} / "
                        f"{_key(entity) or entity.layer} / {_key(sibling) or sibling.layer}",
                    )

    return candidate
