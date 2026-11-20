"""Public parameter setters and independent live decoding of editing controls."""

from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.contacts import PadContext, Padstack
from plaineda.footprint.parameters import Display, Settings, Smoothing
from plaineda.native.allegro import fillet_parameters, grids, layer_state, test_preparation
from plaineda.native.allegro.contacts import DEFAULT_CONTEXT, coordinate, numeric
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.skill import string

CORNERS = {"DEG45": "deg45", "DEG90": "deg90", "ARC": "arc", "ANY": "any"}
ENTRIES = {"RECTANGULAR": "rectangular", "ALL": "all", "NONE": "none"}


def plan(
    settings: Settings,
    units: Units,
    padstacks: tuple[Padstack, ...] = (),
    context: PadContext = DEFAULT_CONTEXT,
) -> list[str]:
    if settings.display.highlight_color is not None:
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE", "Highlight color needs its palette route."
        )
    lines: list[str] = []
    display = settings.display
    if display.active_layer or display.alternate_layer:
        lines.extend(
            [
                '(setq pedaParameter (axlGetParam "paramDisplay"))',
                '(unless pedaParameter (error "DISPLAY_PARAMETER_MISSING"))',
            ]
        )
        for field, value in (
            ("activeLayer", display.active_layer),
            ("altLayer", display.alternate_layer),
        ):
            if value:
                lines.append(f"pedaParameter->{field} = {string(value)}")
        lines.append(
            '(unless (axlSetParam pedaParameter) (error "DISPLAY_PARAMETER_WRITE_FAILED"))'
        )
    if settings.smoothing is not None:
        smoothing = settings.smoothing
        if smoothing.corner not in CORNERS or smoothing.fixed_pad_entry not in ENTRIES:
            raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Unknown smoothing option.")
        length = smoothing.minimum_pad_entry_length
        values = (
            ("cornerType", "'" + CORNERS[smoothing.corner]),
            ("restrictedPadEntry", "'" + ENTRIES[smoothing.fixed_pad_entry]),
            ("maxIterations", str(smoothing.iterations)),
            ("minPadEntryLength", coordinate(length, units) if length is not None else "-1.0"),
            ("allowElectricalDRCs", "t" if smoothing.allow_electrical_drcs else "nil"),
        )
        lines.extend(
            [
                '(setq pedaParameter (axlGetParam "customSmooth"))',
                '(unless pedaParameter (error "SMOOTHING_PARAMETER_MISSING"))',
                *(f"pedaParameter->{field} = {value}" for field, value in values),
                '(unless (axlSetParam pedaParameter) (error "SMOOTHING_PARAMETER_WRITE_FAILED"))',
            ]
        )
    return [
        *lines,
        *layer_state.plan(settings.display),
        *fillet_parameters.plan(settings.fillets, units),
        *grids.plan(settings.grids, units),
        *test_preparation.plan(settings.test_preparation, units, padstacks, context),
    ]


def _record(observed: Observation, name: str, expected: set[str]) -> Fields:
    fields = dict(observed.parameters).get(name)
    if (
        fields is None
        or {key for key, _ in fields.entries} != expected
        or fields.get("objType") != name
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_UNCLASSIFIED", "Missing or unknown parameter fields.", name
        )
    return fields


def read(
    observed: Observation,
    units: Units,
    *,
    layer_presence: layer_state.Presence = (),
    palette_present: bool = False,
) -> Settings:
    display = _record(observed, "paramDisplay", {"objType", "activeLayer", "altLayer"})
    active, alternate = display.get("activeLayer"), display.get("altLayer")
    if not isinstance(active, str) or not isinstance(alternate, str):
        raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Layer controls must be strings.")
    fields = _record(
        observed,
        "customSmooth",
        {
            "objType",
            "cornerType",
            "restrictedPadEntry",
            "maxIterations",
            "minPadEntryLength",
            "allowElectricalDRCs",
        },
    )
    corner, entry, iterations, allow_drcs = (
        fields.get("cornerType"),
        fields.get("restrictedPadEntry"),
        fields.get("maxIterations"),
        fields.get("allowElectricalDRCs"),
    )
    if (
        not isinstance(corner, str)
        or corner not in CORNERS.values()
        or not isinstance(entry, str)
        or entry not in ENTRIES.values()
        or type(iterations) is not int
        or iterations < 1
        or (allow_drcs is not True and allow_drcs is not None)
    ):
        raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Invalid smoothing controls.")
    length = numeric(fields.get("minPadEntryLength"), units)
    smoothing = Smoothing(
        next(key for key, value in CORNERS.items() if value == corner),
        next(key for key, value in ENTRIES.items() if value == entry),
        iterations,
        length if length >= Decimal(0) else None,
        allow_drcs is True,
    )
    appearance = layer_state.read(
        observed, presence=layer_presence, palette_present=palette_present
    )
    result = Settings(
        Display(active, alternate, layers=appearance.layers, palette=appearance.palette), smoothing
    )
    Settings.read(result.document())
    return result


def verify(
    settings: Settings, observed: Observation, units: Units, padstacks: tuple[Padstack, ...] = ()
) -> None:
    if (
        "layer_palette" in dict(observed.inventory)
        or settings.display.layers
        or (settings.display.palette is not None)
    ):
        layer_state.verify(settings.display, observed)
    if settings == Settings():
        return
    live = read(observed, units)
    display = settings.display
    if (display.active_layer and display.active_layer != live.display.active_layer) or (
        display.alternate_layer and display.alternate_layer != live.display.alternate_layer
    ):
        raise PlainEDAError("NATIVE_PARAMETER_MISMATCH", "Persisted layer controls differ.")
    if settings.smoothing is not None and settings.smoothing != live.smoothing:
        raise PlainEDAError("NATIVE_PARAMETER_MISMATCH", "Persisted smoothing controls differ.")
    fillet_parameters.verify(settings.fillets, observed, units)
    grids.verify(settings.grids, observed, units)
    test_preparation.verify(settings.test_preparation, observed, units, padstacks)
