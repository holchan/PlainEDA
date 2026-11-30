"""Judge explicit native registration transforms without relaxing ordinary geometry."""

import math
from dataclasses import replace
from decimal import Decimal, localcontext

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import stroke_path
from plaineda.core.values import Units
from plaineda.footprint.artwork import (
    Arc,
    Circle,
    Geometry,
    Line,
    Path,
    Point,
    Segment,
    geometry_from_data,
    geometry_witness_data,
)
from plaineda.footprint.masters import translate
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.geometry_comparator import verify as exact
from plaineda.native.allegro.numbers import analytic


def restore(geometry: Geometry, frame: Point, units: Units) -> Geometry:
    """Decode the absolute analytic scalar after an explicit native frame transform."""
    moved = translate(geometry, frame)

    def point(value: Point) -> Point:
        return Point(analytic(value.x, units), analytic(value.y, units))

    if isinstance(moved, Circle):
        return replace(moved, center=point(moved.center))
    return replace(
        moved,
        segments=tuple(
            replace(segment, center=point(segment.center)) if isinstance(segment, Arc) else segment
            for segment in moved.segments
        ),
    )


def verify(
    expected: Geometry,
    actual: Geometry,
    units: Units,
    identity: str,
    frames: tuple[Point, ...],
    *,
    expected_widths: tuple[Decimal, ...] = (),
    actual_widths: tuple[Decimal, ...] = (),
) -> tuple[Normalization, ...]:
    """Only analytic centers receive a bounded frame-operation allowance.

    Endpoints, winding, kind, multiplicity and grid coordinates keep their usual
    comparison. The bound follows binary64 operands, never drawing accuracy.
    Every accepted center difference becomes an explicit normalization record.
    """
    try:
        result = exact(
            expected,
            actual,
            units,
            identity,
            expected_widths=expected_widths,
            actual_widths=actual_widths,
        )
        return (result,) if result is not None else ()
    except PlainEDAError as failure:
        if failure.diagnostic.code != "NATIVE_GEOMETRY_MISMATCH":
            raise

    def center(source: Point, observed: Point, field: str) -> tuple[Normalization, ...]:
        records: list[Normalization] = []
        for axis in ("x", "y"):
            wanted, value = getattr(source, axis), getattr(observed, axis)
            if wanted == value:
                continue
            with localcontext() as context:
                context.prec = 240
                operands = [abs(wanted), abs(value)]
                for frame in frames:
                    origin = getattr(frame, axis)
                    operands.extend((abs(origin), abs(wanted - origin), abs(value - origin)))
                bound = Decimal.from_float(math.ulp(float(max(operands)))) * 2
                if not frames or bound >= units.quantum / 2 or abs(wanted - value) > bound:
                    raise PlainEDAError(
                        "NATIVE_GEOMETRY_MISMATCH",
                        "An analytic center changed beyond frame roundoff.",
                        identity,
                    )
                records.append(Normalization(identity, wanted, value, bound, field + "." + axis))
        return tuple(records)

    if isinstance(expected, Circle) and isinstance(actual, Circle):
        circle_records = center(expected.center, actual.center, "geometry.center")
        radius = exact(expected, replace(actual, center=expected.center), units, identity)
        return (*circle_records, *((radius,) if radius is not None else ()))
    if not isinstance(expected, Path) or not isinstance(actual, Path):
        raise PlainEDAError("NATIVE_GEOMETRY_MISMATCH", "Geometry kind differs.", identity)
    source = geometry_from_data(geometry_witness_data(expected))
    observed = geometry_from_data(geometry_witness_data(actual))
    if expected_widths:
        source, expected_widths = stroke_path(expected, expected_widths)
    if actual_widths:
        observed, actual_widths = stroke_path(actual, actual_widths)
    assert isinstance(source, Path) and isinstance(observed, Path)
    if source.closed != observed.closed or len(source.segments) != len(observed.segments):
        raise PlainEDAError("NATIVE_GEOMETRY_MISMATCH", "Boundary membership differs.", identity)
    variants = [(observed.segments, actual_widths)]
    if source.closed:
        variants.append(
            (
                tuple(
                    Arc(s.end, s.start, s.center, not s.clockwise)
                    if isinstance(s, Arc)
                    else Line(s.end, s.start)
                    if isinstance(s, Line)
                    else s
                    for s in reversed(observed.segments)
                ),
                tuple(reversed(actual_widths)),
            )
        )
    for variant, variant_widths in variants:
        for offset in range(len(variant) if source.closed else 1):
            if variant[offset].start != source.segments[0].start:
                continue
            candidate = variant[offset:] + variant[:offset]
            candidate_widths = variant_widths[offset:] + variant_widths[:offset]
            if candidate_widths != expected_widths:
                continue
            records: list[Normalization] = []
            corrected: list[Segment] = []
            try:
                for index, (wanted, value) in enumerate(
                    zip(source.segments, candidate, strict=True)
                ):
                    if (
                        type(wanted) is not type(value)
                        or wanted.start != value.start
                        or wanted.end != value.end
                    ):
                        raise PlainEDAError(
                            "NATIVE_GEOMETRY_MISMATCH", "A segment changed.", identity
                        )
                    if isinstance(wanted, Arc) and isinstance(value, Arc):
                        if wanted.clockwise != value.clockwise:
                            raise PlainEDAError(
                                "NATIVE_GEOMETRY_MISMATCH", "An arc reversed.", identity
                            )
                        records.extend(
                            center(
                                wanted.center, value.center, f"geometry.segments[{index}].center"
                            )
                        )
                        value = replace(value, center=wanted.center)
                    corrected.append(value)
                exact(
                    source,
                    Path(tuple(corrected), source.closed),
                    units,
                    identity,
                    expected_widths=expected_widths,
                    actual_widths=candidate_widths,
                )
            except PlainEDAError as failure:
                if failure.diagnostic.code != "NATIVE_GEOMETRY_MISMATCH":
                    raise
            else:
                return tuple(records)
    raise PlainEDAError("NATIVE_GEOMETRY_MISMATCH", "Registered boundary changed.", identity)
