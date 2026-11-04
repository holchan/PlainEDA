"""Select an exact public construction route when large coordinates cancel arc precision."""

from __future__ import annotations

import math
from collections.abc import Callable
from decimal import ROUND_FLOOR, Decimal
from itertools import product, zip_longest
from pathlib import Path as FilePath

from plaineda.core.values import Units, decimal_text
from plaineda.footprint.artwork import Arc, Entity, Kind, Path, Point
from plaineda.native.allegro.numbers import analytic_point
from plaineda.native.allegro.skill import string


def arcs(entity: Entity) -> tuple[Arc, ...]:
    if (
        not isinstance(entity.geometry, Path)
        or entity.kind in {Kind.CLINE, Kind.VOID}
        or entity.net
        or entity.owner is not None
        or entity.layer.startswith("ETCH/")
    ):
        return ()
    return tuple(segment for segment in entity.geometry.segments if isinstance(segment, Arc))


def definitions() -> str:
    return (FilePath(__file__).parent / "resources/exact_arcs.il").read_text(encoding="utf-8")


def origins(values: tuple[Arc, ...], units: Units) -> tuple[Point, ...]:
    """Bounded grid frames give each contour arc a chance to avoid cancellation."""
    centers = tuple(dict.fromkeys(arc.center for arc in values))[:64]
    candidates = tuple(_center_origins(center, units) for center in centers)
    if not any(candidates):
        return ()
    # Keep the established first-centre routes in their original order.
    # Later centres receive a separate bounded fallback budget.
    later = (origin for row in zip_longest(*candidates[1:]) for origin in row if origin is not None)
    local = tuple(dict.fromkeys((*candidates[0], *later)))[:128]
    # Binary grid translations exercise cancellation frames that decimal
    # truncation cannot reach. Extent checks precede every native attempt.
    binary = tuple(
        point
        for exponent in range(32)
        for offset in (units.quantum * 2**exponent, -units.quantum * 2**exponent)
        for point in (Point(offset, Decimal(0)), Point(Decimal(0), offset))
    )
    return tuple(dict.fromkeys((*local, *binary)))


def _center_origins(center: Point, units: Units) -> tuple[Point, ...]:
    magnitude = max(abs(center.x), abs(center.y))
    if not magnitude:
        return ()
    preferred = max(-units.accuracy, magnitude.adjusted() - 1)
    powers = (*range(preferred, -units.accuracy - 1, -1), preferred + 1, preferred + 2)
    result: list[Point] = []
    axes: tuple[list[Decimal], list[Decimal]] = ([Decimal(0)], [Decimal(0)])
    for exponent in powers[:16]:
        quantum = Decimal(1).scaleb(exponent)
        origin = Point(
            (center.x / quantum).to_integral_value(rounding=ROUND_FLOOR) * quantum,
            (center.y / quantum).to_integral_value(rounding=ROUND_FLOOR) * quantum,
        )
        if origin != Point(Decimal(0), Decimal(0)) and origin not in result:
            result.append(origin)
        for axis, coordinate in zip(axes, (origin.x, origin.y), strict=True):
            if coordinate not in axis:
                axis.append(coordinate)
    # Cancellation can affect only one coordinate. Keep the other axis in
    # its original frame, and try independently derived grid origins.
    for x, y in product(*axes):
        origin = Point(x, y)
        if origin != Point(Decimal(0), Decimal(0)) and origin not in result:
            result.append(origin)
        if len(result) >= 64:
            break
    return tuple(result)


def inputs(center: Point) -> tuple[Point, ...]:
    """Bounded neighbouring constructor inputs; only measured exact outputs can survive."""
    offsets = [(0, 0)]
    for distance in range(1, 9):
        offsets.extend(((distance, 0), (-distance, 0), (0, distance), (0, -distance)))
    offsets.extend((x, y) for x in range(-2, 3) for y in range(-2, 3))

    def adjacent(value: Decimal, count: int) -> Decimal:
        if not value:
            return value
        result = float(value)
        for _ in range(abs(count)):
            result = math.nextafter(result, math.inf if count > 0 else -math.inf)
        return Decimal(str(result)) if math.isfinite(result) else value

    return tuple(
        dict.fromkeys(
            Point(adjacent(center.x, x), adjacent(center.y, y)) for x, y in offsets
        )
    )


def _condition(entity: Entity, units: Units, create: Callable[[str], list[str]]) -> list[str]:
    assert isinstance(entity.geometry, Path)
    if len(arcs(entity)) > 64:
        return []
    lines = [
        "(unless pedaObject",
        '(setq pedaArcInputs (makeTable "plaineda_arc_inputs" nil))',
        "(setq pedaArcInputsComplete t)",
    ]
    format = string(f"%.{units.accuracy}f,%.{units.accuracy}f")
    for index, arc in enumerate(entity.geometry.segments):
        if not isinstance(arc, Arc):
            continue
        candidates = "(list " + " ".join(analytic_point(p, units) for p in inputs(arc.center)) + ")"
        lines.extend(
            (
                "(when pedaArcInputsComplete",
                "(setq pedaArcInput (pedaExactArcInput "
                f"{analytic_point(arc.center, units)} {analytic_point(arc.start, units)} "
                f"{analytic_point(arc.end, units)} {'t' if arc.clockwise else 'nil'} "
                f"{string(entity.layer)} {candidates} {format}))",
                f"(setarray pedaArcInputs {index} pedaArcInput)",
                "(unless pedaArcInput (setq pedaArcInputsComplete nil)))",
            )
        )
    lines.extend(
        (
            "(when pedaArcInputsComplete",
            *create("pedaArcInputs"),
            ")",
            ")",
        )
    )
    return lines


def recover(
    entity: Entity,
    units: Units,
    create: Callable[[str | None], list[str]],
    *,
    conditioned: Callable[[str], list[str]] | None = None,
) -> list[str]:
    values = arcs(entity)
    candidates = origins(values, units)
    if not values or not candidates:
        return []
    assert isinstance(entity.geometry, Path)
    closed = "t" if entity.geometry.closed else "nil"
    format = string(f"%.{units.accuracy}f,%.{units.accuracy}f")
    match = f"(pedaExactArcsMatch pedaObject pedaWantedArcs {closed} {format})"
    lines = ["(when pedaObject", "(setq pedaWantedArcs nil)"]
    for arc in values:
        lines.append(
            "(setq pedaWantedArcs (cons (pedaExactArcKey "
            f"{analytic_point(arc.center, units)} {analytic_point(arc.start, units)} "
            f"{analytic_point(arc.end, units)} {'t' if arc.clockwise else 'nil'} "
            f"{closed} {format}) pedaWantedArcs))"
        )
    encoded_origins = (
        "(list "
        + " ".join(f"(list {decimal_text(p.x)} {decimal_text(p.y)})" for p in candidates)
        + ")"
    )
    lines.extend(
        (
            f"(unless {match}",
            '(setq pedaArcExtents (axlGetParam "paramDesign")->bBox)',
            "(setq pedaArcBounds pedaObject->bBox)",
            '(unless (axlDeleteObject pedaObject) (error "ARC_RECONSTRUCTION_DELETE_FAILED"))',
            "(setq pedaObject nil)",
            f"(foreach pedaArcOrigin {encoded_origins}",
            " (when (and (null pedaObject) "
            "(pedaExactArcOriginFits pedaArcBounds pedaArcExtents pedaArcOrigin))",
            *create("pedaArcOrigin"),
            " (when pedaObject",
            "  (setq pedaArcMoved "
            "(axlTransformObject pedaObject ?move pedaArcOrigin ?allOrNone t))",
            '  (unless pedaArcMoved (error "ARC_RECONSTRUCTION_MOVE_FAILED"))',
            "  (setq pedaObject (if (listp pedaArcMoved) (car pedaArcMoved) pedaArcMoved))",
            f"  (unless {match}",
            '   (unless (axlDeleteObject pedaObject) (error "ARC_RECONSTRUCTION_DELETE_FAILED"))',
            "   (setq pedaObject nil)))",
            " ))",
            *(_condition(entity, units, conditioned) if conditioned is not None else ()),
            f"(when (and pedaObject (not {match}))",
            '(unless (axlDeleteObject pedaObject) (error "ARC_RECONSTRUCTION_DELETE_FAILED"))',
            "(setq pedaObject nil))",
            # Retain the original constructor's result when no exact route exists.
            # The unchanged independent geometry gate will refuse it before publication.
            "(unless pedaObject",
            *create(None),
            ")",
            ")",
            ")",
        )
    )
    return lines
