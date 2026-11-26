"""Decode observed property units without locale or formatting assumptions."""

from decimal import Decimal
from fractions import Fraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, decimal_from_fraction, number
from plaineda.footprint.properties import PropertyValue
from plaineda.native.allegro.observation import NativeValue


def degrees(value: PropertyValue) -> Decimal:
    """Canonical numeric angles are degrees; native strings must name their unit."""
    if isinstance(value, str):
        tokens = value.split()
        if len(tokens) != 2 or tokens[1].casefold() not in {"degree", "degrees", "deg"}:
            raise PlainEDAError(
                "NATIVE_PROPERTY_UNIT_UNAVAILABLE", "An explicit degree unit is required."
            )
        return number(tokens[0])
    return number(value)


def decode(raw: NativeValue, data_type: str, units: Units, unit_label: str = "") -> PropertyValue:
    if data_type in {
        "STRING",
        "STRING_ID",
        "NAME",
        "SCLASS_INDEX_DBREP_ARRAY",
        "SCLASS_INDEX_ENUM_ARRAY",
        "SCLASS_INDEX_VALUE_ARRAY",
    }:
        if not isinstance(raw, str):
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "A string property is required.")
        return raw
    if data_type == "BOOLEAN":
        if raw is not True:
            raise PlainEDAError(
                "INVALID_NATIVE_PROPERTY", "A native Boolean assignment represents presence."
            )
        return True
    if data_type == "MILDEGREE":
        if not isinstance(raw, str):
            raise PlainEDAError(
                "INVALID_NATIVE_PROPERTY", "A native angle must include its degree unit."
            )
        return degrees(raw)
    if data_type == "DESIGN_UNITS":
        if isinstance(raw, str):
            tokens = raw.split()
            names = {"mm": "mm", "mil": "mil", "mils": "mil", "in": "in", "um": "um"}
            native_unit = names.get(tokens[1].casefold()) if len(tokens) == 2 else None
            if native_unit is None:
                raise PlainEDAError(
                    "NATIVE_PROPERTY_UNIT_UNAVAILABLE", "Unknown design-property unit."
                )
            source = Units(native_unit, units.accuracy)
            exact = (
                Fraction(number(tokens[0]))
                * Fraction(source.millimeters)
                / Fraction(units.millimeters)
            )
            return number(decimal_from_fraction(exact))
        return number(raw)
    if data_type in {"INTEGER", "REAL"}:
        if isinstance(raw, str):
            first, _, suffix = raw.strip().partition(" ")
            if suffix.strip() != unit_label:
                raise PlainEDAError(
                    "NATIVE_PROPERTY_UNIT_UNAVAILABLE", "The numeric property unit differs."
                )
            raw = first
        decoded = number(raw)
        if data_type == "INTEGER":
            if decoded != decoded.to_integral_value():
                raise PlainEDAError(
                    "INVALID_NATIVE_PROPERTY", "An integer property is not integral."
                )
            return int(decoded)
        return decoded
    # Other dimensional types retain their explicit scalar/unit until a typed
    # quantity route has been verified. Never infer a unit from a field label.
    if isinstance(raw, str | int | Decimal) and not isinstance(raw, bool):
        return raw
    raise PlainEDAError(
        "NATIVE_PROPERTY_VALUE_UNAVAILABLE", "The property needs a typed value route."
    )
