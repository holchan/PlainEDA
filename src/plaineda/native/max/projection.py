"""Shared-model Max projections and independent source-to-viewport witnesses."""

import math
from dataclasses import replace
from decimal import Decimal, localcontext

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import (
    Arc,
    Circle,
    Cubic,
    Entity,
    Geometry,
    Line,
    Path,
    Point,
    Segment,
)


def _arc(curve: Arc, units: Units) -> tuple[Cubic, ...]:
    """Cubic Hermite interpolation: vector error <= sqrt(2)*r*angle^4/384."""
    cx, cy = float(curve.center.x), float(curve.center.y)
    sx, sy = float(curve.start.x), float(curve.start.y)
    ex, ey = float(curve.end.x), float(curve.end.y)
    radius = math.hypot(sx - cx, sy - cy)
    if not math.isfinite(radius) or radius <= 0:
        raise PlainEDAError(
            "MAX_PROJECTION_PRECISION",
            "The arc cannot be represented at the available viewport precision.",
        )
    budget = float(units.quantum) / 4
    if abs(math.hypot(ex - cx, ey - cy) - radius) > budget:
        raise PlainEDAError(
            "INVALID_ARC_RADIUS", "Arc endpoints do not share a radius at the selected accuracy."
        )
    start, end = math.atan2(sy - cy, sx - cx), math.atan2(ey - cy, ex - cx)
    sweep = (end - start) % (2 * math.pi)
    if curve.clockwise:
        sweep -= 2 * math.pi
    step = min(math.pi / 2, (192 * budget / (math.sqrt(2) * radius)) ** 0.25)
    count = max(1, math.ceil(abs(sweep) / step))
    if count > 100_000:
        raise PlainEDAError(
            "MAX_PROJECTION_LIMIT", "The arc exceeds the viewport projection budget."
        )

    def point(x: float, y: float) -> Point:
        return Point(Decimal(str(x)), Decimal(str(y)))

    result: list[Cubic] = []
    first = curve.start
    for index in range(count):
        a, b = start + sweep * index / count, start + sweep * (index + 1) / count
        delta = b - a
        last = (
            curve.end
            if index == count - 1
            else point(cx + radius * math.cos(b), cy + radius * math.sin(b))
        )
        control1 = point(
            cx + radius * math.cos(a) - radius * delta * math.sin(a) / 3,
            cy + radius * math.sin(a) + radius * delta * math.cos(a) / 3,
        )
        control2 = point(
            cx + radius * math.cos(b) + radius * delta * math.sin(b) / 3,
            cy + radius * math.sin(b) - radius * delta * math.cos(b) / 3,
        )
        result.append(Cubic(first, control1, control2, last))
        first = last
    return tuple(result)


def project(geometry: Geometry, units: Units) -> Geometry:
    if isinstance(geometry, Circle) or (
        len(geometry.segments) == 1 and isinstance(geometry.segments[0], Arc)
    ):
        return geometry
    segments: list[Segment] = []
    for segment in geometry.segments:
        segments.extend(_arc(segment, units) if isinstance(segment, Arc) else (segment,))
    return Path(tuple(segments), geometry.closed)


def project_entity(entity: Entity, units: Units) -> Entity:
    """Project geometry and repeat each authored stroke over its proxy members."""
    if not entity.segment_widths or not isinstance(entity.geometry, Path):
        return replace(entity, geometry=project(entity.geometry, units))
    geometry = entity.geometry
    segments: list[Segment] = []
    widths: list[Decimal] = []
    for segment, width in zip(geometry.segments, entity.segment_widths, strict=True):
        members = _arc(segment, units) if isinstance(segment, Arc) else (segment,)
        segments.extend(members)
        widths.extend(width for _ in members)
    return replace(
        entity,
        geometry=Path(tuple(segments), geometry.closed),
        segment_widths=tuple(widths),
    )


def verify(source: Geometry, baseline: Geometry, units: Units, location: str = "") -> None:
    """A no-op cannot preserve source whose visible projection was already wrong."""
    expected = project(source, units)
    tolerance = units.quantum * 2

    def near(a: Point, b: Point) -> bool:
        with localcontext() as context:
            context.prec = 1024
            return (a.x - b.x) ** 2 + (a.y - b.y) ** 2 <= tolerance**2

    def segment(a: Segment, b: Segment) -> bool:
        if not near(a.start, b.start) or not near(a.end, b.end):
            return False
        if isinstance(a, Line) and isinstance(b, Cubic):
            with localcontext() as context:
                context.prec = 1024
                for control, weight in ((b.control1, 2), (b.control2, 1)):
                    x = (weight * a.start.x + (3 - weight) * a.end.x) / 3
                    y = (weight * a.start.y + (3 - weight) * a.end.y) / 3
                    if (control.x - x) ** 2 + (control.y - y) ** 2 > tolerance**2:
                        return False
            return True
        if type(a) is not type(b):
            return False
        if isinstance(a, Arc) and isinstance(b, Arc):
            return a.clockwise == b.clockwise and near(a.center, b.center)
        if isinstance(a, Cubic) and isinstance(b, Cubic):
            return near(a.control1, b.control1) and near(a.control2, b.control2)
        return True

    valid = False
    if isinstance(expected, Circle) and isinstance(baseline, Circle):
        valid = (
            near(expected.center, baseline.center)
            and abs(expected.radius - baseline.radius) <= tolerance
        )
    elif (
        isinstance(expected, Path)
        and isinstance(baseline, Path)
        and expected.closed == baseline.closed
        and len(expected.segments) == len(baseline.segments)
    ):
        variants = [baseline.segments]
        if expected.closed:
            variants.append(
                tuple(
                    Arc(s.end, s.start, s.center, not s.clockwise)
                    if isinstance(s, Arc)
                    else Cubic(s.end, s.control2, s.control1, s.start)
                    if isinstance(s, Cubic)
                    else Line(s.end, s.start)
                    for s in reversed(baseline.segments)
                )
            )
        attempts = 0
        for candidate in variants:
            for index in range(len(candidate) if expected.closed else 1):
                if not near(expected.segments[0].start, candidate[index].start):
                    continue
                attempts += len(candidate)
                if attempts > 1_000_000:
                    raise PlainEDAError(
                        "MAX_PROJECTION_LIMIT",
                        "The ring exceeds the witness comparison budget.",
                    )
                shifted = candidate[index:] + candidate[:index]
                if all(segment(a, b) for a, b in zip(expected.segments, shifted, strict=True)):
                    valid = True
                    break
            if valid:
                break
    if not valid:
        raise PlainEDAError(
            "MAX_PROJECTION_MISMATCH",
            "The visible Max projection differs from its source beyond the selected accuracy.",
            location,
        )
