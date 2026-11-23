"""Keep authoring numbers exact and canonical identities portable."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import PurePosixPath

from plaineda.core.diagnostics import PlainEDAError

_WINDOWS_RESERVED_PATH_STEMS = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
        *(f"COM{digit}" for digit in "¹²³"),
        *(f"LPT{digit}" for digit in "¹²³"),
    }
)


def number(value: object) -> Decimal:
    """Read a finite decimal without accepting boolean or binary float input."""
    if isinstance(value, bool) or not isinstance(value, str | int | Decimal):
        raise PlainEDAError(
            "INVALID_NUMBER", "Use exact decimal input, not booleans or binary floats."
        )
    try:
        result = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise PlainEDAError("INVALID_NUMBER", f"Invalid decimal: {value!r}.") from exc
    if (
        not result.is_finite()
        or len(result.as_tuple().digits) > 128
        or abs(result.adjusted()) > 100
    ):
        raise PlainEDAError("INVALID_NUMBER", "A finite, bounded decimal is required.")
    return result.copy_abs() if result.is_zero() else result


def integer(value: object) -> int:
    """Decode an exact integer without truncation or accepting text/boolean input."""
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise PlainEDAError("INVALID_INTEGER", "Use an exact integer value.")
    result = number(value)
    if result != result.to_integral_value():
        raise PlainEDAError("INVALID_INTEGER", "Use an exact integer value.")
    return int(result)


def decimal_text(value: Decimal) -> str:
    """Format a number independently from locale and ambient Decimal context."""
    result = format(number(value), "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


@dataclass(frozen=True)
class Units:
    """Define physical coordinates and the native grid explicitly."""

    name: str
    accuracy: int

    def __post_init__(self) -> None:
        if self.name not in {"mm", "mil", "in", "um"}:
            raise PlainEDAError("UNKNOWN_UNIT", f"Unknown unit {self.name!r}.")
        if type(self.accuracy) is not int or not 0 <= self.accuracy <= 6:
            raise PlainEDAError("INVALID_ACCURACY", "Accuracy must be an integer from 0 to 6.")

    @property
    def millimeters(self) -> Decimal:
        return {
            "mm": Decimal(1),
            "mil": Decimal("0.0254"),
            "in": Decimal("25.4"),
            "um": Decimal("0.001"),
        }[self.name]

    @property
    def quantum(self) -> Decimal:
        return Decimal(1).scaleb(-self.accuracy)

    def convert(self, value: Decimal, target: Units) -> Decimal:
        val = number(value)
        if abs(val.adjusted()) > 100:
            raise PlainEDAError("INVALID_NUMBER", "A finite, bounded decimal is required.")
        if self.name == target.name:
            return val
        from fractions import Fraction

        exact = Fraction(val) * Fraction(self.millimeters) / Fraction(target.millimeters)
        den = exact.denominator
        while den % 2 == 0:
            den //= 2
        while den % 5 == 0:
            den //= 5
        with localcontext() as context:
            from decimal import Inexact, Rounded

            context.prec = 128 if den == 1 else 100
            context.traps[Inexact] = False
            context.traps[Rounded] = False
            return number(Decimal(exact.numerator) / Decimal(exact.denominator))


@dataclass(frozen=True)
class QuantizationPolicy:
    """Native-characterized rounding used for one dimensional owner route."""

    rounding: str
    evidence: str

    def __post_init__(self) -> None:
        if (
            self.rounding
            not in {
                "ROUND_CEILING",
                "ROUND_DOWN",
                "ROUND_FLOOR",
                "ROUND_HALF_DOWN",
                "ROUND_HALF_EVEN",
                "ROUND_HALF_UP",
                "ROUND_UP",
            }
            or not self.evidence.strip()
        ):
            raise PlainEDAError(
                "INVALID_QUANTIZATION_POLICY",
                "Quantization needs a supported rounding rule and native evidence reference.",
            )


@dataclass(frozen=True)
class LengthConversion:
    """One converted authored length and its exact physical loss report row."""

    owner: str
    field: str
    observed: Decimal
    observed_units: Units
    emitted: Decimal
    emitted_units: Units
    difference_mm: Decimal
    count: int = 1
    quantization_rounding: str | None = None
    quantization_evidence: str | None = None

    @property
    def quantized(self) -> bool:
        return self.difference_mm != 0


def resolve_extraction_units(
    native: Units,
    *,
    project_unit: str | None = None,
    project_accuracy: int | None = None,
    unit: str | None = None,
    accuracy: int | None = None,
) -> Units:
    """Resolve each extraction dimension independently: flag, project, native."""
    resolved_unit = unit if unit is not None else project_unit
    resolved_accuracy = accuracy if accuracy is not None else project_accuracy
    return Units(
        native.name if resolved_unit is None else resolved_unit,
        native.accuracy if resolved_accuracy is None else resolved_accuracy,
    )


def convert_length(
    value: Decimal,
    source: Units,
    target: Units,
    *,
    owner: str,
    field: str,
    quantization: QuantizationPolicy | None = None,
) -> LengthConversion:
    """Convert one typed length exactly, requiring evidence before grid loss.

    This helper deliberately has no default rounding mode. Callers may pass a
    policy only for an owner and field whose native conversion was characterized.
    """
    observed = number(value)
    if abs(observed.adjusted()) > 100:
        raise PlainEDAError("INVALID_NUMBER", "A finite, bounded decimal is required.")
    if not owner.strip() or not field.strip():
        raise PlainEDAError("INVALID_LENGTH_OWNER", "A length needs an owner and field.")

    observed_mm = Fraction(observed) * Fraction(source.millimeters)
    target_tick_mm = Fraction(target.quantum) * Fraction(target.millimeters)
    ticks = observed_mm / target_tick_mm
    did_quantize = ticks.denominator != 1
    if not did_quantize:
        emitted_ticks = ticks.numerator
    elif quantization is None:
        raise PlainEDAError(
            "UNCHARACTERIZED_QUANTIZATION",
            "The target grid cannot represent this native length exactly and this owner route "
            "has no characterized quantization policy.",
            f"{owner}.{field}",
            "Characterize this native owner after save and independent reopen before converting.",
        )
    else:
        emitted_ticks = _round_fraction(ticks, quantization.rounding)

    emitted = decimal_from_fraction(Fraction(emitted_ticks) * Fraction(target.quantum))
    emitted_mm = Fraction(emitted) * Fraction(target.millimeters)
    return LengthConversion(
        owner,
        field,
        observed,
        source,
        emitted,
        target,
        decimal_from_fraction(abs(observed_mm - emitted_mm)),
        count=1,
        quantization_rounding=(
            quantization.rounding if did_quantize and quantization is not None else None
        ),
        quantization_evidence=(
            quantization.evidence if did_quantize and quantization is not None else None
        ),
    )


def _round_fraction(value: Fraction, rounding: str) -> int:
    """Round a rational to an integer without Decimal-context or float effects."""
    numerator, denominator = value.numerator, value.denominator
    floor, remainder = divmod(numerator, denominator)
    if rounding == "ROUND_FLOOR":
        return floor
    if rounding == "ROUND_CEILING":
        return floor + (remainder != 0)
    if rounding == "ROUND_DOWN":
        return floor if numerator >= 0 or remainder == 0 else floor + 1
    if rounding == "ROUND_UP":
        return floor + 1 if numerator >= 0 and remainder else floor

    sign = -1 if numerator < 0 else 1
    magnitude, residual = divmod(abs(numerator), denominator)
    doubled = residual * 2
    if doubled > denominator or (
        doubled == denominator
        and (rounding == "ROUND_HALF_UP" or (rounding == "ROUND_HALF_EVEN" and magnitude % 2))
    ):
        magnitude += 1
    return sign * magnitude


def decimal_from_fraction(value: Fraction) -> Decimal:
    """Build an exact Decimal when the fraction has a terminating decimal form."""
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise PlainEDAError("NON_TERMINATING_DECIMAL", "A physical unit value is not decimal.")
    scale = max(twos, fives)
    coefficient = abs(value.numerator) * 2 ** (scale - twos) * 5 ** (scale - fives)
    digits = tuple(int(digit) for digit in str(coefficient))
    return Decimal((int(value.numerator < 0), digits, -scale))


@dataclass(frozen=True, order=True)
class EntityId:
    """Distinguish semantic identity from an Allegro database handle."""

    value: str

    def __post_init__(self) -> None:
        # Natural native names are used as semantic keys by typed readers
        # (for example, ``net:<native-name>``).  Allegro permits printable
        # punctuation in names, and its configured name limit is 255
        # characters; the longer bound also leaves room for the repository's
        # typed prefixes and relation suffixes without changing path types.
        if (
            len(self.value) > 280
            or not self.value
            or not re.fullmatch(r"[A-Za-z0-9_]", self.value[0])
            or not self.value.isprintable()
        ):
            raise PlainEDAError("INVALID_ID", f"Invalid semantic identity {self.value!r}.")


@dataclass(frozen=True, order=True)
class CanonicalPath:
    """Represent one relative, cross-platform package path."""

    value: str

    def __post_init__(self) -> None:
        path = PurePosixPath(self.value)
        parts = self.value.split("/")
        if (
            not self.value
            or path.is_absolute()
            or any(p in {"", ".", ".."} for p in parts)
            or any(
                not _portable_path_component(p)
                or p.endswith((".", " "))
                or p.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_RESERVED_PATH_STEMS
                for p in parts
            )
        ):
            raise PlainEDAError("INVALID_PATH", f"Invalid canonical path {self.value!r}.")


def _portable_path_component(value: str) -> bool:
    """Check one component against common Windows and POSIX filename limits."""
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return len(encoded) <= 255 and not any(
        ord(char) < 32
        or ord(char) == 127
        or (0xD800 <= ord(char) <= 0xDFFF)
        or char in '\\:*?"<>|'
        for char in value
    )
