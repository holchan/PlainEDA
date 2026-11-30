"""Reproducible linear interpolation of exact material coefficients."""

from decimal import Decimal
from fractions import Fraction

from plaineda.analysis.quantities import decimal_from_rational


def linear_rational(
    coordinate: Decimal,
    lower_coordinate: Decimal,
    upper_coordinate: Decimal,
    lower_value: Decimal,
    upper_value: Decimal,
) -> Fraction:
    """Evaluate the exact rational coefficient for a linear query."""
    weight = (Fraction(coordinate) - Fraction(lower_coordinate)) / (
        Fraction(upper_coordinate) - Fraction(lower_coordinate)
    )
    return Fraction(lower_value) + weight * (Fraction(upper_value) - Fraction(lower_value))


def linear(
    coordinate: Decimal,
    lower_coordinate: Decimal,
    upper_coordinate: Decimal,
    lower_value: Decimal,
    upper_value: Decimal,
) -> tuple[Decimal, bool]:
    """Render the linear coefficient, rounding only nonterminating results."""
    return decimal_from_rational(
        linear_rational(coordinate, lower_coordinate, upper_coordinate, lower_value, upper_value)
    )
