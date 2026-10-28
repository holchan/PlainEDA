"""Public static-shape setters and live, independently judged shape preferences."""

from dataclasses import fields

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import Units
from plaineda.footprint.parameters import Settings
from plaineda.footprint.shape_parameters import Shapes, StaticShapes
from plaineda.footprint.technology import Technology
from plaineda.native.allegro.contacts import coordinate, numeric
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.skill import string

STATIC_FIELDS = (
    ("minimum_aperture", "number", "minAperture"),
    ("suppress_below_length", "number", "areaSuppress"),
    ("splitting", "text", "allowSplit"),
    ("combine_pin_voids", "bool", "inlinePinVoid"),
    ("acute_corners", "text", "acuteAngleTrim"),
    ("snap_hatch_voids", "bool", "xHatchSnapVoids"),
    ("pin_clearance", "text", "pinClearanceType"),
    ("pin_default_clearance", "number", "pinDefault"),
    ("pin_thermal", "text", "pinThermalType"),
    ("via_thermal", "text", "viaThermalType"),
    ("line_clearance", "text", "lineClearanceType"),
    ("line_default_clearance", "number", "lineDefault"),
    ("trace_clearance", "text", "cLineClearanceType"),
    ("trace_default_clearance", "number", "cLineDefault"),
    ("text_clearance", "text", "textClearanceType"),
    ("text_default_clearance", "number", "textDefault"),
    ("shape_clearance", "text", "shapeClearanceType"),
    ("shape_default_clearance", "number", "shapeDefault"),
    ("rectangle_clearance", "text", "rectClearanceType"),
    ("rectangle_default_clearance", "number", "rectDefault"),
    ("thermal_connections", "int", "thermalMax"),
    ("thermal_width", "number", "thermalWidth"),
)
CHOICES = {
    "splitting": {"NO": "No", "YES": "Yes", "CONFIRM": "Confirm"},
    "acute_corners": {"ROUND": "Round", "CHAMFERED": "Chamfered", "FULL_ROUND": "Full Round"},
    "pin_clearance": {
        "THERMAL_ANTIPAD": "Thrm/Anti",
        "DRC": "DRC Value",
        "DEFAULT": "Default",
        "NONE": "None",
    },
    "line_clearance": {"DRC": "DRC Value", "DEFAULT": "Default", "NONE": "None"},
    "trace_clearance": {"DRC": "DRC Value", "DEFAULT": "Default", "NONE": "None"},
    "text_clearance": {"DRC": "DRC Value", "DEFAULT": "Default", "NONE": "None"},
    "shape_clearance": {"DRC": "DRC Value", "DEFAULT": "Default", "NONE": "None"},
    "rectangle_clearance": {"DRC": "DRC Value", "DEFAULT": "Default", "NONE": "None"},
    "pin_thermal": {
        "DIAGONAL": "Diagonal",
        "ORTHOGONAL": "Orthogonal",
        "FULL_CONTACT": "Full contact",
        "EIGHT_WAY": "8 way connect",
    },
    "via_thermal": {
        "DIAGONAL": "Diagonal",
        "ORTHOGONAL": "Orthogonal",
        "FULL_CONTACT": "Full contact",
        "EIGHT_WAY": "8 way connect",
    },
}
PARTIAL_FILL = {"OFF": "Off", "LOW": "Low", "MEDIUM": "Medium", "HIGH": "High"}
MODE_MARKERS = {"THERMAL_ANTIPAD": -3, "DRC": -2, "NONE": -1}


def _native_record(observed: Observation) -> Fields:
    record = dict(observed.parameters).get("shapeStatic")
    if (
        record is None
        or {key for key, _ in record.entries}
        != {"objType", "xHatchFillPartial", *(native for _, _, native in STATIC_FIELDS)}
        or record.get("objType") != "shapeStatic"
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_UNCLASSIFIED", "Missing or unclassified static-shape fields."
        )
    return record


def choice(value: NativeValue, choices: dict[str, str], name: str) -> str:
    if isinstance(value, str):
        for canonical, native in choices.items():
            if value == native:
                return canonical
    raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Unknown shape option.", name)


def read(observed: Observation, units: Units) -> Shapes:
    from plaineda.native.allegro import dynamic_shape_parameters, shape_overrides

    record = _native_record(observed)
    values: dict[str, object] = {}
    for canonical, kind, native in STATIC_FIELDS:
        value = record.get(native)
        if kind == "text":
            values[canonical] = choice(value, CHOICES[canonical], native)
        elif kind == "number":
            quantity = numeric(value, units)
            if canonical.endswith("_default_clearance"):
                mode = values[canonical.removesuffix("_default_clearance") + "_clearance"]
                if mode != "DEFAULT":
                    if quantity != MODE_MARKERS[str(mode)] * units.quantum:
                        raise PlainEDAError(
                            "NATIVE_PARAMETER_UNCLASSIFIED",
                            "Clearance mode and native marker disagree.",
                            native,
                        )
                    continue
            values[canonical] = quantity
        elif kind == "int":
            if type(value) is not int:
                raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Invalid thermal count.")
            values[canonical] = value
        else:
            if value is not True and value is not None:
                raise PlainEDAError(
                    "NATIVE_PARAMETER_UNAVAILABLE", "Invalid shape Boolean.", native
                )
            values[canonical] = value is True
    partial = choice(record.get("xHatchFillPartial"), PARTIAL_FILL, "xHatchFillPartial")
    dynamic = dict(observed.parameters).get("shapeDynamic")
    if dynamic is None or dynamic.get("xHatchFillPartial") != record.get("xHatchFillPartial"):
        raise PlainEDAError(
            "NATIVE_PARAMETER_MISMATCH", "Shared hatch-fill control differs between shape families."
        )
    result = Shapes(
        partial,
        StaticShapes.read(table(freeze(values))),
        dynamic_shape_parameters.read(observed, units),
        shape_overrides.read(observed, units),
    )
    Settings.read(Settings(shapes=result).document())
    assert result.static is not None and result.static.minimum_aperture is not None
    if result.static.minimum_aperture < 3 * units.quantum:
        raise PlainEDAError(
            "NATIVE_PARAMETER_UNAVAILABLE", "Minimum shape aperture is below three database units."
        )
    return result


def plan(shapes: Shapes | None, units: Units, technology: Technology | None = None) -> list[str]:
    from plaineda.native.allegro import dynamic_shape_parameters, shape_overrides

    if shapes is None:
        return []
    # Typed source validation precedes native syntax generation.
    Settings.read(Settings(shapes=shapes).document())
    values: list[tuple[str, str]] = []
    if shapes.static is not None:
        if shapes.static.snap_hatch_voids is True:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "Static hatch-void snapping is ignored by this native setter.",
            )
        for canonical, kind, native in STATIC_FIELDS:
            value = getattr(shapes.static, canonical)
            if value is None:
                continue
            if kind == "text":
                encoded = string(CHOICES[canonical][value])
            elif kind == "number":
                if canonical == "minimum_aperture" and value < 3 * units.quantum:
                    raise PlainEDAError(
                        "NATIVE_PARAMETER_UNAVAILABLE",
                        "Minimum shape aperture must be at least three database units.",
                    )
                encoded = coordinate(value, units)
                if "." not in encoded:
                    encoded += ".0"
            elif kind == "int":
                encoded = str(value)
            else:
                encoded = "t" if value else "nil"
            values.append((native, encoded))
    lines = (
        [
            '(setq pedaParameter (axlGetParam "shapeStatic"))',
            '(unless pedaParameter (error "STATIC_SHAPE_PARAMETER_MISSING"))',
            "(setq pedaParameterDirty nil)",
            *(
                line
                for name, value in values
                for line in (
                    f"(unless (equal pedaParameter->{name} {value})",
                    f" pedaParameter->{name} = {value}",
                    " (setq pedaParameterDirty t))",
                )
            ),
            "(when pedaParameterDirty (unless (axlSetParam pedaParameter)",
            ' (error "STATIC_SHAPE_PARAMETER_WRITE_FAILED")))',
        ]
        if values
        else []
    )
    lines.extend(dynamic_shape_parameters.plan(shapes.dynamic, units))
    if shapes.partial_hatch_fill is not None:
        lines.extend(
            [
                '(setq pedaParameter (axlGetParam "shapeDynamic"))',
                '(unless pedaParameter (error "DYNAMIC_SHAPE_PARAMETER_MISSING"))',
                "(unless (equal pedaParameter->xHatchFillPartial "
                + string(PARTIAL_FILL[shapes.partial_hatch_fill])
                + ")",
                *(
                    [
                        '(pedaFail "NATIVE_CAPABILITY_UNAVAILABLE"',
                        ' "shapes.dynamic.thermal_width.use_fixed_width"',
                        ' "Allegro cannot preserve DRC thermal-width mode with this partial fill."',
                        ")",
                    ]
                    if shapes.dynamic is not None
                    and shapes.dynamic.thermal_width is not None
                    and shapes.dynamic.thermal_width.use_fixed_width is False
                    else []
                ),
                " pedaParameter->xHatchFillPartial = "
                + string(PARTIAL_FILL[shapes.partial_hatch_fill]),
                ' (unless (axlSetParam pedaParameter) (error "HATCH_PARAMETER_WRITE_FAILED")))',
            ]
        )
    lines.extend(shape_overrides.plan(shapes.overrides, units, technology or Technology((), ())))
    return lines


def verify(shapes: Shapes | None, observed: Observation, units: Units) -> None:
    from plaineda.native.allegro import dynamic_shape_parameters, shape_overrides

    if shapes is None:
        return
    dynamic_shape_parameters.verify(shapes.dynamic, observed, units)
    shape_overrides.verify(shapes.overrides, observed, units)
    live = read(observed, units)
    if (
        shapes.partial_hatch_fill is not None
        and shapes.partial_hatch_fill != live.partial_hatch_fill
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_MISMATCH", "Persisted shared hatch-fill control differs."
        )
    if shapes.static is not None:
        assert live.static is not None
        for field in fields(shapes.static):
            requested = getattr(shapes.static, field.name)
            if requested is not None and requested != getattr(live.static, field.name):
                raise PlainEDAError(
                    "NATIVE_PARAMETER_MISMATCH",
                    "Persisted static-shape control differs.",
                    field.name,
                )
