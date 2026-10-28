"""Typed dynamic-shape defaults, with a complete live field census and reopen gate."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, table
from plaineda.core.values import Units
from plaineda.footprint.shape_parameters import DynamicShapes
from plaineda.native.allegro.contacts import coordinate, native_point, numeric, point
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.shape_parameters import CHOICES, choice
from plaineda.native.allegro.skill import string

ANGLE_UNITS = Units("mm", 3)
DYNAMIC_FIELDS = (
    ("artwork_format", "text", "artwork"),
    ("minimum_aperture", "number", "minAperture"),
    ("suppress_below_length", "number", "areaSuppress"),
    ("combine_pin_voids_distance", "number", "inlinePinVoid"),
    ("acute_corners", "text", "acuteAngleTrim"),
    ("delete_antenna_shapes", "bool", "deleteAntennaShapes"),
    ("delete_isolated_shapes", "bool", "deleteIsolatedShapes"),
    ("combine_return_path_voids", "bool", "diffpair"),
    ("fill_style", "text", "fillStyle"),
    ("pad_void_corners", "text", "padVoidCornerStyle"),
    ("void_suppressed_pads", "bool", "voidSuppressedPads"),
    ("line_extra_clearance", "number", "lineOversize"),
    ("text_extra_clearance", "number", "textOversize"),
    ("shape_extra_clearance", "number", "shapeOversize"),
    ("hatch.border_width", "number", "xHatchBorderWidth"),
    ("hatch.line_width_1", "number", "xHatchLineWidth1"),
    ("hatch.line_spacing_1", "number", "xHatchLineSpacing1"),
    ("hatch.line_angle_1", "angle", "xHatchLineAngle1"),
    ("hatch.line_width_2", "number", "xHatchLineWidth2"),
    ("hatch.line_spacing_2", "number", "xHatchLineSpacing2"),
    ("hatch.line_angle_2", "angle", "xHatchLineAngle2"),
    ("hatch.origin", "point", "xHatchOrigin"),
    ("hatch.snap_voids", "bool", "xHatchSnapVoids"),
    *(
        (f"{owner}.{canonical}", kind, prefix + native)
        for owner, prefix in (("pins", "pin"), ("smd", "smd"), ("vias", "via"))
        for canonical, kind, native in (
            ("clearance", "clearance", "ClearanceOther"),
            ("extra_clearance", "number", "Oversize"),
            ("thermal", "text", "ThermalType"),
            ("best_fit", "bool", "BestFit"),
            ("minimum_connections", "int", "MinTherms"),
            ("maximum_connections", "int", "MaxTherms"),
        )
    ),
    ("thermal_width.use_hatch_width", "bool", "thermalWidthUseXHatch"),
    ("thermal_width.use_fixed_width", "bool", "thermalWidthUseFixed"),
    ("thermal_width.fixed_width", "number", "thermalWidthFixed"),
    ("thermal_width.extra_width", "number", "thermalWidthOverSize"),
)
OPTIONS = {
    "artwork_format": {
        value: native
        for value, native in (
            ("GERBER_4X00", "Gerber 4x00"),
            ("GERBER_6X00", "Gerber 6x00"),
            ("GERBER_RS274X", "Gerber RS274X"),
            ("BARCO_DPF", "Barco DPF"),
            ("MDA", "MDA"),
            ("NON_GERBER", "Non-Gerber"),
        )
    },
    "acute_corners": CHOICES["acute_corners"],
    "fill_style": {"SOLID": "Solid", "XHATCH": "XHatch"},
    "pad_void_corners": {"ROUND": "Round", "SQUARE": "Square"},
    **{
        owner + ".thermal": {**CHOICES["pin_thermal"], "NONE": "None"}
        for owner in ("pins", "smd", "vias")
    },
}


def record(observed: Observation) -> Fields:
    value = dict(observed.parameters).get("shapeDynamic")
    if (
        value is None
        or {key for key, _ in value.entries}
        != {"objType", "xHatchFillPartial", *(native for _, _, native in DYNAMIC_FIELDS)}
        or value.get("objType") != "shapeDynamic"
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_UNCLASSIFIED", "Missing or unclassified dynamic-shape fields."
        )
    return value


def _boolean(value: NativeValue, name: str) -> bool:
    if value is not True and value is not None:
        raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Invalid dynamic-shape Boolean.", name)
    return value is True


def leaf(document: Table, path: str) -> Value | None:
    owner, separator, key = path.partition(".")
    return (
        table(document.require(owner)).get(key)
        if separator and document.get(owner) is not None
        else document.get(owner)
        if not separator
        else None
    )


def read(observed: Observation, units: Units) -> DynamicShapes:
    return decode(record(observed), units)


def decode(live: Fields, units: Units, *, sparse: bool = False) -> DynamicShapes:
    """Decode the shared controls, retaining presence in sparse native overrides."""
    result = Table()
    present = {name for name, _ in live.entries}
    for path, kind, native in DYNAMIC_FIELDS:
        if sparse and native not in present:
            continue
        raw = live.get(native)
        if kind == "text":
            decoded = choice(raw, OPTIONS[path], native)
        elif kind in {"number", "angle"}:
            decoded = numeric(raw, ANGLE_UNITS if kind == "angle" else units)
        elif kind == "point":
            origin = native_point(raw, units)
            decoded = table(freeze({"x": origin.x, "y": origin.y}))
        elif kind == "int":
            if type(raw) is not int:
                raise PlainEDAError(
                    "NATIVE_PARAMETER_UNAVAILABLE", "Invalid dynamic thermal count.", native
                )
            decoded = raw
        elif kind == "clearance":
            decoded = "THERMAL_ANTIPAD" if _boolean(raw, native) else "DRC"
        else:
            decoded = _boolean(raw, native)
        owner, separator, key = path.partition(".")
        if separator:
            group = table(result.get(owner, Table()))
            result = result.with_field(owner, group.with_field(key, decoded))
        else:
            result = result.with_field(owner, decoded)
    from plaineda.footprint.parameters import Settings
    from plaineda.footprint.shape_parameters import Shapes

    shaped = Shapes(dynamic=DynamicShapes.read(result))
    Settings.read(Settings(shapes=shaped).document())
    assert shaped.dynamic is not None
    if (
        shaped.dynamic.minimum_aperture is not None
        and shaped.dynamic.minimum_aperture < 3 * units.quantum
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_UNAVAILABLE", "Dynamic shape aperture is below three database units."
        )
    return shaped.dynamic


def encode(path: str, kind: str, value: Value, units: Units) -> str:
    if kind == "text":
        choices = OPTIONS.get(path)
        if not isinstance(value, str) or choices is None or value not in choices:
            raise PlainEDAError(
                "INVALID_SHAPE_OPTION",
                "Choose a supported dynamic shape option.",
                "shapes.dynamic." + path,
                "Consult the source reference for the allowed values.",
            )
        return string(choices[value])
    if kind in {"number", "angle"}:
        from plaineda.core.values import number

        quantity = number(value)
        if path == "minimum_aperture" and quantity < 3 * units.quantum:
            raise PlainEDAError(
                "NATIVE_PARAMETER_UNAVAILABLE",
                "Dynamic shape aperture must be at least three database units.",
            )
        encoded = coordinate(quantity, ANGLE_UNITS if kind == "angle" else units)
        return encoded if "." in encoded else encoded + ".0"
    if kind == "point":
        from plaineda.core.values import number
        from plaineda.footprint.artwork import Point

        origin = table(value)
        return point(Point(number(origin.require("x")), number(origin.require("y"))), units)
    if kind == "int":
        return str(value)
    if kind == "clearance":
        return "t" if value == "THERMAL_ANTIPAD" else "nil"
    return "t" if value else "nil"


def plan(value: DynamicShapes | None, units: Units) -> list[str]:
    if value is None:
        return []
    from plaineda.footprint.parameters import Settings
    from plaineda.footprint.shape_parameters import Shapes

    Settings.read(Settings(shapes=Shapes(dynamic=value)).document())
    source = value.document()
    updates: list[str] = []
    baseline_guards: list[str] = []
    for path, kind, native in DYNAMIC_FIELDS:
        item = leaf(source, path)
        if item is None:
            continue
        if path == "fill_style":
            if item != "SOLID":
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "The dynamic setter ignores this shape control.",
                    path,
                )
            continue
        if path == "thermal_width.use_fixed_width" and item is False:
            baseline_guards.append(
                '(when pedaParameter->thermalWidthUseFixed (error "THERMAL_DRC_BASELINE_REQUIRED"))'
            )
            continue
        if (
            path == "thermal_width.fixed_width"
            and value.thermal_width is not None
            and value.thermal_width.use_fixed_width is False
        ):
            if item != 0:
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "Inactive nonzero fixed thermal width needs a faithful native write route.",
                    path,
                )
            baseline_guards.append(
                "(unless (equal pedaParameter->thermalWidthFixed 0.0) "
                '(error "THERMAL_DRC_BASELINE_REQUIRED"))'
            )
            continue
        if path == "void_suppressed_pads" and item is False:
            baseline_guards.append(
                '(when pedaParameter->voidSuppressedPads (error "SUPPRESSION_BASELINE_REQUIRED"))'
            )
            continue
        encoded = encode(path, kind, item, units)
        updates.extend(
            [
                f"(unless (equal pedaParameter->{native} {encoded})",
                f" pedaParameter->{native} = {encoded}",
                " (setq pedaParameterDirty t))",
            ]
        )
    if not updates and not baseline_guards:
        return []
    # Check the merged native record as sparse source can inherit companion values.
    guard = [
        "(when (or (pedaParameter->xHatchLineWidth1 > pedaParameter->xHatchBorderWidth)",
        "          (pedaParameter->xHatchLineWidth2 > pedaParameter->xHatchBorderWidth))",
        ' (pedaFail "INVALID_SHAPE_HATCH" "shapes.dynamic.hatch"',
        ' "Inherited hatch widths exceed the border width."))',
        "(when (and pedaParameter->deleteAntennaShapes (null pedaParameter->deleteIsolatedShapes))",
        ' (pedaFail "INVALID_SHAPE_DELETION" "shapes.dynamic.delete_antenna_shapes"',
        ' "Antenna deletion requires isolated-shape deletion."))',
    ]
    for owner, prefix in (("pins", "pin"), ("smd", "smd"), ("vias", "via")):
        low, high, style = (
            "pedaParameter->" + prefix + field
            for field in ("MinTherms", "MaxTherms", "ThermalType")
        )
        guard.extend(
            [
                f"(when (or ({low} > {high})",
                f'          ({high} > (if (equal {style} "8 way connect") 8 4)))',
                f' (pedaFail "INVALID_SHAPE_THERMALS" "shapes.dynamic.{owner}"',
                ' "Thermal counts conflict with the inherited connection pattern."))',
            ]
        )
    if value.thermal_width is not None and value.thermal_width.use_fixed_width is False:
        guard.extend(
            [
                "(when pedaParameterDirty",
                ' (pedaFail "NATIVE_CAPABILITY_UNAVAILABLE"',
                ' "shapes.dynamic.thermal_width.use_fixed_width"',
                ' "Allegro cannot preserve DRC thermal-width mode during this write."))',
            ]
        )
    return [
        '(setq pedaParameter (axlGetParam "shapeDynamic"))',
        '(unless pedaParameter (error "DYNAMIC_SHAPE_PARAMETER_MISSING"))',
        "(setq pedaParameterDirty nil)",
        *baseline_guards,
        *updates,
        *guard,
        "(when pedaParameterDirty (unless (axlSetParam pedaParameter)",
        ' (error "DYNAMIC_SHAPE_PARAMETER_WRITE_FAILED")))',
    ]


def verify(value: DynamicShapes | None, observed: Observation, units: Units) -> None:
    if value is None:
        return
    expected, actual = value.document(), read(observed, units).document()
    for path, _, _ in DYNAMIC_FIELDS:
        requested = leaf(expected, path)
        if requested is not None and requested != leaf(actual, path):
            raise PlainEDAError(
                "NATIVE_PARAMETER_MISMATCH", "Persisted dynamic-shape control differs.", path
            )
