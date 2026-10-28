"""Characterized design properties whose semantic owner is a typed parameter field."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.dynamic_shape_parameters import record
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.property_values import decode

NAMES = frozenset({"SHAPE_SQUARECORNERS", "DYN_SHAPE_IGNORE_PAD_SUPPRESS"})


def verify(
    name: str, raw: NativeValue, dictionary: Fields, observed: Observation, units: Units
) -> None:
    """Check the backing value against live parameters before removing a duplicate owner."""
    classes = (
        ("designs", "layouts", "shapes")
        if name == "SHAPE_SQUARECORNERS"
        else ("designs", "layouts")
    )
    if (
        name not in NAMES
        or dictionary.get("dataType") != "INTEGER"
        or dictionary.get("readOnly") is not True
        or dictionary.get("write") is not None
        or dictionary.get("units") is not None
        or dictionary.get("range") != (None, None)
        or dictionary.get("objects") != classes
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_PROPERTY_UNCLASSIFIED", "Backing property dictionary differs.", name
        )
    fields = record(observed)
    if name == "SHAPE_SQUARECORNERS":
        value = fields.get("padVoidCornerStyle")
        if value not in {"Round", "Square"}:
            raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Unknown pad corner mode.", name)
        expected = 1 if value == "Square" else 0
    else:
        value = fields.get("voidSuppressedPads")
        if value is not True and value is not None:
            raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Invalid suppression flag.", name)
        expected = 1 if value is True else 0
    if decode(raw, "INTEGER", units) != expected:
        raise PlainEDAError(
            "NATIVE_PARAMETER_PROPERTY_MISMATCH",
            "Backing property conflicts with its parameter.",
            name,
        )
