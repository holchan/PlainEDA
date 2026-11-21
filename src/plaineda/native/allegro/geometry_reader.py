"""Decode live native geometry independently of construction plans."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Circle, Cubic, Line, Path, Point
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.numbers import analytic
from plaineda.native.allegro.observation import NativeObject, NativeValue, Observation


def center(value: NativeValue, units: Units) -> Point:
    if not isinstance(value, tuple) or len(value) != 2:
        raise PlainEDAError("INVALID_NATIVE_POINT", "Expected a two-dimensional analytic center.")
    return Point(analytic(value[0], units), analytic(value[1], units))


def read(
    item: NativeObject, observation: Observation, units: Units, *, extra_digits: int = 0
) -> Circle | Path:
    fields = item.attributes
    kind = fields.get("objType")
    if kind == "arc" and fields.get("isCircle") is True:
        return Circle(center(fields.get("xy"), units), analytic(fields.get("radius"), units))
    if kind in {"line", "arc"}:
        endpoints = fields.get("startEnd")
        if not isinstance(endpoints, tuple) or len(endpoints) != 2:
            raise PlainEDAError("INVALID_NATIVE_GEOMETRY", "Expected two segment endpoints.")
        start, end = (native_point(point, units, extra_digits=extra_digits) for point in endpoints)
        segment = (
            Arc(
                start,
                end,
                center(fields.get("xy"), units),
                fields.get("isClockwise") is True,
            )
            if kind == "arc"
            else Line(start, end)
        )
        return Path((segment,))
    children = related(fields.get("segments"), observation)
    segments: list[Line | Arc | Cubic] = []
    for child in children:
        decoded = read(child, observation, units, extra_digits=extra_digits)
        if isinstance(decoded, Circle):
            if len(children) == 1:
                return decoded
            raise PlainEDAError(
                "NATIVE_GEOMETRY_UNSUPPORTED",
                "A circular boundary needs a dedicated observation route.",
            )
        segments.extend(decoded.segments)
    closed = bool(segments and segments[0].start == segments[-1].end)
    decoded_path = Path(tuple(segments), closed)
    if (
        kind in {"shape", "polygon"}
        and closed
        and len(segments) == 2
        and all(isinstance(segment, Arc) for segment in segments)
    ):
        first, second = segments
        assert isinstance(first, Arc) and isinstance(second, Arc)
        if (
            first.center == second.center
            and first.clockwise == second.clockwise
            and first.start.x + first.end.x == first.center.x * 2
            and first.start.y + first.end.y == first.center.y * 2
        ):
            from decimal import localcontext

            with localcontext() as ctx:
                ctx.prec = max(ctx.prec, 200)
                radius = (
                    (first.start.x - first.center.x) ** 2 + (first.start.y - first.center.y) ** 2
                ).sqrt()
            return Circle(first.center, analytic(radius, units))
    return decoded_path
