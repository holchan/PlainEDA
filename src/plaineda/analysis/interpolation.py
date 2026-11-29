"""Reproducible linear interpolation of exact material coefficients."""

from decimal import Decimal
from fractions import Fraction

from plaineda.analysis.quantities import decimal_from_rational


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
    return decimal_from_rational(coefficient)
