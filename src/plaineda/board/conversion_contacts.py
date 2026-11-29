"""Contact geometry used to check a change of Board grid."""

from __future__ import annotations

import decimal
from decimal import Decimal, localcontext
from fractions import Fraction
from math import isqrt

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Path, Point
from plaineda.core.values import decimal_from_fraction
from plaineda.native.allegro.board import copper as allegro_copper


def _dist_point_to_segment_sq(p: Point, a: Point, b: Point) -> Decimal:
    dx = b.x - a.x
    dy = b.y - a.y
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return (p.x - a.x) * (p.x - a.x) + (p.y - a.y) * (p.y - a.y)
    t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / length_sq
    t = max(Decimal(0), min(Decimal(1), t))
    proj_x = a.x + t * dx
    proj_y = a.y + t * dy
    return (p.x - proj_x) * (p.x - proj_x) + (p.y - proj_y) * (p.y - proj_y)


def _segments_intersect(p1: Point, p2: Point, q1: Point, q2: Point) -> bool:
    def ccw(a: Point, b: Point, c: Point) -> Decimal:
        return (c.y - a.y) * (b.x - a.x) - (b.y - a.y) * (c.x - a.x)

    d1 = ccw(p1, p2, q1)
    d2 = ccw(p1, p2, q2)
    d3 = ccw(q1, q2, p1)
    d4 = ccw(q1, q2, p2)
    return bool(
        ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0))
        and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0))
    )


def _segment_distance_sq(p1: Point, p2: Point, q1: Point, q2: Point) -> Decimal:
    if _segments_intersect(p1, p2, q1, q2):
        return Decimal(0)
    return min(
        _dist_point_to_segment_sq(p1, q1, q2),
        _dist_point_to_segment_sq(p2, q1, q2),
        _dist_point_to_segment_sq(q1, p1, p2),
        _dist_point_to_segment_sq(q2, p1, p2),
    )


def _safe_sqrt(d: Decimal) -> Decimal:
    if d <= 0:
        return Decimal(0)
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, 60)
        ctx.traps[decimal.Inexact] = False
        ctx.traps[decimal.Rounded] = False
        return d.sqrt()


def _dist_sq(p1: Point, p2: Point) -> Decimal:
    dx = p1.x - p2.x
    dy = p1.y - p2.y
    return dx * dx + dy * dy


def _arc_radius(arc: Arc) -> Decimal:
    dx = arc.start.x - arc.center.x
    dy = arc.start.y - arc.center.y
    return _safe_sqrt(dx * dx + dy * dy)


def _point_touches_arc(p: Point, r: Decimal, arc: Arc, arc_w: Decimal) -> bool:
    threshold = r + arc_w / Decimal(2)
    r_arc = _arc_radius(arc)
    d_c_sq = _dist_sq(p, arc.center)
    if allegro_copper.point_in_arc_sector(p, arc):
        d_c = _safe_sqrt(d_c_sq)
        if abs(d_c - r_arc) <= threshold:
            return True
    if _dist_sq(p, arc.start) <= threshold * threshold:
        return True
    return _dist_sq(p, arc.end) <= threshold * threshold


def _line_touches_line(l1: Line, w1: Decimal, l2: Line, w2: Decimal) -> bool:
    threshold = (w1 + w2) / Decimal(2)
    min_x1 = min(l1.start.x, l1.end.x) - threshold
    max_x1 = max(l1.start.x, l1.end.x) + threshold
    min_y1 = min(l1.start.y, l1.end.y) - threshold
    max_y1 = max(l1.start.y, l1.end.y) + threshold
    min_x2 = min(l2.start.x, l2.end.x)
    max_x2 = max(l2.start.x, l2.end.x)
    min_y2 = min(l2.start.y, l2.end.y)
    max_y2 = max(l2.start.y, l2.end.y)
    if max_x2 < min_x1 or min_x2 > max_x1 or max_y2 < min_y1 or min_y2 > max_y1:
        return False
    return _segment_distance_sq(l1.start, l1.end, l2.start, l2.end) <= threshold * threshold


def _line_touches_arc(line: Line, line_w: Decimal, arc: Arc, arc_w: Decimal) -> bool:
    threshold = (line_w + arc_w) / Decimal(2)
    r_arc = _arc_radius(arc)
    # 1. Line endpoints to arc
    for p in (line.start, line.end):
        d = _safe_sqrt(_dist_sq(p, arc.center))
        if abs(d - r_arc) <= threshold and allegro_copper.point_in_arc_sector(p, arc):
            return True
        if (
            _dist_sq(p, arc.start) <= threshold * threshold
            or _dist_sq(p, arc.end) <= threshold * threshold
        ):
            return True
    # 2. Arc endpoints to line segment
    dx = line.end.x - line.start.x
    dy = line.end.y - line.start.y
    l_sq = dx * dx + dy * dy
    for ep in (arc.start, arc.end):
        if l_sq > 0:
            t = ((ep.x - line.start.x) * dx + (ep.y - line.start.y) * dy) / l_sq
            t_clamped = max(Decimal(0), min(Decimal(1), t))
            proj = Point(line.start.x + t_clamped * dx, line.start.y + t_clamped * dy)
            if _dist_sq(ep, proj) <= threshold * threshold:
                return True
    # 3. Projection of arc center to line segment
    if l_sq > 0:
        t = ((arc.center.x - line.start.x) * dx + (arc.center.y - line.start.y) * dy) / l_sq
        t_clamped = max(Decimal(0), min(Decimal(1), t))
        proj = Point(line.start.x + t_clamped * dx, line.start.y + t_clamped * dy)
        d_proj = _safe_sqrt(_dist_sq(proj, arc.center))
        if abs(d_proj - r_arc) <= threshold and allegro_copper.point_in_arc_sector(proj, arc):
            return True
        # 4. Secant intersections of line with arc circle
        fx = line.start.x - arc.center.x
        fy = line.start.y - arc.center.y
        b_coeff = Decimal(2) * (fx * dx + fy * dy)
        c_coeff = fx * fx + fy * fy - r_arc * r_arc
        disc = b_coeff * b_coeff - Decimal(4) * l_sq * c_coeff
        if disc >= 0:
            sqrt_disc = _safe_sqrt(disc)
            for t_sec in (
                (-b_coeff - sqrt_disc) / (Decimal(2) * l_sq),
                (-b_coeff + sqrt_disc) / (Decimal(2) * l_sq),
            ):
                if Decimal(0) <= t_sec <= Decimal(1):
                    p_sec = Point(line.start.x + t_sec * dx, line.start.y + t_sec * dy)
                    if allegro_copper.point_in_arc_sector(p_sec, arc):
                        return True
    return False


def _arc_touches_arc(a1: Arc, w1: Decimal, a2: Arc, w2: Decimal) -> bool:
    threshold = (w1 + w2) / Decimal(2)
    r1, r2 = _arc_radius(a1), _arc_radius(a2)
    dist_c = _safe_sqrt(_dist_sq(a1.center, a2.center))

    if dist_c <= threshold and abs(r1 - r2) <= threshold:
        if (
            allegro_copper.point_in_arc_sector(a1.start, a2)
            or allegro_copper.point_in_arc_sector(a1.end, a2)
            or allegro_copper.point_in_arc_sector(a2.start, a1)
            or allegro_copper.point_in_arc_sector(a2.end, a1)
        ):
            return True
        m1 = Point(
            a1.center.x + (a1.start.x - a1.center.x + a1.end.x - a1.center.x) / Decimal(2),
            a1.center.y + (a1.start.y - a1.center.y + a1.end.y - a1.center.y) / Decimal(2),
        )
        if allegro_copper.point_in_arc_sector(m1, a2):
            return True
        m2 = Point(
            a2.center.x + (a2.start.x - a2.center.x + a2.end.x - a2.center.x) / Decimal(2),
            a2.center.y + (a2.start.y - a2.center.y + a2.end.y - a2.center.y) / Decimal(2),
        )
        if allegro_copper.point_in_arc_sector(m2, a1):
            return True

    if dist_c > 0:
        ux = (a2.center.x - a1.center.x) / dist_c
        uy = (a2.center.y - a1.center.y) / dist_c
        if abs(dist_c - (r1 + r2)) <= threshold:
            p1 = Point(a1.center.x + r1 * ux, a1.center.y + r1 * uy)
            p2 = Point(a2.center.x - r2 * ux, a2.center.y - r2 * uy)
            if allegro_copper.point_in_arc_sector(p1, a1) and allegro_copper.point_in_arc_sector(
                p2, a2
            ):
                return True
        if abs(r1 - r2 - dist_c) <= threshold:
            p1 = Point(a1.center.x + r1 * ux, a1.center.y + r1 * uy)
            p2 = Point(a2.center.x + r2 * ux, a2.center.y + r2 * uy)
            if allegro_copper.point_in_arc_sector(p1, a1) and allegro_copper.point_in_arc_sector(
                p2, a2
            ):
                return True
        if abs(r2 - r1 - dist_c) <= threshold:
            p1 = Point(a1.center.x - r1 * ux, a1.center.y - r1 * uy)
            p2 = Point(a2.center.x - r2 * ux, a2.center.y - r2 * uy)
            if allegro_copper.point_in_arc_sector(p1, a1) and allegro_copper.point_in_arc_sector(
                p2, a2
            ):
                return True

    if dist_c > 0 and abs(r1 - r2) <= dist_c <= r1 + r2:
        a = (r1 * r1 - r2 * r2 + dist_c * dist_c) / (Decimal(2) * dist_c)
        h_sq = r1 * r1 - a * a
        if h_sq >= 0:
            h = _safe_sqrt(h_sq)
            ux = (a2.center.x - a1.center.x) / dist_c
            uy = (a2.center.y - a1.center.y) / dist_c
            p_mid_x = a1.center.x + a * ux
            p_mid_y = a1.center.y + a * uy
            p_sec1 = Point(p_mid_x - h * uy, p_mid_y + h * ux)
            p_sec2 = Point(p_mid_x + h * uy, p_mid_y - h * ux)
            if allegro_copper.point_in_arc_sector(
                p_sec1, a1
            ) and allegro_copper.point_in_arc_sector(p_sec1, a2):
                return True
            if allegro_copper.point_in_arc_sector(
                p_sec2, a1
            ) and allegro_copper.point_in_arc_sector(p_sec2, a2):
                return True

    return False


def _line_touches_circle(line: Line, line_w: Decimal, circle: Circle) -> bool:
    threshold = circle.radius + line_w / Decimal(2)
    return _dist_point_to_segment_sq(circle.center, line.start, line.end) <= threshold * threshold


def _arc_touches_circle(arc: Arc, arc_w: Decimal, circle: Circle) -> bool:
    return _point_touches_arc(circle.center, circle.radius, arc, arc_w)


def _circle_touches_circle(c1: Circle, c2: Circle) -> bool:
    threshold = c1.radius + c2.radius
    return _dist_sq(c1.center, c2.center) <= threshold * threshold


def _element_touches_path(g: Line | Arc | Circle | Path, w: Decimal, p: Path) -> bool:
    for seg in p.segments:
        if isinstance(seg, (Line, Arc)) and _elements_touch(g, w, seg, Decimal(0)):
            return True
    if isinstance(g, (Line, Arc)):
        if allegro_copper.contains(g.start, p) or allegro_copper.contains(g.end, p):
            return True
    elif isinstance(g, Circle) and allegro_copper.contains(g.center, p):
        return True
    return False


def _elements_touch(
    g1: Line | Arc | Circle | Path,
    w1: Decimal,
    g2: Line | Arc | Circle | Path,
    w2: Decimal,
) -> bool:
    if isinstance(g1, Line) and isinstance(g2, Line):
        return _line_touches_line(g1, w1, g2, w2)
    if isinstance(g1, Line) and isinstance(g2, Arc):
        return _line_touches_arc(g1, w1, g2, w2)
    if isinstance(g1, Arc) and isinstance(g2, Line):
        return _line_touches_arc(g2, w2, g1, w1)
    if isinstance(g1, Arc) and isinstance(g2, Arc):
        return _arc_touches_arc(g1, w1, g2, w2)
    if isinstance(g1, Line) and isinstance(g2, Circle):
        return _line_touches_circle(g1, w1, g2)
    if isinstance(g1, Circle) and isinstance(g2, Line):
        return _line_touches_circle(g2, w2, g1)
    if isinstance(g1, Arc) and isinstance(g2, Circle):
        return _arc_touches_circle(g1, w1, g2)
    if isinstance(g1, Circle) and isinstance(g2, Arc):
        return _arc_touches_circle(g2, w2, g1)
    if isinstance(g1, Circle) and isinstance(g2, Circle):
        return _circle_touches_circle(g1, g2)
    if isinstance(g1, Path) and isinstance(g2, Path):
        for s1 in g1.segments:
            for s2 in g2.segments:
                if (
                    isinstance(s1, (Line, Arc))
                    and isinstance(s2, (Line, Arc))
                    and _elements_touch(s1, Decimal(0), s2, Decimal(0))
                ):
                    return True
        for s1 in g1.segments:
            if allegro_copper.contains(s1.start, g2):
                return True
        return any(allegro_copper.contains(s2.start, g1) for s2 in g2.segments)
    if isinstance(g1, Path):
        return _element_touches_path(g2, w2, g1)
    if isinstance(g2, Path):
        return _element_touches_path(g1, w1, g2)
    return False


def element_bounds(
    g: Line | Arc | Circle | Path, w: Decimal
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    r = w / Decimal(2)
    if isinstance(g, Line):
        return (
            min(g.start.x, g.end.x) - r,
            max(g.start.x, g.end.x) + r,
            min(g.start.y, g.end.y) - r,
            max(g.start.y, g.end.y) + r,
        )
    if isinstance(g, Arc):
        rad = _arc_radius(g)
        pts = [g.start, g.end]
        for cardinal in (
            Point(g.center.x + rad, g.center.y),
            Point(g.center.x - rad, g.center.y),
            Point(g.center.x, g.center.y + rad),
            Point(g.center.x, g.center.y - rad),
        ):
            if allegro_copper.point_in_arc_sector(cardinal, g):
                pts.append(cardinal)
        min_x = min(p.x for p in pts) - r
        max_x = max(p.x for p in pts) + r
        min_y = min(p.y for p in pts) - r
        max_y = max(p.y for p in pts) + r
        return (min_x, max_x, min_y, max_y)
    if isinstance(g, Circle):
        return (
            g.center.x - g.radius,
            g.center.x + g.radius,
            g.center.y - g.radius,
            g.center.y + g.radius,
        )
    pts: list[Point] = []
    for s in g.segments:
        pts.append(s.start)
        pts.append(s.end)
        if isinstance(s, Arc):
            s_rad = _arc_radius(s)
            for cardinal in (
                Point(s.center.x + s_rad, s.center.y),
                Point(s.center.x - s_rad, s.center.y),
                Point(s.center.x, s.center.y + s_rad),
                Point(s.center.x, s.center.y - s_rad),
            ):
                if allegro_copper.point_in_arc_sector(cardinal, s):
                    pts.append(cardinal)
    min_x = min(p.x for p in pts) - r
    max_x = max(p.x for p in pts) + r
    min_y = min(p.y for p in pts) - r
    max_y = max(p.y for p in pts) + r
    return (min_x, max_x, min_y, max_y)


def _element_inside_void(
    g: Line | Arc | Circle | Path,
    w: Decimal,
    void: Circle | Path,
) -> bool:
    r = w / Decimal(2)
    if isinstance(void, Circle):
        if isinstance(g, Line):
            d1 = _safe_sqrt(_dist_sq(g.start, void.center))
            d2 = _safe_sqrt(_dist_sq(g.end, void.center))
            return max(d1, d2) + r < void.radius
        if isinstance(g, Circle):
            return _safe_sqrt(_dist_sq(g.center, void.center)) + g.radius + r < void.radius
        if isinstance(g, Arc):
            d1 = _safe_sqrt(_dist_sq(g.start, void.center))
            d2 = _safe_sqrt(_dist_sq(g.end, void.center))
            d_max = max(d1, d2)
            rad = _arc_radius(g)
            for cardinal in (
                Point(g.center.x + rad, g.center.y),
                Point(g.center.x - rad, g.center.y),
                Point(g.center.x, g.center.y + rad),
                Point(g.center.x, g.center.y - rad),
            ):
                if allegro_copper.point_in_arc_sector(cardinal, g):
                    d_max = max(d_max, _safe_sqrt(_dist_sq(cardinal, void.center)))
            dist_centers = _safe_sqrt(_dist_sq(g.center, void.center))
            if dist_centers > 0:
                ux = (g.center.x - void.center.x) / dist_centers
                uy = (g.center.y - void.center.y) / dist_centers
                p_far = Point(g.center.x + rad * ux, g.center.y + rad * uy)
                if allegro_copper.point_in_arc_sector(p_far, g):
                    d_max = max(d_max, dist_centers + rad)
            return d_max + r < void.radius
        if not all(
            isinstance(seg, (Line, Arc)) and _element_inside_void(seg, w, void)
            for seg in g.segments
        ):
            return False
        void_edge_pt = Point(void.center.x + void.radius, void.center.y)
        return not allegro_copper.contains(void_edge_pt, g)

    if isinstance(g, Line):
        if not (allegro_copper.contains(g.start, void) and allegro_copper.contains(g.end, void)):
            return False
        return not any(
            isinstance(seg, (Line, Arc)) and _elements_touch(g, w, seg, Decimal(0))
            for seg in void.segments
        )
    if isinstance(g, Circle):
        effective_circle = Circle(g.center, g.radius + r) if r > 0 else g
        if not allegro_copper.contains(g.center, void):
            return False
        return not any(
            isinstance(seg, (Line, Arc))
            and _elements_touch(effective_circle, Decimal(0), seg, Decimal(0))
            for seg in void.segments
        )
    if isinstance(g, Arc):
        if not (allegro_copper.contains(g.start, void) and allegro_copper.contains(g.end, void)):
            return False
        rad = _arc_radius(g)
        chord_mid_x = (g.start.x + g.end.x) / Decimal(2) - g.center.x
        chord_mid_y = (g.start.y + g.end.y) / Decimal(2) - g.center.y
        chord_len = _safe_sqrt(chord_mid_x * chord_mid_x + chord_mid_y * chord_mid_y)
        if chord_len > 0:
            arc_mid = Point(
                g.center.x + rad * chord_mid_x / chord_len,
                g.center.y + rad * chord_mid_y / chord_len,
            )
            if not allegro_copper.contains(arc_mid, void):
                return False
        return not any(
            isinstance(seg, (Line, Arc)) and _elements_touch(g, w, seg, Decimal(0))
            for seg in void.segments
        )
    if not all(
        isinstance(seg, (Line, Arc)) and _element_inside_void(seg, w, void) for seg in g.segments
    ):
        return False
    return not bool(void.segments and allegro_copper.contains(void.segments[0].start, g))


def _element_touches_copper_shape(
    g: Line | Arc | Circle | Path,
    w: Decimal,
    shape: m.CopperShape,
) -> bool:
    if not _elements_touch(g, w, shape.boundary, Decimal(0)):
        return False
    return not (shape.voids and any(_element_inside_void(g, w, v) for v in shape.voids))


def _copper_shape_touches_copper_shape(
    s1: m.CopperShape,
    s2: m.CopperShape,
) -> bool:
    if not _elements_touch(s1.boundary, Decimal(0), s2.boundary, Decimal(0)):
        return False
    if s2.voids and any(_element_inside_void(s1.boundary, Decimal(0), v) for v in s2.voids):
        return False
    return not bool(
        s1.voids and any(_element_inside_void(s2.boundary, Decimal(0), v) for v in s1.voids)
    )


def item_touches(
    g1: Line | Arc | Circle | Path | m.CopperShape,
    w1: Decimal,
    g2: Line | Arc | Circle | Path | m.CopperShape,
    w2: Decimal,
) -> bool:
    for shape, other, width in ((g1, g2, w2), (g2, g1, w1)):
        edges = rectangle_edges(shape) if isinstance(shape, m.CopperShape) else None
        if edges is None:
            continue
        if isinstance(other, Arc):
            exact = exact_arc_rectangle_contact(other, width, edges)
            if exact is not None:
                return exact
        if isinstance(other, Line | Circle):
            points = (other.start, other.end) if isinstance(other, Line) else (other.center,)
            return any(
                min(edge.start.x for edge in edges)
                <= point.x
                <= max(edge.start.x for edge in edges)
                and min(edge.start.y for edge in edges)
                <= point.y
                <= max(edge.start.y for edge in edges)
                for point in points
            ) or any(exact_track_contact(edge, Decimal(0), other, width) for edge in edges)
    if isinstance(g1, m.CopperShape):
        if isinstance(g2, m.CopperShape):
            return _copper_shape_touches_copper_shape(g1, g2)
        return _element_touches_copper_shape(g2, w2, g1)
    if isinstance(g2, m.CopperShape):
        return _element_touches_copper_shape(g1, w1, g2)
    return _elements_touch(g1, w1, g2, w2)


def exact_track_contact(
    first: Line | Circle, first_width: Decimal, second: Line | Circle, second_width: Decimal
) -> bool:
    """Compare straight strokes and circular disks without rounded projections."""

    def point(value: Point) -> tuple[Fraction, Fraction]:
        return Fraction(value.x), Fraction(value.y)

    def distance(p: Point, line: Line) -> Fraction:
        x, y = point(p)
        ax, ay = point(line.start)
        bx, by = point(line.end)
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        if not length:
            return (x - ax) ** 2 + (y - ay) ** 2
        t = max(Fraction(0), min(Fraction(1), ((x - ax) * dx + (y - ay) * dy) / length))
        return (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2

    radius = (Fraction(first_width) + Fraction(second_width)) / 2
    if isinstance(first, Circle):
        radius += Fraction(first.radius)
    if isinstance(second, Circle):
        radius += Fraction(second.radius)
    if isinstance(first, Circle):
        if isinstance(second, Circle):
            x, y = point(first.center)
            u, v = point(second.center)
            return (x - u) ** 2 + (y - v) ** 2 <= radius * radius
        return distance(first.center, second) <= radius * radius
    if isinstance(second, Circle):
        return distance(second.center, first) <= radius * radius

    def cross(a: Point, b: Point, c: Point) -> Fraction:
        ax, ay = point(a)
        bx, by = point(b)
        cx, cy = point(c)
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    if (
        cross(first.start, first.end, second.start) * cross(first.start, first.end, second.end) < 0
        and cross(second.start, second.end, first.start)
        * cross(second.start, second.end, first.end)
        < 0
    ):
        return True
    return (
        min(
            distance(first.start, second),
            distance(first.end, second),
            distance(second.start, first),
            distance(second.end, first),
        )
        <= radius * radius
    )


def _exact_arc_point_contact(arc: Arc, point: Point, allowance: Fraction) -> bool | None:
    """Compare point distance to a swept Arc with squared rational bounds."""
    cx, cy = Fraction(arc.center.x), Fraction(arc.center.y)
    ax, ay = Fraction(arc.start.x) - cx, Fraction(arc.start.y) - cy
    bx, by = Fraction(arc.end.x) - cx, Fraction(arc.end.y) - cy
    radius_squared = ax * ax + ay * ay
    if radius_squared == 0 or radius_squared != bx * bx + by * by:
        return None
    px, py = Fraction(point.x) - cx, Fraction(point.y) - cy
    threshold = allowance * allowance
    if min((px - ax) ** 2 + (py - ay) ** 2, (px - bx) ** 2 + (py - by) ** 2) <= threshold:
        return True
    if not allegro_copper.point_in_arc_sector(point, arc):
        return False
    distance_squared = px * px + py * py
    remainder = distance_squared + radius_squared - threshold
    # Preserve the sign before squaring the two-radical distance inequality.
    return remainder <= 0 or remainder * remainder <= 4 * distance_squared * radius_squared


def exact_arc_disk_contact(
    arc: Arc, arc_width: Decimal, disk: Circle, disk_width: Decimal
) -> bool | None:
    return _exact_arc_point_contact(
        arc, disk.center, Fraction(disk.radius) + (Fraction(arc_width) + Fraction(disk_width)) / 2
    )


def exact_arc_rectangle_contact(arc: Arc, width: Decimal, edges: tuple[Line, ...]) -> bool | None:
    """Compare a circular stroke with a filled axis-aligned rectangle exactly."""
    cx, cy = Fraction(arc.center.x), Fraction(arc.center.y)
    ax, ay = Fraction(arc.start.x) - cx, Fraction(arc.start.y) - cy
    bx, by = Fraction(arc.end.x) - cx, Fraction(arc.end.y) - cy
    radius_squared = ax * ax + ay * ay
    if not radius_squared or radius_squared != bx * bx + by * by:
        return None
    allowance = Fraction(width) / 2
    xmin, xmax = min(Fraction(e.start.x) for e in edges), max(Fraction(e.start.x) for e in edges)
    ymin, ymax = min(Fraction(e.start.y) for e in edges), max(Fraction(e.start.y) for e in edges)

    def sign(a: Fraction, b: Fraction, q: Fraction) -> int:
        # Preserve the sign before comparing the squared radical terms.
        if not b or not q:
            return (a > 0) - (a < 0)
        if not a or (a > 0) == (b > 0):
            return (b > 0) - (b < 0)
        difference = a * a - b * b * q
        return ((difference > 0) - (difference < 0)) * ((a > 0) - (a < 0))

    def in_sweep(x: Fraction, u: Fraction, y: Fraction, v: Fraction, q: Fraction) -> bool:
        # The candidate direction is (x + u*sqrt(q), y + v*sqrt(q)).
        left = sign(ax * y - ay * x, ax * v - ay * u, q)
        right = sign(x * by - y * bx, u * by - v * bx, q)
        if arc.clockwise:
            left, right = -right, -left
        sweep_cross = (bx * ay - by * ax) if arc.clockwise else (ax * by - ay * bx)
        return left >= 0 and right >= 0 if sweep_cross >= 0 else left >= 0 or right >= 0

    for endpoint in (arc.start, arc.end):
        x, y = Fraction(endpoint.x), Fraction(endpoint.y)
        dx, dy = max(xmin - x, Fraction(0), x - xmax), max(ymin - y, Fraction(0), y - ymax)
        if dx * dx + dy * dy <= allowance * allowance:
            return True
    for edge in edges:
        if _exact_arc_point_contact(arc, edge.start, allowance):
            return True

    zero = Fraction(0)
    for horizontal, fixed, low, high in (
        (True, ymin - cy, xmin - cx, xmax - cx),
        (True, ymax - cy, xmin - cx, xmax - cx),
        (False, xmin - cx, ymin - cy, ymax - cy),
        (False, xmax - cx, ymin - cy, ymax - cy),
    ):
        remaining = radius_squared - fixed * fixed
        for direction in (Fraction(-1), Fraction(1)):
            # Centerline crossings have one rational and one radical coordinate.
            if (
                remaining >= 0
                and sign(-low, direction, remaining) >= 0
                and sign(-high, direction, remaining) <= 0
            ):
                candidate = (
                    (zero, direction, fixed, zero) if horizontal else (fixed, zero, zero, direction)
                )
                if in_sweep(*candidate, remaining):
                    return True
            # An interior edge minimum away from a crossing is at a cardinal extremum.
            if (
                low <= 0 <= high
                and sign(allowance - fixed, direction, radius_squared) >= 0
                and sign(-allowance - fixed, direction, radius_squared) <= 0
            ):
                candidate = (
                    (zero, zero, direction, zero) if horizontal else (direction, zero, zero, zero)
                )
                if in_sweep(*candidate, zero):
                    return True
    return False


def exact_arc_line_contact(
    arc: Arc, arc_width: Decimal, line: Line, line_width: Decimal
) -> bool | None:
    """Compare round strokes in an axis-aligned or finite exact rotated frame."""
    if line.start.x != line.end.x and line.start.y != line.end.y:
        dx = Fraction(line.end.x) - Fraction(line.start.x)
        dy = Fraction(line.end.y) - Fraction(line.start.y)
        squared = dx * dx + dy * dy
        length = Fraction(isqrt(squared.numerator), isqrt(squared.denominator))
        if length * length != squared:
            return None
        cosine, sine = dx / length, dy / length
        try:
            decimal_from_fraction(cosine)
            decimal_from_fraction(sine)
        except PlainEDAError as error:
            if error.diagnostic.code != "NON_TERMINATING_DECIMAL":
                raise
            return None

        center = arc.center

        def rotate(point: Point) -> Point:
            x = Fraction(point.x) - Fraction(center.x)
            y = Fraction(point.y) - Fraction(center.y)
            return Point(
                decimal_from_fraction(cosine * x + sine * y),
                decimal_from_fraction(-sine * x + cosine * y),
            )

        # This determinant-one isometry preserves distances, caps and sweep sense.
        arc = Arc(rotate(arc.start), rotate(arc.end), rotate(center), arc.clockwise)
        line = Line(rotate(line.start), rotate(line.end))
    # A segment is a degenerate axis-aligned rectangle. The two stroke radii
    # sum to the distance allowance, including both round endpoint caps.
    return exact_arc_rectangle_contact(
        arc,
        decimal_from_fraction(Fraction(arc_width) + Fraction(line_width)),
        (line, Line(line.end, line.start)),
    )


def rectangle_edges(shape: m.CopperShape) -> tuple[Line, ...] | None:
    """Recognize a static, void-free axis-aligned rectangular disk exactly."""
    if shape.kind != m.ShapeKind.STATIC or shape.voids or not isinstance(shape.boundary, Path):
        return None
    edges = tuple(segment for segment in shape.boundary.segments if isinstance(segment, Line))
    points = {edge.start for edge in edges}
    if (
        len(edges) != 4
        or len(shape.boundary.segments) != 4
        or len(points) != 4
        or len({p.x for p in points}) != 2
        or len({p.y for p in points}) != 2
        or any(edge.start.x != edge.end.x and edge.start.y != edge.end.y for edge in edges)
    ):
        return None
    return edges
