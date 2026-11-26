"""Characterized physical terminal placement shared by validation and route anchors."""

from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction

from plaineda.board import model as m
from plaineda.core.geometry import Point
from plaineda.core.values import decimal_from_fraction
from plaineda.footprint.contacts import Pin
from plaineda.footprint.package import Footprint

_PI = Decimal(
    "3.1415926535897932384626433832795028841971693993751058209749445923078164062862089986280348253421170679"
)


def _sin_cos_degrees(degrees: Decimal) -> tuple[Decimal, Decimal]:
    """Evaluate rotation with Decimal precision beyond the native Board grid."""
    from decimal import Inexact, Rounded

    with localcontext() as context:
        context.prec = 120
        context.traps[Inexact] = False
        context.traps[Rounded] = False
        normalized = degrees % Decimal(360)
        angle = normalized * _PI / Decimal(180)
        if angle > _PI:
            angle -= Decimal(2) * _PI
        sine, sine_term = angle, angle
        cosine, cosine_term = Decimal(1), Decimal(1)
        index = 1
        while max(abs(sine_term), abs(cosine_term)) > Decimal("1e-110"):
            sine_term *= -(angle * angle) / Decimal((2 * index) * (2 * index + 1))
            cosine_term *= -(angle * angle) / Decimal((2 * index - 1) * (2 * index))
            sine += sine_term
            cosine += cosine_term
            index += 1
        # Exact half-valued components must retain unresolved native-grid ties.
        if normalized in (30, 150, 210, 330):
            sine = Decimal("0.5") if normalized < 180 else Decimal("-0.5")
        if normalized in (60, 120, 240, 300):
            cosine = Decimal("0.5") if normalized in (60, 300) else Decimal("-0.5")
        return sine, cosine


def _native_grid(value: Decimal, quantum: Decimal) -> Decimal | None:
    """Round to the native grid, refusing exact half-grid ties."""
    from decimal import Inexact, Rounded

    with localcontext() as context:
        context.prec = 160
        context.traps[Inexact] = False
        context.traps[Rounded] = False
        scaled = value / quantum
        lower = scaled.to_integral_value(rounding=ROUND_FLOOR)
        if scaled - lower == Decimal("0.5"):
            return None
        return scaled.to_integral_value(rounding=ROUND_HALF_UP) * quantum


def component_pin_position(
    board: m.Board, component: m.Component, footprint: Footprint, pin: Pin
) -> Point | None:
    """Convert local units, mirror about local Y, rotate, then translate.

    Quarter turns are exact; nondecimal or out-of-bounds results refuse.
    Other rotations use Decimal trigonometry and the characterized native grid;
    a coordinate exactly between grid points is
    unresolved because native tie-breaking has not been characterized.
    """
    from decimal import Inexact, Rounded

    turns = Fraction(component.rotation) / 90
    if turns.denominator == 1:
        scale = Fraction(footprint.units.millimeters) / Fraction(board.units.millimeters)
        x, y = Fraction(pin.position.x) * scale, Fraction(pin.position.y) * scale
        if component.side == m.Side.BOTTOM:
            x = -x
        for _ in range(int(turns) % 4):
            x, y = -y, x
        return Point(
            decimal_from_fraction(Fraction(component.at.x) + x),
            decimal_from_fraction(Fraction(component.at.y) + y),
        )

    with localcontext() as context:
        context.prec = max(context.prec, 200)
        context.traps[Inexact] = False
        context.traps[Rounded] = False
        x = footprint.units.convert(pin.position.x, board.units)
        y = footprint.units.convert(pin.position.y, board.units)
        if component.side == m.Side.BOTTOM:
            x = -x
        sine, cosine = _sin_cos_degrees(component.rotation)
        with localcontext() as projection_context:
            projection_context.prec = 160
            native_x = _native_grid(component.at.x + x * cosine - y * sine, board.units.quantum)
            native_y = _native_grid(component.at.y + x * sine + y * cosine, board.units.quantum)
            if native_x is None or native_y is None:
                return None
            return Point(native_x, native_y)
