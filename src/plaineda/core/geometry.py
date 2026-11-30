"""Exact shared 2D geometry, deterministic encoding, and bounded curve compilation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table, text
from plaineda.core.values import number


@dataclass(frozen=True)
class Point:
    x: Decimal
    y: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", number(self.x))
        object.__setattr__(self, "y", number(self.y))

    def midpoint(self, other: Point) -> Point:
        with localcontext() as context:
            context.prec = max(context.prec, 200)
            return Point((self.x + other.x) / 2, (self.y + other.y) / 2)


@dataclass(frozen=True)
class Line:
    start: Point
    end: Point

    def __post_init__(self) -> None:
        if self.start == self.end:
            raise PlainEDAError("ZERO_LENGTH_LINE", "A line must have distinct endpoints.")


@dataclass(frozen=True)
class Arc:
    start: Point
    end: Point
    center: Point
    clockwise: bool = False

    def __post_init__(self) -> None:
        if self.start == self.end or self.start == self.center or self.end == self.center:
            raise PlainEDAError("INVALID_ARC", "Use a circle for a full revolution.")

    def exact_radius_squared(self) -> Fraction | None:
        """Return the common exact squared radius, or None for unequal radii.

        Convert coordinates before subtraction so caller Decimal settings and
        flags cannot affect the authored geometry or be changed by this query.
        """
        cx, cy = Fraction(self.center.x), Fraction(self.center.y)
        sx, sy = Fraction(self.start.x) - cx, Fraction(self.start.y) - cy
        ex, ey = Fraction(self.end.x) - cx, Fraction(self.end.y) - cy
        radius_squared = sx * sx + sy * sy
        return radius_squared if radius_squared == ex * ex + ey * ey else None


@dataclass(frozen=True)
class Cubic:
    start: Point
    control1: Point
    control2: Point
    end: Point


Segment = Line | Arc | Cubic


@dataclass(frozen=True)
class Path:
    segments: tuple[Segment, ...]
    closed: bool = False

    def __post_init__(self) -> None:
        if not self.segments:
            raise PlainEDAError("EMPTY_PATH", "A path requires geometry.")
        if len(self.segments) > 100_000:
            raise PlainEDAError("GEOMETRY_LIMIT", "A path exceeds the segment limit.")
        for previous, current in zip(self.segments, self.segments[1:], strict=False):
            if previous.end != current.start:
                raise PlainEDAError(
                    "DISCONTINUOUS_PATH", "Adjacent path segments must share an endpoint."
                )
        if self.closed and self.segments[-1].end != self.segments[0].start:
            raise PlainEDAError("OPEN_RING", "A closed path must end at its first point.")


@dataclass(frozen=True)
class Circle:
    center: Point
    radius: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(self, "radius", number(self.radius))
        if self.radius <= 0:
            raise PlainEDAError("INVALID_RADIUS", "A circle radius must be positive.")


Geometry = Path | Circle


@dataclass(frozen=True)
class Ellipse:
    center: Point
    radius_x: Decimal
    radius_y: Decimal
    rotation: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        for field in ("radius_x", "radius_y", "rotation"):
            object.__setattr__(self, field, number(getattr(self, field)))
        if self.radius_x < 0 or self.radius_y < 0:
            raise PlainEDAError("INVALID_RADIUS", "Drawing ellipse radii must be nonnegative.")


@dataclass(frozen=True)
class DrawingLine:
    """An independent drawing stroke, including a native point-sized line."""

    start: Point
    end: Point


@dataclass(frozen=True)
class DrawingArc:
    """An ellipse arc with an oriented frame and explicit radial direction points.

    Direction points need not lie on the ellipse. Coincident directions retain
    a full revolution; a degenerate frame remains an independent drawing object.
    """

    start: Point
    end: Point
    frame: tuple[Point, Point]
    clockwise: bool = False

    def __post_init__(self) -> None:
        if len(self.frame) != 2 or type(self.clockwise) is not bool:
            raise PlainEDAError(
                "INVALID_DRAWING_ARC", "An arc requires two frame corners and direction."
            )


@dataclass(frozen=True)
class DrawingPolyline:
    """An ordered drawing vertex collection, including empty and repeated vertices."""

    points: tuple[Point, ...]
    closed: bool = False

    def __post_init__(self) -> None:
        if len(self.points) > 100_001:
            raise PlainEDAError("GEOMETRY_LIMIT", "A drawing exceeds the vertex limit.")
        if type(self.closed) is not bool:
            raise PlainEDAError("INVALID_GEOMETRY", "Drawing closure must be boolean.")


@dataclass(frozen=True)
class Rectangle:
    minimum: Point
    maximum: Point

    def __post_init__(self) -> None:
        if self.minimum.x > self.maximum.x or self.minimum.y > self.maximum.y:
            raise PlainEDAError("INVALID_RECTANGLE", "Rectangle bounds must be ordered.")


DrawingGeometry = Geometry | DrawingLine | DrawingArc | DrawingPolyline | Ellipse | Rectangle
CubicBezier = Cubic
type _Pair = tuple[Decimal, Decimal]
type _Hull = tuple[_Pair, _Pair, _Pair, _Pair]


def minimum_rotation_index(keys: Sequence[str]) -> int:
    """Return the first index of the lexicographically least cyclic sequence."""
    count = len(keys)
    if not count:
        raise ValueError("A cyclic sequence requires at least one key.")
    left, right, offset = 0, 1, 0
    while left < count and right < count and offset < count:
        a, b = keys[(left + offset) % count], keys[(right + offset) % count]
        if a == b:
            offset += 1
            continue
        if a > b:
            left += offset + 1
            if left <= right:
                left = right + 1
        else:
            right += offset + 1
            if right <= left:
                right = left + 1
        offset = 0
    return min(left, right)


def _point(value: Value) -> Point:
    values = sequence(value)
    if len(values) != 2:
        raise PlainEDAError("INVALID_POINT", "A point requires two exact numbers.")
    x, y = values
    if (
        isinstance(x, bool)
        or not isinstance(x, int | Decimal)
        or isinstance(y, bool)
        or not isinstance(y, int | Decimal)
    ):
        raise PlainEDAError("INVALID_POINT", "A point requires two exact numbers.")
    return Point(number(x), number(y))


def geometry_data(geometry: Geometry) -> Table:
    def point(p: Point) -> tuple[Value, ...]:
        return p.x, p.y

    if isinstance(geometry, Circle):
        return table(
            freeze(
                {
                    "type": "circle",
                    "center": list(point(geometry.center)),
                    "radius": geometry.radius,
                }
            )
        )
    rows: list[Value] = []
    for segment in geometry.segments:
        fields: dict[str, object] = {
            "type": "line",
            "start": list(point(segment.start)),
            "end": list(point(segment.end)),
        }
        if isinstance(segment, Arc):
            fields.update(
                type="arc", center=list(point(segment.center)), clockwise=segment.clockwise
            )
        elif isinstance(segment, Cubic):
            fields.update(
                type="cubic",
                control1=list(point(segment.control1)),
                control2=list(point(segment.control2)),
            )
        rows.append(freeze(fields))
    return Table((("closed", geometry.closed), ("segments", tuple(rows)), ("type", "path")))


def area_geometry_data(geometry: Geometry) -> Table:
    """Normalize ring start and winding in linear time, including cubic boundaries."""
    if isinstance(geometry, Circle) or not geometry.closed:
        return geometry_data(geometry)

    def minimum_rotation(segments: tuple[Segment, ...]) -> Path:
        keys = tuple(
            canonical_json(value)
            for value in sequence(geometry_data(Path(segments, True)).require("segments"))
        )
        first = minimum_rotation_index(keys)
        return Path(segments[first:] + segments[:first], True)

    backward = tuple(
        Arc(s.end, s.start, s.center, not s.clockwise)
        if isinstance(s, Arc)
        else Cubic(s.end, s.control2, s.control1, s.start)
        if isinstance(s, Cubic)
        else Line(s.end, s.start)
        for s in reversed(geometry.segments)
    )
    return min(
        (
            geometry_data(minimum_rotation(geometry.segments)),
            geometry_data(minimum_rotation(backward)),
        ),
        key=canonical_json,
    )


def stroke_path(path: Path, widths: tuple[Decimal, ...]) -> tuple[Path, tuple[Decimal, ...]]:
    """Normalize a path with its effective edge widths, preserving every transition."""
    if len(widths) != len(path.segments):
        raise PlainEDAError("INVALID_SEGMENT_WIDTHS", "A stroke requires one width per segment.")

    def joins(a: Segment, b: Segment) -> bool:
        if not isinstance(a, Line) or not isinstance(b, Line):
            return False
        # Fraction arithmetic also preserves the caller's Decimal flags and traps.
        ax, ay = Fraction(a.end.x) - Fraction(a.start.x), Fraction(a.end.y) - Fraction(a.start.y)
        bx, by = Fraction(b.end.x) - Fraction(b.start.x), Fraction(b.end.y) - Fraction(b.start.y)
        return ax * by == ay * bx and ax * bx + ay * by > 0

    edges: list[tuple[Segment, Decimal]] = []
    for segment, width in zip(path.segments, widths, strict=True):
        if edges and edges[-1][1] == width and joins(edges[-1][0], segment):
            edges[-1] = Line(edges[-1][0].start, segment.end), width
        else:
            edges.append((segment, width))
    if (
        path.closed
        and len(edges) > 1
        and edges[-1][1] == edges[0][1]
        and joins(edges[-1][0], edges[0][0])
    ):
        edges = [(Line(edges[-1][0].start, edges[0][0].end), edges[0][1]), *edges[1:-1]]

    def result(items: tuple[tuple[Segment, Decimal], ...]) -> tuple[Path, tuple[Decimal, ...]]:
        return Path(tuple(s for s, _ in items), path.closed), tuple(w for _, w in items)

    if not path.closed:
        return result(tuple(edges))

    def rotation(
        items: tuple[tuple[Segment, Decimal], ...],
    ) -> tuple[tuple[Segment, Decimal], ...]:
        rows = sequence(geometry_data(Path(tuple(s for s, _ in items), True)).require("segments"))
        keys = tuple(canonical_json((row, w)) for row, (_, w) in zip(rows, items, strict=True))
        first = minimum_rotation_index(keys)
        return items[first:] + items[:first]

    backward = tuple(
        (
            Arc(s.end, s.start, s.center, not s.clockwise)
            if isinstance(s, Arc)
            else Cubic(s.end, s.control2, s.control1, s.start)
            if isinstance(s, Cubic)
            else Line(s.end, s.start),
            w,
        )
        for s, w in reversed(edges)
    )
    candidates = (result(rotation(tuple(edges))), result(rotation(backward)))
    return min(candidates, key=lambda item: canonical_json((geometry_data(item[0]), item[1])))


def geometry_witness_data(geometry: Geometry) -> Table:
    """Compare live geometry independently of exactly redundant straight vertices."""
    if isinstance(geometry, Circle):
        return geometry_data(geometry)

    def joins(a: Segment, b: Segment) -> bool:
        if not isinstance(a, Line) or not isinstance(b, Line):
            return False
        with localcontext() as context:
            context.prec = 1024
            ax, ay = a.end.x - a.start.x, a.end.y - a.start.y
            bx, by = b.end.x - b.start.x, b.end.y - b.start.y
            return ax * by == ay * bx and ax * bx + ay * by > 0

    segments: list[Segment] = []
    for segment in geometry.segments:
        if segments and joins(segments[-1], segment):
            segments[-1] = Line(segments[-1].start, segment.end)
        else:
            segments.append(segment)
    if geometry.closed and len(segments) > 1 and joins(segments[-1], segments[0]):
        segments = [Line(segments[-1].start, segments[0].end), *segments[1:-1]]
    return area_geometry_data(Path(tuple(segments), geometry.closed))


def geometry_source_data(geometry: Geometry) -> Table:
    """Encode a path as one start followed by explicitly named edges to each vertex."""
    document = geometry_data(geometry)
    if isinstance(geometry, Circle):
        return document
    rows = tuple(
        table(row)
        .without("type", "start", "end")
        .with_field("kind", table(row).require("type"))
        .with_field("to", table(row).require("end"))
        for row in sequence(document.require("segments"))
    )
    return document.with_field(
        "start", (geometry.segments[0].start.x, geometry.segments[0].start.y)
    ).with_field("segments", rows)


def geometry_from_data(data: Table) -> Geometry:
    kind = text(data.get("type"))
    if kind == "path" and data.get("start") is not None:
        if {key for key, _ in data.entries} - {"closed"} != {"type", "start", "segments"}:
            raise PlainEDAError("INVALID_GEOMETRY", "Unexpected path source fields.")
        current = data.require("start")
        rows: list[Table] = []
        for raw in sequence(data.require("segments")):
            row = table(raw)
            edge = text(row.require("kind"))
            extras: dict[str, set[str]] = {
                "line": set(),
                "arc": {"center", "clockwise"},
                "cubic": {"control1", "control2"},
            }
            if (
                edge not in extras
                or {key for key, _ in row.entries} != {"kind", "to"} | extras[edge]
            ):
                raise PlainEDAError("INVALID_GEOMETRY", "Unexpected path edge fields.")
            rows.append(
                row.without("kind", "to")
                .with_field("type", edge)
                .with_field("start", current)
                .with_field("end", row.require("to"))
            )
            current = row.require("to")
        return geometry_from_data(data.without("start").with_field("segments", tuple(rows)))
    allowed = {"type", "center", "radius"} if kind == "circle" else {"type", "segments", "closed"}
    supplied = {key for key, _ in data.entries}
    required = allowed if kind == "circle" else allowed - {"closed"}
    if not required <= supplied or not supplied <= allowed:
        raise PlainEDAError("INVALID_GEOMETRY", "Unexpected or missing geometry fields.")
    if kind == "circle":
        radius = data.require("radius")
        if isinstance(radius, bool) or not isinstance(radius, int | Decimal):
            raise PlainEDAError("INVALID_RADIUS", "Radius requires an exact number.")
        return Circle(_point(data.require("center")), number(radius))
    if kind != "path" or not isinstance(data.get("closed", False), bool):
        raise PlainEDAError("INVALID_GEOMETRY", "Unknown geometry or invalid closure flag.")
    segments: list[Segment] = []
    for item in sequence(data.require("segments")):
        row = table(item)
        segment_type = text(row.get("type"))
        start, end = _point(row.require("start")), _point(row.require("end"))
        fields = {"type", "start", "end"}
        if segment_type == "line":
            segment: Segment = Line(start, end)
        elif segment_type == "arc":
            fields |= {"center", "clockwise"}
            clockwise = row.get("clockwise")
            if not isinstance(clockwise, bool):
                raise PlainEDAError("INVALID_ARC", "Arc direction must be boolean.")
            segment = Arc(start, end, _point(row.require("center")), clockwise)
        elif segment_type == "cubic":
            fields |= {"control1", "control2"}
            segment = Cubic(
                start, _point(row.require("control1")), _point(row.require("control2")), end
            )
        else:
            raise PlainEDAError("INVALID_GEOMETRY", f"Unsupported segment {segment_type!r}.")
        if {key for key, _ in row.entries} != fields:
            raise PlainEDAError("INVALID_GEOMETRY", "Unexpected segment fields.")
        segments.append(segment)
    return Path(tuple(segments), data.get("closed") is True)


def drawing_data(geometry: DrawingGeometry) -> Table:
    """Extended drawing primitives; domains select applicable native capabilities."""
    if isinstance(geometry, DrawingPolyline):
        return table(
            freeze(
                {
                    "type": "polyline",
                    "points": [[p.x, p.y] for p in geometry.points],
                    "closed": geometry.closed,
                }
            )
        )
    if isinstance(geometry, DrawingArc):
        return table(
            freeze(
                {
                    "type": "drawing-arc",
                    "start": [geometry.start.x, geometry.start.y],
                    "end": [geometry.end.x, geometry.end.y],
                    "frame": [[p.x, p.y] for p in geometry.frame],
                    "clockwise": geometry.clockwise,
                }
            )
        )
    if isinstance(geometry, DrawingLine):
        return table(
            freeze(
                {
                    "type": "line",
                    "start": [geometry.start.x, geometry.start.y],
                    "end": [geometry.end.x, geometry.end.y],
                }
            )
        )
    if isinstance(geometry, Rectangle):
        return table(
            freeze(
                {
                    "type": "rectangle",
                    "minimum": [geometry.minimum.x, geometry.minimum.y],
                    "maximum": [geometry.maximum.x, geometry.maximum.y],
                }
            )
        )
    if isinstance(geometry, Ellipse):
        return table(
            freeze(
                {
                    "type": "ellipse",
                    "center": [geometry.center.x, geometry.center.y],
                    "radius_x": geometry.radius_x,
                    "radius_y": geometry.radius_y,
                    "rotation": geometry.rotation,
                }
            )
        )
    return geometry_data(geometry)


def drawing_from_data(data: Table) -> DrawingGeometry:
    kind = data.get("type")
    if kind == "polyline":
        if {key for key, _ in data.entries} - {"closed"} != {"type", "points"}:
            raise PlainEDAError("INVALID_GEOMETRY", "Unexpected drawing polyline fields.")
        closed = data.get("closed", False)
        if not isinstance(closed, bool):
            raise PlainEDAError("INVALID_GEOMETRY", "Drawing closure must be boolean.")
        return DrawingPolyline(
            tuple(_point(item) for item in sequence(data.require("points"))), closed
        )
    if kind == "drawing-arc":
        if {key for key, _ in data.entries} - {"clockwise"} != {"type", "start", "end", "frame"}:
            raise PlainEDAError("INVALID_GEOMETRY", "Unexpected drawing arc fields.")
        frame, clockwise = sequence(data.require("frame")), data.get("clockwise", False)
        if len(frame) != 2 or not isinstance(clockwise, bool):
            raise PlainEDAError(
                "INVALID_DRAWING_ARC", "An arc requires two frame corners and direction."
            )
        return DrawingArc(
            _point(data.require("start")),
            _point(data.require("end")),
            (_point(frame[0]), _point(frame[1])),
            clockwise,
        )
    if kind == "line":
        if {key for key, _ in data.entries} != {"type", "start", "end"}:
            raise PlainEDAError("INVALID_GEOMETRY", "Unexpected drawing line fields.")
        return DrawingLine(_point(data.require("start")), _point(data.require("end")))
    if kind == "rectangle":
        if {key for key, _ in data.entries} != {"type", "minimum", "maximum"}:
            raise PlainEDAError("INVALID_GEOMETRY", "Unexpected rectangle fields.")
        return Rectangle(_point(data.require("minimum")), _point(data.require("maximum")))
    if kind == "ellipse":
        if {key for key, _ in data.entries} != {
            "type",
            "center",
            "radius_x",
            "radius_y",
            "rotation",
        }:
            raise PlainEDAError("INVALID_GEOMETRY", "Unexpected ellipse fields.")
        return Ellipse(
            _point(data.require("center")),
            number(data.require("radius_x")),
            number(data.require("radius_y")),
            number(data.require("rotation")),
        )
    return geometry_from_data(data)


def compile_curve(
    curve: Cubic, tolerance: Decimal, quantum: Decimal, *, max_segments: int = 100_000
) -> tuple[Line, ...]:
    """Bound parameter-matched distance using the Bezier convex hull plus grid error."""
    with localcontext() as context:
        # Bounded author input can span 328 decimal places. Subdivision adds
        # at most 32; squared differences remain exact at this precision.
        context.prec = 1024
        # The tolerance proof below reserves half-grid endpoint error. Do not
        # inherit a caller's Decimal context: ROUND_UP can move each endpoint
        # by a full grid step and invalidate that bound.
        context.rounding = ROUND_HALF_EVEN
        context.traps[Inexact] = False
        context.traps[Rounded] = False
        tolerance, quantum = number(tolerance), number(quantum)
        if type(max_segments) is not int or not 1 <= max_segments <= 100_000:
            raise PlainEDAError("CURVE_SEGMENT_LIMIT", "Select a segment budget from 1 to 100000.")
        if quantum <= 0 or quantum.normalize().as_tuple().digits != (1,):
            raise PlainEDAError("INVALID_NATIVE_GRID", "The native grid must be a power of ten.")
        rounding = (quantum * Decimal(2).sqrt().next_plus() / 2).next_plus()
        if tolerance <= rounding or quantum <= 0:
            raise PlainEDAError(
                "CURVE_TOLERANCE_BELOW_GRID", "Tolerance must exceed grid rounding error."
            )

        def midpoint(a: _Pair, b: _Pair) -> _Pair:
            return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2

        def departure(control: _Pair, start: _Pair, end: _Pair, weight: int) -> Decimal:
            dx = 3 * control[0] - weight * start[0] - (3 - weight) * end[0]
            dy = 3 * control[1] - weight * start[1] - (3 - weight) * end[1]
            return (((dx * dx + dy * dy).sqrt().next_plus()) / 3).next_plus()

        initial: _Hull = (
            (curve.start.x, curve.start.y),
            (curve.control1.x, curve.control1.y),
            (curve.control2.x, curve.control2.y),
            (curve.end.x, curve.end.y),
        )
        pending: list[tuple[_Hull, int]] = [(initial, 0)]
        result: list[Line] = []
        while pending:
            segment, depth = pending.pop()
            first, control1, control2, last = segment
            bound = max(departure(control1, first, last, 2), departure(control2, first, last, 1))
            if bound + rounding <= tolerance:
                start = Point(first[0].quantize(quantum), first[1].quantize(quantum))
                end = Point(last[0].quantize(quantum), last[1].quantize(quantum))
                if start == end:
                    raise PlainEDAError(
                        "CURVE_COLLAPSES_ON_GRID", "A curve segment collapses on the native grid."
                    )
                result.append(Line(start, end))
                if len(result) + len(pending) > max_segments:
                    raise PlainEDAError(
                        "CURVE_SEGMENT_LIMIT", "Curve compilation exceeds its segment budget."
                    )
                continue
            if depth >= 32:
                raise PlainEDAError(
                    "CURVE_BOUND_UNPROVEN", "Could not certify the curve within resource limits."
                )
            a = midpoint(first, control1)
            b = midpoint(control1, control2)
            c = midpoint(control2, last)
            d, e = midpoint(a, b), midpoint(b, c)
            middle = midpoint(d, e)
            pending.extend(
                [
                    ((middle, e, c, last), depth + 1),
                    ((first, a, d, middle), depth + 1),
                ]
            )
        return tuple(result)
