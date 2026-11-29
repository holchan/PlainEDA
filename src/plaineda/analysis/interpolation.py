"""Reproducible linear interpolation of exact material coefficients."""

from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import decimal_from_fraction, number


def linear(
    coordinate: Decimal,
    lower_coordinate: Decimal,
    upper_coordinate: Decimal,
    lower_value: Decimal,
    upper_value: Decimal,
) -> tuple[Decimal, bool]:
    """Evaluate the final rational coefficient, rounding only nonterminating results."""
    weight = (Fraction(coordinate) - Fraction(lower_coordinate)) / (
        Fraction(upper_coordinate) - Fraction(lower_coordinate)
    )
    coefficient = Fraction(lower_value) + weight * (Fraction(upper_value) - Fraction(lower_value))
    try:
        return number(decimal_from_fraction(coefficient)), False
    except PlainEDAError as error:
        if error.diagnostic.code != "NON_TERMINATING_DECIMAL":
            raise
    with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
        value = Decimal(coefficient.numerator) / Decimal(coefficient.denominator)
    return number(value), True
