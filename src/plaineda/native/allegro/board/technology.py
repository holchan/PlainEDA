"""Live Board layer values compared against a freshly observed native bootstrap."""

from dataclasses import replace
from decimal import Decimal

from plaineda.board import model as m
from plaineda.board.comparison import technology_state
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, decimal_text
from plaineda.native.allegro import technology as physical
from plaineda.native.allegro.board import stackups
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
FUNCTIONS = ("axlXSectionGet", "axlXSectionSet", "axlXSectionModify")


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


def validate(technology: m.BoardTechnology, *, geometry: bool) -> None:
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
    if (
        {layer.name for layer in technology.effective_layers} != primary_layers
        or replace(technology, layers=(), stackups=(), zones=()) != m.BoardTechnology()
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


def plan(technology: m.BoardTechnology, *, geometry: bool) -> tuple[str, ...]:
    validate(technology, geometry=geometry)
    if not any(values(layer) for layer in technology.layers):
        return ()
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
    return technology_state(layers(observed), layers(bootstrap))
