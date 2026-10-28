"""Decode native binary-float reporting without accepting arbitrary subgrid edits."""

import math
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, decimal_text, number
from plaineda.footprint.artwork import Point
from plaineda.native.allegro.observation import NativeValue


def grid(value: NativeValue, units: Units, *, extra_digits: int = 0) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise PlainEDAError("INVALID_NATIVE_NUMBER", "A native numeric value is required.")
    actual = number(value)
    if type(extra_digits) is not int or not 0 <= extra_digits <= 1:
        raise PlainEDAError("INVALID_NATIVE_PRECISION", "Only half-grid reporting is supported.")
    # A public coordinate can undergo a binary division/multiplication before
    # its %.17g observation. Two ULPs cover those reporting operations; this
    # allowance never scales with the requested design quantum.
    with localcontext() as context:
        context.prec = 240
        quantum = units.quantum.scaleb(-extra_digits)
        rounded = actual.quantize(quantum, rounding=ROUND_HALF_EVEN)
        allowance = Decimal.from_float(math.ulp(max(1.0, abs(float(actual))))) * 2
        if allowance >= quantum / 2:
            raise PlainEDAError(
                "NATIVE_PRECISION_AMBIGUOUS",
                "Native reporting cannot distinguish neighboring values on this grid.",
            )
        if abs(actual - rounded) > allowance:
            raise PlainEDAError(
                "NATIVE_VALUE_OFF_GRID", "The observed value is outside its attested native grid."
            )
        return rounded


def analytic(value: NativeValue, units: Units) -> Decimal:
    """Keep an analytic binary64 quantity, which need not lie on the drawing grid."""
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise PlainEDAError("INVALID_NATIVE_NUMBER", "A native analytic number is required.")
    actual = number(value)
    # Analytic centers and radii are not database-grid coordinates. A value
    # close to the grid can still be genuine curve-fit data; snapping it can
    # change which exact circle its grid endpoints describe. The shortest
    # decimal round-trips the observed binary64 value and is idempotent.
    return number(str(float(actual)))


def analytic_literal(value: Decimal, units: Units) -> str:
    """Refuse precision the native scalar cannot represent before construction."""
    if analytic(value, units) != value:
        raise PlainEDAError(
            "NATIVE_ANALYTIC_PRECISION_UNSUPPORTED",
            "The analytic value exceeds exact native scalar precision.",
            remedy="Use the shortest decimal that represents the intended native value.",
        )
    return decimal_text(value)


def analytic_point(value: Point, units: Units) -> str:
    return f"(list {analytic_literal(value.x, units)} {analytic_literal(value.y, units)})"
