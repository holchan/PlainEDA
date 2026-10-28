"""Derive a grid point that preserves an analytic circle through public arc APIs."""

import math
from decimal import Decimal, localcontext
from functools import lru_cache

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Circle, Point

SEARCH_LIMIT = 1_000_000


@lru_cache(maxsize=4096)
def anchor(circle: Circle, units: Units) -> Point | None:
    """Keep the usual constructor when safe; otherwise search explicit source geometry.

    Database circle endpoints lie on the drawing grid. Choosing only the positive
    X endpoint can change a legacy circle's radius. No native seed, stored angle,
    approximation budget or relaxed reopen comparison belongs to this search.
    """
    cx, cy, radius = float(circle.center.x), float(circle.center.y), float(circle.radius)
    quantum = float(units.quantum)
    scale = max(abs(cx), abs(cy), radius)
    bound = math.ulp(scale) * 2
    if not all(math.isfinite(value) for value in (cx, cy, radius)) or bound >= quantum / 2:
        raise PlainEDAError(
            "NATIVE_PRECISION_AMBIGUOUS", "The circle exceeds native grid precision."
        )

    def point(ix: int, iy: int) -> Point:
        with localcontext() as context:
            context.prec = 240
            return Point(Decimal(ix) * units.quantum, Decimal(iy) * units.quantum)

    def matches(value: Point) -> bool:
        # The database computes the radius in DBU, then reports it in user
        # units. Testing only a user-unit hypot can choose the wrong endpoint
        # at a cancellation boundary, despite the same mathematical circle.
        dbu = 10**units.accuracy
        ix, iy = round(float(value.x) * dbu), round(float(value.y) * dbu)
        actual = math.sqrt((ix - cx * dbu) ** 2 + (iy - cy * dbu) ** 2) * quantum
        return abs(actual - radius) <= bound

    axis = point(round((cx + radius) / quantum), round(cy / quantum))
    if matches(axis):
        return None
    middle = round(cx / quantum)
    low, high = math.ceil((cx - radius) / quantum), math.floor((cx + radius) / quantum)
    attempts = 0
    for distance in range(min(max(middle - low, high - middle) + 1, SEARCH_LIMIT)):
        for ix in (middle,) if distance == 0 else (middle + distance, middle - distance):
            if not low <= ix <= high:
                continue
            attempts += 1
            if attempts > SEARCH_LIMIT:
                break
            x = float(point(ix, 0).x)
            remaining = radius * radius - (x - cx) ** 2
            if remaining < 0:
                continue
            dy = math.sqrt(remaining)
            for y in (cy + dy, cy - dy):
                candidate = point(ix, round(y / quantum))
                if matches(candidate):
                    return candidate
        if attempts > SEARCH_LIMIT:
            break
    raise PlainEDAError(
        "NATIVE_CIRCLE_PRECISION_UNSUPPORTED",
        "No endpoint preserving the analytic circle was found within the native search budget.",
        remedy="Keep the canonical circle; select finer drawing accuracy for native construction.",
    )
