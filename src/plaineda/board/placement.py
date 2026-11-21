"""Characterized physical terminal placement shared by validation and route anchors."""

from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext

from plaineda.board import model as m
from plaineda.core.geometry import Point
from plaineda.footprint.contacts import Pin
from plaineda.footprint.package import Footprint

_PI = Decimal(
    "3.1415926535897932384626433832795028841971693993751058209749445923078164062862089986280348253421170679"
)


def _sin_cos_degrees(degrees: Decimal) -> tuple[Decimal, Decimal]:
    """Evaluate rotation with Decimal precision beyond the native Board grid."""
    with localcontext() as context:
        context.prec = 120
        angle = (degrees % Decimal(360)) * _PI / Decimal(180)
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
        return sine, cosine


def _native_grid(value: Decimal, quantum: Decimal) -> Decimal | None:
    """Round to the native grid, refusing exact half-grid ties."""
    scaled = value / quantum
    lower = scaled.to_integral_value(rounding=ROUND_FLOOR)
    if scaled - lower == Decimal("0.5"):
        return None
    return scaled.to_integral_value(rounding=ROUND_HALF_UP) * quantum


def component_pin_position(
    board: m.Board, component: m.Component, footprint: Footprint, pin: Pin
) -> Point | None:
    """Convert local units, mirror about local Y, rotate, then translate.

    Quarter turns are exact. Other rotations use Decimal trigonometry and the
    characterized native grid; a coordinate exactly between grid points is
    unresolved because native tie-breaking has not been characterized.
    """
    x = footprint.units.convert(pin.position.x, board.units)
    y = footprint.units.convert(pin.position.y, board.units)
    if component.side == m.Side.BOTTOM:
        x = -x
    if component.rotation % 90:
        sine, cosine = _sin_cos_degrees(component.rotation)
        with localcontext() as context:
            context.prec = 160
            native_x = _native_grid(component.at.x + x * cosine - y * sine, board.units.quantum)
            native_y = _native_grid(component.at.y + x * sine + y * cosine, board.units.quantum)
            if native_x is None or native_y is None:
                return None
            return Point(native_x, native_y)
    with localcontext() as context:
        context.prec = max(context.prec, 200)
        for _ in range(int(component.rotation / 90) % 4):
            x, y = -y, x
        return Point(component.at.x + x, component.at.y + y)
