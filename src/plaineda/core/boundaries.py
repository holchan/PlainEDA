"""Exact predicates for supported closed line and circular-arc boundaries."""

from __future__ import annotations

from fractions import Fraction

from plaineda.core.geometry import Arc, Circle, Line, Path, Point

_Rational = Fraction
_Radical = tuple[_Rational, _Rational, _Rational]
_Vector = tuple[_Radical, _Radical]


def _radical(a: Fraction | int, b: Fraction | int, radicand: Fraction | int) -> _Radical:
    return Fraction(a), Fraction(b), Fraction(radicand)


def _fraction(value: object) -> Fraction:
    return Fraction(value)  # type: ignore[arg-type]


def _radical_sign(value: _Radical) -> int:
    """Return the exact sign of ``a + b*sqrt(radicand)``."""
    a, b, radicand = value
    if b == 0 or radicand == 0:
        return (a > 0) - (a < 0)
    if a == 0:
        return (b > 0) - (b < 0)
    if (a > 0) == (b > 0):
        return 1 if a > 0 else -1
    comparison = a * a - b * b * radicand
    if comparison == 0:
        return 0
    if a > 0:
        return 1 if comparison > 0 else -1
    return -1 if comparison > 0 else 1


def _radical_add(first: _Radical, second: _Radical) -> _Radical:
    if first[1] and second[1] and first[2] != second[2]:
        raise AssertionError("incompatible quadratic radicals")
    radicand = first[2] if first[1] else second[2]
    return first[0] + second[0], first[1] + second[1], radicand


def _radical_mul(first: _Radical, second: _Radical) -> _Radical:
    if first[1] == 0:
        return first[0] * second[0], first[0] * second[1], second[2]
    if second[1] == 0:
        return first[0] * second[0], second[0] * first[1], first[2]
    if first[2] != second[2]:
        raise AssertionError("incompatible quadratic radicals")
    return (
        first[0] * second[0] + first[1] * second[1] * first[2],
        first[0] * second[1] + second[0] * first[1],
        first[2],
    )


def _radical_scale(value: _Radical, scalar: Fraction) -> _Radical:
    return value[0] * scalar, value[1] * scalar, value[2]


def _radical_sub(first: _Radical, second: _Radical) -> _Radical:
    return _radical_add(first, _radical_scale(second, Fraction(-1)))


def _radical_equal(value: _Radical, rational: Fraction) -> bool:
    return _radical_sign((value[0] - rational, value[1], value[2])) == 0


def _cross_sign(first: _Vector, second: _Vector) -> int:
    return _radical_sign(
        _radical_sub(_radical_mul(first[0], second[1]), _radical_mul(second[0], first[1]))
    )


def _angle_half(vector: _Vector) -> int:
    x, y = vector
    return 0 if _radical_sign(y) > 0 or (_radical_sign(y) == 0 and _radical_sign(x) >= 0) else 1


def _angle_less(first: _Vector, second: _Vector) -> bool:
    first_half, second_half = _angle_half(first), _angle_half(second)
    return first_half < second_half or (
        first_half == second_half and _cross_sign(first, second) > 0
    )


def _angle_contains(start: _Vector, end: _Vector, candidate: _Vector) -> bool:
    if _angle_less(start, end):
        return not _angle_less(candidate, start) and not _angle_less(end, candidate)
    return not _angle_less(candidate, start) or not _angle_less(end, candidate)


def _vector(point: Point, center: Point) -> _Vector:
    return (
        (_fraction(point.x) - _fraction(center.x), Fraction(0), Fraction(0)),
        (_fraction(point.y) - _fraction(center.y), Fraction(0), Fraction(0)),
    )


def _arc_radius_squared(arc: Arc) -> Fraction | None:
    start_x, start_y = _fraction(arc.start.x - arc.center.x), _fraction(arc.start.y - arc.center.y)
    end_x, end_y = _fraction(arc.end.x - arc.center.x), _fraction(arc.end.y - arc.center.y)
    start_radius = start_x * start_x + start_y * start_y
    end_radius = end_x * end_x + end_y * end_y
    if start_radius != end_radius:
        return None
    return start_radius


def _arc_vectors(arc: Arc) -> tuple[_Vector, _Vector]:
    start, end = _vector(arc.start, arc.center), _vector(arc.end, arc.center)
    return (end, start) if arc.clockwise else (start, end)


def _arc_contains_vector(arc: Arc, candidate: _Vector) -> bool:
    start, end = _arc_vectors(arc)
    return _angle_contains(start, end, candidate)


def supported(boundary: object) -> bool:
    """Return whether a boundary has exact circle/line/arc semantics."""
    return isinstance(boundary, Circle) or (
        isinstance(boundary, Path)
        and boundary.closed
        and all(
            isinstance(segment, Line)
            or isinstance(segment, Arc)
            and _arc_radius_squared(segment) is not None
            for segment in boundary.segments
        )
    )


def _point_on_line(point: Point, line: Line) -> bool:
    ax, ay = _fraction(line.start.x), _fraction(line.start.y)
    bx, by = _fraction(line.end.x), _fraction(line.end.y)
    px, py = _fraction(point.x), _fraction(point.y)
    cross = (bx - ax) * (py - ay) - (px - ax) * (by - ay)
    return cross == 0 and min(ax, bx) <= px <= max(ax, bx) and min(ay, by) <= py <= max(ay, by)


def _point_on_arc(point: Point, arc: Arc) -> bool:
    radius_squared = _arc_radius_squared(arc)
    vector = _vector(point, arc.center)
    return (
        radius_squared is not None
        and _radical_sign(
            _radical_sub(
                _radical_add(
                    _radical_mul(vector[0], vector[0]), _radical_mul(vector[1], vector[1])
                ),
                _radical(radius_squared, 0, 0),
            )
        )
        == 0
        and _arc_contains_vector(arc, vector)
    )


def point_in_arc_sector(point: Point, arc: Arc) -> bool:
    """Return whether a point lies within an arc's directed angular sector."""
    vector = _vector(point, arc.center)
    if _radical_sign(vector[0]) == 0 and _radical_sign(vector[1]) == 0:
        return True
    return _arc_contains_vector(arc, vector)


def contains(point: Point, boundary: Circle | Path) -> bool:
    """Return exact inclusive point membership; boundary points are included."""
    if isinstance(boundary, Circle):
        vector = _vector(point, boundary.center)
        radius = _fraction(boundary.radius)
        return (
            _radical_sign(
                _radical_sub(
                    _radical_add(
                        _radical_mul(vector[0], vector[0]), _radical_mul(vector[1], vector[1])
                    ),
                    _radical(radius * radius, 0, 0),
                )
            )
            <= 0
        )
    if not supported(boundary):
        return False

    for segment in boundary.segments:
        if isinstance(segment, Line) and _point_on_line(point, segment):
            return True
        if isinstance(segment, Arc) and _point_on_arc(point, segment):
            return True

    winding = 0
    px, py = _fraction(point.x), _fraction(point.y)
    for segment in boundary.segments:
        if isinstance(segment, Line):
            ax, ay = _fraction(segment.start.x), _fraction(segment.start.y)
            bx, by = _fraction(segment.end.x), _fraction(segment.end.y)
            if min(ay, by) < py < max(ay, by):
                cross = (bx - ax) * (py - ay) - (px - ax) * (by - ay)
                if by > ay and cross > 0:
                    winding += 1
                elif by < ay and cross < 0:
                    winding -= 1
            continue
        if not isinstance(segment, Arc):
            return False
        radius_squared = _arc_radius_squared(segment)
        if radius_squared is None:
            return False
        dy = py - _fraction(segment.center.y)
        discriminant = radius_squared - dy * dy
        if discriminant <= 0:
            continue
        for root_sign in (-1, 1):
            radial_x: _Radical = (
                _fraction(segment.center.x),
                Fraction(root_sign),
                discriminant,
            )
            candidate: _Vector = (
                _radical_sub(radial_x, _radical(_fraction(segment.center.x), 0, 0)),
                _radical(dy, 0, 0),
            )
            if (
                _radical_sign(_radical_sub(radial_x, _radical(px, 0, 0))) <= 0
                or not _arc_contains_vector(segment, candidate)
                or _same_arc_point(segment, radial_x, dy, segment.start)
                or _same_arc_point(segment, radial_x, dy, segment.end)
            ):
                continue
            horizontal_direction = root_sign
            if segment.clockwise:
                horizontal_direction = -horizontal_direction
            winding += horizontal_direction

    segments = boundary.segments
    for index, outgoing in enumerate(segments):
        vertex = outgoing.start
        if _fraction(vertex.y) != py or _fraction(vertex.x) <= px:
            continue
        incoming = segments[index - 1]
        if isinstance(incoming, Line):
            incoming_y = _fraction(incoming.start.y) - py
            before = (incoming_y > 0) - (incoming_y < 0)
        elif isinstance(incoming, Arc):
            before = _arc_side_at_endpoint(incoming, at_start=False)
        else:
            return False
        if isinstance(outgoing, Line):
            outgoing_y = _fraction(outgoing.end.y) - py
            after = (outgoing_y > 0) - (outgoing_y < 0)
        elif isinstance(outgoing, Arc):
            after = _arc_side_at_endpoint(outgoing, at_start=True)
        else:
            return False
        if before <= 0 < after:
            winding += 1
        elif after <= 0 < before:
            winding -= 1
    return winding != 0


def _same_arc_point(arc: Arc, x: _Radical, y: Fraction, endpoint: Point) -> bool:
    return y == _fraction(endpoint.y) - _fraction(arc.center.y) and _radical_equal(
        x, _fraction(endpoint.x)
    )


def _arc_side_at_endpoint(arc: Arc, *, at_start: bool) -> int:
    endpoint = arc.start if at_start else arc.end
    dx = _fraction(endpoint.x) - _fraction(arc.center.x)
    dy = _fraction(endpoint.y) - _fraction(arc.center.y)
    direction = -1 if arc.clockwise else 1
    tangent = direction * dx
    if tangent == 0:
        return (-dy > 0) - (-dy < 0)
    if not at_start:
        tangent = -tangent
    return (tangent > 0) - (tangent < 0)


def _point_on_line_vector(point: _Vector, line: Line) -> bool:
    dx = _fraction(line.end.x) - _fraction(line.start.x)
    dy = _fraction(line.end.y) - _fraction(line.start.y)
    px = _radical_sub(point[0], _radical(_fraction(line.start.x), 0, 0))
    py = _radical_sub(point[1], _radical(_fraction(line.start.y), 0, 0))
    if dx:
        parameter = _radical_scale(px, Fraction(1, 1) / dx)
        return (
            _radical_sign(parameter) >= 0
            and _radical_sign(_radical_sub(parameter, _radical(1, 0, 0))) <= 0
            and _radical_sign(
                _radical_sub(
                    _radical_mul(_radical(dy, 0, 0), px), _radical_mul(_radical(dx, 0, 0), py)
                )
            )
            == 0
        )
    parameter = _radical_scale(py, Fraction(1, 1) / dy)
    return (
        _radical_sign(parameter) >= 0
        and _radical_sign(_radical_sub(parameter, _radical(1, 0, 0))) <= 0
        and _radical_sign(
            _radical_sub(_radical_mul(_radical(dx, 0, 0), py), _radical_mul(_radical(dy, 0, 0), px))
        )
        == 0
    )


def _rational_vector(point: Point) -> _Vector:
    return (
        (_fraction(point.x), Fraction(0), Fraction(0)),
        (_fraction(point.y), Fraction(0), Fraction(0)),
    )


def _relative(point: _Vector, center: Point) -> _Vector:
    return (
        _radical_sub(point[0], _radical(_fraction(center.x), 0, 0)),
        _radical_sub(point[1], _radical(_fraction(center.y), 0, 0)),
    )


def _line_line_intersects(first: Line, second: Line) -> bool:
    a, b = _rational_vector(first.start), _rational_vector(first.end)
    c, d = _rational_vector(second.start), _rational_vector(second.end)

    def orientation(p: _Vector, q: _Vector, r: _Vector) -> int:
        return _cross_sign(
            (_radical_sub(q[0], p[0]), _radical_sub(q[1], p[1])),
            (_radical_sub(r[0], p[0]), _radical_sub(r[1], p[1])),
        )

    ab_c, ab_d = orientation(a, b, c), orientation(a, b, d)
    cd_a, cd_b = orientation(c, d, a), orientation(c, d, b)
    if ab_c == 0 and ab_d == 0 and cd_a == 0 and cd_b == 0:
        return max(min(first.start.x, first.end.x), min(second.start.x, second.end.x)) <= min(
            max(first.start.x, first.end.x), max(second.start.x, second.end.x)
        ) and max(min(first.start.y, first.end.y), min(second.start.y, second.end.y)) <= min(
            max(first.start.y, first.end.y), max(second.start.y, second.end.y)
        )
    return ab_c * ab_d <= 0 and cd_a * cd_b <= 0


def _line_circle_intersections(
    line: Line, center: Point, radius_squared: Fraction
) -> tuple[_Vector, ...]:
    sx, sy = _fraction(line.start.x), _fraction(line.start.y)
    dx, dy = _fraction(line.end.x) - sx, _fraction(line.end.y) - sy
    fx, fy = sx - _fraction(center.x), sy - _fraction(center.y)
    a = dx * dx + dy * dy
    b = 2 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - radius_squared
    discriminant = b * b - 4 * a * c
    if discriminant < 0:
        return ()
    result: list[_Vector] = []
    for sign in (-1, 1):
        t: _Radical = (-b / (2 * a), Fraction(sign, 2 * a), discriminant)
        result.append(
            (
                _radical_add(_radical(sx, 0, 0), _radical_mul(_radical(dx, 0, 0), t)),
                _radical_add(_radical(sy, 0, 0), _radical_mul(_radical(dy, 0, 0), t)),
            )
        )
    return tuple(result[:1] if discriminant == 0 else result)


def _circle_circle_intersections(
    first_center: Point,
    first_radius_squared: Fraction,
    second_center: Point,
    second_radius_squared: Fraction,
) -> tuple[_Vector, ...] | None:
    x1, y1 = _fraction(first_center.x), _fraction(first_center.y)
    x2, y2 = _fraction(second_center.x), _fraction(second_center.y)
    dx, dy = x2 - x1, y2 - y1
    distance_squared = dx * dx + dy * dy
    if distance_squared == 0:
        return None if first_radius_squared == second_radius_squared else ()
    # (r1 +/- r2)^2 = r1^2 + r2^2 +/- 2*r1*r2. Avoid square roots by
    # comparing the squared distance after isolating the nonnegative product.
    product = first_radius_squared * second_radius_squared
    if (
        _radical_sign(
            _radical(distance_squared - first_radius_squared - second_radius_squared, -2, product)
        )
        > 0
    ):
        return ()
    if (
        _radical_sign(
            _radical(distance_squared - first_radius_squared - second_radius_squared, 2, product)
        )
        < 0
    ):
        return ()
    a_num = first_radius_squared - second_radius_squared + distance_squared
    base_x = x1 + dx * a_num / (2 * distance_squared)
    base_y = y1 + dy * a_num / (2 * distance_squared)
    h_squared = first_radius_squared - a_num * a_num / (4 * distance_squared)
    if h_squared < 0:
        return ()
    radicand = h_squared / distance_squared
    candidates: tuple[_Vector, _Vector] = (
        (
            _radical(base_x, -dy, radicand),
            _radical(base_y, dx, radicand),
        ),
        (
            _radical(base_x, dy, radicand),
            _radical(base_y, -dx, radicand),
        ),
    )
    return candidates[:1] if h_squared == 0 else candidates


def _intersects(first: Line | Arc | Circle, second: Line | Arc | Circle) -> bool:
    if isinstance(first, Line) and isinstance(second, Line):
        return _line_line_intersects(first, second)
    if isinstance(first, Circle) and isinstance(second, Circle):
        candidates = _circle_circle_intersections(
            first.center,
            _fraction(first.radius) ** 2,
            second.center,
            _fraction(second.radius) ** 2,
        )
        return candidates is None or bool(candidates)
    if isinstance(first, Circle) and not isinstance(second, Circle):
        return _intersects(second, first)
    if isinstance(first, Line) and isinstance(second, Circle):
        return any(
            _point_on_line_vector(candidate, first)
            for candidate in _line_circle_intersections(
                first, second.center, _fraction(second.radius) ** 2
            )
        )
    if isinstance(first, Line) and isinstance(second, Arc):
        radius_squared = _arc_radius_squared(second)
        if radius_squared is None:
            return False
        return any(
            _point_on_line_vector(candidate, first)
            and _arc_contains_vector(second, _relative(candidate, second.center))
            for candidate in _line_circle_intersections(first, second.center, radius_squared)
        )
    if isinstance(first, Arc) and isinstance(second, Line):
        return _intersects(second, first)
    if isinstance(first, Arc) and isinstance(second, Circle):
        radius_squared = _arc_radius_squared(first)
        if radius_squared is None:
            return False
        candidates = _circle_circle_intersections(
            first.center, radius_squared, second.center, _fraction(second.radius) ** 2
        )
        if candidates is None:
            return True
        return any(
            _arc_contains_vector(first, _relative(candidate, first.center))
            for candidate in candidates
        )
    if isinstance(first, Arc) and isinstance(second, Arc):
        radius_first = _arc_radius_squared(first)
        radius_second = _arc_radius_squared(second)
        if radius_first is None or radius_second is None:
            return False
        candidates = _circle_circle_intersections(
            first.center, radius_first, second.center, radius_second
        )
        if candidates is None:
            return (
                _point_on_arc(first.start, second)
                or _point_on_arc(first.end, second)
                or _point_on_arc(second.start, first)
                or _point_on_arc(second.end, first)
            )
        return any(
            _arc_contains_vector(first, _relative(candidate, first.center))
            and _arc_contains_vector(second, _relative(candidate, second.center))
            for candidate in candidates
        )
    return False


def _on_boundary(point: Point, boundary: Circle | Path) -> bool:
    if isinstance(boundary, Circle):
        vector = _vector(point, boundary.center)
        radius = _fraction(boundary.radius)
        return (
            _radical_sign(
                _radical_sub(
                    _radical_add(
                        _radical_mul(vector[0], vector[0]), _radical_mul(vector[1], vector[1])
                    ),
                    _radical(radius * radius, 0, 0),
                )
            )
            == 0
        )
    return any(
        isinstance(segment, Line)
        and _point_on_line(point, segment)
        or isinstance(segment, Arc)
        and _point_on_arc(point, segment)
        for segment in boundary.segments
    )


def _strictly_inside(point: Point, boundary: Circle | Path) -> bool:
    return contains(point, boundary) and not _on_boundary(point, boundary)


def strictly_contains(parent: Circle | Path, hole: Circle | Path) -> bool:
    """Return whether a complete closed hole is strictly inside its parent.

    The decision is made from the finite line and circular-arc curves. Touching,
    crossing, and coincident spans are rejected; no sampled points are used.
    """
    if not supported(parent) or not supported(hole):
        return False
    if isinstance(parent, Circle) and isinstance(hole, Circle):
        dx = _fraction(hole.center.x) - _fraction(parent.center.x)
        dy = _fraction(hole.center.y) - _fraction(parent.center.y)
        clearance = _fraction(parent.radius) - _fraction(hole.radius)
        return clearance > 0 and dx * dx + dy * dy < clearance * clearance
    if isinstance(hole, Circle):
        if not _strictly_inside(hole.center, parent):
            return False
        if not isinstance(parent, Path):
            return False
        segments = tuple(segment for segment in parent.segments if isinstance(segment, (Line, Arc)))
        # Disjoint boundaries can also mean the circle surrounds the parent.
        return (
            len(segments) == len(parent.segments)
            and not contains(parent.segments[0].start, hole)
            and not any(_intersects(segment, hole) for segment in segments)
        )
    if isinstance(parent, Circle):
        if not _strictly_inside(hole.segments[0].start, parent):
            return False
        radius_squared = _fraction(parent.radius) ** 2
        return not any(
            _intersects(segment, parent)
            for segment in hole.segments
            if isinstance(segment, (Line, Arc))
        ) and all(
            _radical_sign(
                _radical_sub(
                    _radical_add(
                        _radical_mul(
                            _vector(segment.start, parent.center)[0],
                            _vector(segment.start, parent.center)[0],
                        ),
                        _radical_mul(
                            _vector(segment.start, parent.center)[1],
                            _vector(segment.start, parent.center)[1],
                        ),
                    ),
                    _radical(radius_squared, 0, 0),
                )
            )
            < 0
            for segment in hole.segments
        )
    if not _strictly_inside(hole.segments[0].start, parent):
        return False
    return not any(
        _intersects(first, second)
        for first in parent.segments
        for second in hole.segments
        if isinstance(first, (Line, Arc)) and isinstance(second, (Line, Arc))
    )


boundary_strictly_contains = strictly_contains
void_contained = strictly_contains
