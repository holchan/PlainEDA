"""Derive the source-free response of the bounded passive RC study."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

from plaineda.analysis.model import CircuitTransientStudy, VoltageVector
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.values import decimal_from_fraction, number


def _exact_product(left: Decimal, right: Decimal) -> Decimal | None:
    """Multiply without observing or changing the caller's Decimal context."""
    try:
        return number(decimal_from_fraction(Fraction(left) * Fraction(right)))
    except PlainEDAError as error:
        if error.diagnostic.code != "INVALID_NUMBER":
            raise
        return None


def _initial_voltage(study: CircuitTransientStudy, vector: VoltageVector) -> Decimal:
    if vector.positive == vector.negative:
        return Decimal(0)
    capacitor = study.circuit.capacitor
    if (vector.positive, vector.negative) == (capacitor.positive, capacitor.negative):
        voltage = capacitor.initial_voltage.value
    elif (vector.positive, vector.negative) == (capacitor.negative, capacitor.positive):
        voltage = capacitor.initial_voltage.value.copy_negate()
    else:
        raise PlainEDAError(
            "RC_RESPONSE_VECTOR_UNSUPPORTED",
            "A saved voltage vector must follow the resolved capacitor terminals.",
            f"{study.path}:save",
            "Select the observed RC node relative to ground or reverse those operands.",
        )
    if study.initial_state == "equilibrium":
        return Decimal(0)
    return voltage


def natural_response(study: CircuitTransientStudy) -> Table:
    """Return the exact ideal-parallel-RC coefficients for one resolved study."""
    response: dict[str, object] = {
        "model": "ideal-parallel-rc",
        "voltages": tuple(
            {
                "expression": vector.authored,
                "initial_voltage": {"value": _initial_voltage(study, vector), "unit": "V"},
            }
            for vector in study.save
        ),
    }
    time_constant = _exact_product(
        study.circuit.resistor.resistance.value,
        study.circuit.capacitor.capacitance.value,
    )
    if time_constant is None:
        response["time_constant_limitation"] = {"reason": "product-number-bounds"}
    else:
        response["time_constant"] = {"value": time_constant, "unit": "s"}
    return table(freeze(response))


def signed_voltage(value: Decimal) -> str:
    """Format an initial voltage with its sign for human inspection."""
    magnitude = format(value.copy_abs(), "f")
    return ("-" if value < 0 else "+") + magnitude
