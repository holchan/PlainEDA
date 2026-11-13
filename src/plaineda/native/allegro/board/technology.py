"""Live Board layer values compared against a freshly observed native bootstrap."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from math import isqrt

from plaineda.board import model as m
from plaineda.board.comparison import technology_state
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units, decimal_text, number
from plaineda.native.allegro import technology as physical
from plaineda.native.allegro.board import stackups
from plaineda.native.allegro.contacts import numeric
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.skill import literal, string
from plaineda.native.allegro.source_reader import read_units

NATIVE_FIELDS = {
    "thickness": "thickness",
    "width": "width",
    "conductivity": "conductivity",
    "si_ignore": "siIgnore",
    "etch_factor": "etchFactor",
}
FUNCTIONS = (
    "axlXSectionGet",
    "axlXSectionSet",
    "axlXSectionModify",
    "axlGetParam",
    "axlSetParam",
)


def invalid(message: str) -> PlainEDAError:
    return PlainEDAError("BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED", message, "technology")


def values(layer: m.Layer) -> tuple[tuple[str, Decimal | bool], ...]:
    rows = (
        ("thickness", layer.thickness),
        ("width", layer.width),
        ("conductivity", layer.conductivity),
        ("si_ignore", layer.si_ignore),
        ("etch_factor", layer.etch_factor),
    )
    return tuple((name, value) for name, value in rows if value is not None)


def _native_value(name: str, value: Decimal | bool) -> str:
    if name == "conductivity":
        if not isinstance(value, Decimal):
            raise invalid("Layer conductivity must be an exact decimal value.")
        return literal(f"{decimal_text(value)} mho/cm")
    return literal(value)


def area_suppress_length(area: Decimal, units: Units) -> Decimal:
    """Map square source units to the exact native areaSuppress length.

    Allegro squares this native length. Do not approximate irrational roots or
    round a root that falls between the selected Board's native grid points.
    """
    area = number(area)
    ratio = Fraction(area)
    numerator_root = isqrt(ratio.numerator)
    denominator_root = isqrt(ratio.denominator)
    if (
        numerator_root * numerator_root != ratio.numerator
        or denominator_root * denominator_root != ratio.denominator
    ):
        raise PlainEDAError(
            "BOARD_AREA_SUPPRESS_UNREPRESENTABLE",
            "minimum_island_area must have an exact rational square root for Allegro's "
            "length-valued areaSuppress parameter.",
            "technology.shape_static.minimum_island_area",
        )
    root = Fraction(numerator_root, denominator_root)
    native_steps = root / Fraction(units.quantum)
    if native_steps.denominator != 1:
        raise PlainEDAError(
            "BOARD_AREA_SUPPRESS_UNREPRESENTABLE",
            "The exact square root of minimum_island_area is outside the selected native "
            "design grid.",
            "technology.shape_static.minimum_island_area",
        )
    return Decimal(native_steps.numerator) * units.quantum


def area_suppress(observed: Observation, units: Units) -> Decimal:
    """Read the static owner value as a native length on the selected grid."""
    record = dict(observed.parameters).get("shapeStatic")
    if record is None or record.get("objType") != "shapeStatic":
        raise invalid("Missing or unclassified shapeStatic parameter owner.")
    try:
        return numeric(record.get("areaSuppress"), units)
    except PlainEDAError as exc:
        raise invalid(
            "The native shapeStatic.areaSuppress value is unavailable or unclassified."
        ) from exc


def validate(
    technology: m.BoardTechnology,
    *,
    geometry: bool,
    units: Units | None = None,
) -> None:
    stackups.validate(technology)
    primary = next(stack for stack in technology.effective_stackups if stack.name == "PRIMARY")
    primary_layers = set(primary.layers)
    if any(
        layer.function not in {m.LayerFunction.SIGNAL, m.LayerFunction.PLANE}
        for layer in technology.effective_layers
    ):
        raise invalid("Only signal and plane conductors are characterized in the primary stackup.")
    outer_functions = {layer.name: layer.function for layer in technology.effective_layers}
    if any(
        outer_functions.get(name) is not m.LayerFunction.SIGNAL for name in ("TOP", "BOTTOM")
    ):
        raise invalid("TOP and BOTTOM must remain signal conductors in this profile.")
    if any(
        layer.conductivity is not None
        and layer.conductivity != layer.conductivity.to_integral_value()
        for layer in technology.layers
    ):
        raise PlainEDAError(
            "BOARD_NATIVE_CONDUCTIVITY_PRECISION",
            "Allegro XSection conductivity persists whole mho/cm values; fractional values "
            "are not supported by this profile.",
            "technology.layers.conductivity",
        )
    if any(
        layer.etch_factor is not None
        and (
            layer.etch_factor != layer.etch_factor.to_integral_value()
            or not (
                Decimal(45) <= layer.etch_factor <= Decimal(135)
                or Decimal(225) <= layer.etch_factor <= Decimal(315)
            )
        )
        for layer in technology.layers
    ):
        raise PlainEDAError(
            "BOARD_NATIVE_ETCH_FACTOR",
            "Allegro TOP/BOTTOM etch factors require an integer degree value from 45 to 135 "
            "or from 225 to 315.",
            "technology.layers.etch_factor",
        )
    static_policy = technology.shape_static
    if static_policy is not None and (
        static_policy.minimum_island_area is None
        or static_policy
        != m.ShapePolicy(minimum_island_area=static_policy.minimum_island_area)
    ):
        raise invalid(
            "Only technology.shape_static.minimum_island_area is characterized; dynamic and "
            "other shape-policy fields remain unsupported."
        )
    if static_policy is not None:
        area = static_policy.minimum_island_area
        if area is None:
            raise invalid(
                "technology.shape_static.minimum_island_area is required for this profile."
            )
        if units is None:
            raise invalid("Board design units are required for minimum_island_area.")
        area_suppress_length(area, units)
    if (
        {layer.name for layer in technology.effective_layers} != primary_layers
        or replace(technology, layers=(), stackups=(), zones=(), shape_static=None)
        != m.BoardTechnology()
        or any(
            (
                layer.name not in {"TOP", "BOTTOM"}
                and replace(layer, function=m.LayerFunction.SIGNAL) != m.Layer(layer.name)
            )
            or replace(
                    layer,
                    function=m.LayerFunction.SIGNAL,
                    thickness=None,
                    width=None,
                    conductivity=None,
                    si_ignore=None,
                    etch_factor=None,
                )
                != m.Layer(layer.name)
            for layer in technology.layers
        )
    ):
        raise invalid(
            "Only TOP/BOTTOM and up to four named internal signal/plane conductors are "
            "characterized; "
            "layer overrides remain limited to the currently supported native fields."
        )


def plan(
    technology: m.BoardTechnology,
    *,
    geometry: bool,
    units: Units | None = None,
) -> tuple[str, ...]:
    validate(technology, geometry=geometry, units=units)
    lines: list[str] = []
    for layer in technology.layers:
        explicit = values(layer)
        if not explicit:
            continue
        lines.extend(
            (
                "(setq pedaPhysicalLayer nil)",
                "(foreach pedaCandidate (axlXSectionGet nil 'all)",
                f" (when (equal pedaCandidate->name {string(layer.name)}) "
                "(setq pedaPhysicalLayer pedaCandidate)))",
                '(unless pedaPhysicalLayer (error "BOARD_PHYSICAL_LAYER_MISSING"))',
                "(unless (axlXSectionSet pedaPhysicalLayer (axlXSectionModify "
                + " ".join(
                    f"?{NATIVE_FIELDS[name]} {_native_value(name, value)}"
                    for name, value in explicit
                )
                + ')) (error "BOARD_PHYSICAL_LAYER_FAILED"))',
            )
        )
    if technology.shape_static is not None:
        area = technology.shape_static.minimum_island_area
        if area is None or units is None:
            raise invalid(
                "Board design units and minimum_island_area are required for this profile."
            )
        length = area_suppress_length(area, units)
        encoded = decimal_text(length)
        if "." not in encoded:
            encoded += ".0"
        lines.extend(
            (
                '(setq pedaStaticShapeParam (axlGetParam "shapeStatic"))',
                '(unless pedaStaticShapeParam (error "STATIC_SHAPE_PARAMETER_MISSING"))',
                f"(unless (equal pedaStaticShapeParam->areaSuppress {encoded})",
                f" pedaStaticShapeParam->areaSuppress = {encoded}",
                " (unless (axlSetParam pedaStaticShapeParam)",
                '  (error "STATIC_SHAPE_PARAMETER_WRITE_FAILED")))',
            )
        )
    return tuple(lines)


def layers(observed: Observation) -> m.BoardTechnology:
    """Acquire supported live layer values; the residual audit retains all other fields."""
    units = read_units(observed)
    primary = next(
        stack
        for stack in stackups.read(observed, units).effective_stackups
        if stack.name == "PRIMARY"
    )
    actual = physical.read(observed, units, EntityId("board-native-technology"))
    conductor_names = tuple(
        layer.name
        for layer in actual.stackup
        if layer.kind in {"CONDUCTOR", "PLANE"} and layer.name in primary.layers
    )
    if conductor_names != primary.layers:
        raise invalid("The native PRIMARY conductor inventory differs from its ordered stackup.")
    selected_layers: list[m.Layer] = []
    for layer in actual.stackup:
        if layer.name not in primary.layers or layer.kind not in {"CONDUCTOR", "PLANE"}:
            continue
        function = (
            m.LayerFunction.PLANE if layer.kind == "PLANE" else m.LayerFunction.SIGNAL
        )
        if layer.name in {"TOP", "BOTTOM"}:
            selected_layers.append(
                m.Layer(
                    layer.name,
                    function=function,
                    thickness=layer.thickness,
                    width=layer.typical_width,
                    conductivity=layer.conductivity,
                    si_ignore=layer.ignore_in_analysis,
                    etch_factor=(
                        Decimal(layer.etch_angle) if layer.etch_angle is not None else None
                    ),
                )
            )
        else:
            selected_layers.append(m.Layer(layer.name, function=function))
    selected = tuple(selected_layers)
    if tuple(layer.name for layer in selected) != primary.layers:
        raise invalid("Native conductor acquisition is incomplete or out of stackup order.")
    return m.BoardTechnology(layers=selected)


def read(observed: Observation, bootstrap: Observation) -> m.BoardTechnology:
    """One snapshot decoder regardless of who created the native Board."""
    if read_units(bootstrap) != read_units(observed):
        raise invalid("Bootstrap units differ from the observed Board.")
    selected = technology_state(layers(observed), layers(bootstrap))
    actual_suppress = area_suppress(observed, read_units(observed))
    default_suppress = area_suppress(bootstrap, read_units(bootstrap))
    if actual_suppress == default_suppress:
        return selected
    return replace(
        selected,
        shape_static=m.ShapePolicy(minimum_island_area=actual_suppress * actual_suppress),
    )
