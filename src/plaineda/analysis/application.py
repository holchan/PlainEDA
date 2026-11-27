"""Domain-owned source descriptor and offline RC deck planner."""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import NoReturn, cast

from plaineda.analysis.circuit import (
    parse_circuit,
    parse_voltage_vector,
    plan_circuit,
    validate_vectors,
)
from plaineda.analysis.model import (
    CircuitTransientStudy,
    DeckPlan,
    InitialState,
    Quantity,
)
from plaineda.application import Context, Descriptor, Loaded, SourceType
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import CanonicalPath

SCHEMA = "plaineda/analysis/1"
_ROOT_FIELDS = frozenset({"schema", "kind", "circuit", "initial_state", "time", "save"})
_TIME_FIELDS = frozenset({"stop", "maximum_step", "output_step"})
_QUANTITY = re.compile(
    r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"[ ]+(?P<unit>[A-Za-z]+)\Z"
)
_UNIT_DIMENSION = {
    "s": ("time", 0),
    "ms": ("time", -3),
    "us": ("time", -6),
    "ns": ("time", -9),
    "ps": ("time", -12),
    "Hz": ("frequency", 0),
    "kHz": ("frequency", 3),
    "MHz": ("frequency", 6),
    "GHz": ("frequency", 9),
    "V": ("voltage", 0),
    "mV": ("voltage", -3),
    "A": ("current", 0),
    "mA": ("current", -3),
    "uA": ("current", -6),
    "ohm": ("resistance", 0),
    "kohm": ("resistance", 3),
    "degC": ("temperature", 0),
}


def _location(path: Path, field: str) -> str:
    return f"{path}:{field}"


def _fail(code: str, message: str, path: Path, field: str, remedy: str = "") -> NoReturn:
    raise PlainEDAError(code, message, _location(path, field), remedy)


def _fields(document: Table, allowed: frozenset[str], path: Path, prefix: str = "") -> None:
    extra = sorted({key for key, _ in document.entries} - allowed)
    if extra:
        field = f"{prefix}.{extra[0]}" if prefix else extra[0]
        _fail(
            "UNKNOWN_AUTHORED_FIELD",
            f"Unknown authored field {field!r}.",
            path,
            field,
            "Remove the unknown field or use a field from the circuit-transient reference.",
        )


def _required(document: Table, name: str, path: Path, prefix: str = "") -> Value:
    value = document.get(name)
    if value is None:
        field = f"{prefix}.{name}" if prefix else name
        _fail("MISSING_FIELD", f"Required field {field!r} is missing.", path, field)
    return value


def _text(value: Value, path: Path, field: str) -> str:
    if not isinstance(value, str):
        _fail("EXPECTED_TEXT", "Expected authored text.", path, field)
    return value


def _scale_decimal(value: Decimal, exponent: int) -> Decimal:
    sign, digits, source_exponent = value.as_tuple()
    return Decimal((sign, digits, cast(int, source_exponent) + exponent))


def _quantity(value: Value, path: Path, field: str, dimension: str) -> Quantity:
    if not isinstance(value, str):
        _fail(
            "UNIT_REQUIRED",
            "A physical interval needs a decimal literal and an explicit unit token.",
            path,
            field,
            'Write a quantity such as "5 us".',
        )
    if re.fullmatch(r"[+-]?(?:nan|inf(?:inity)?)[ ]+[A-Za-z]+", value, re.IGNORECASE):
        _fail("NONFINITE_QUANTITY", "Study quantities must be finite.", path, field)
    match = _QUANTITY.fullmatch(value)
    if match is None:
        _fail(
            "INVALID_QUANTITY",
            "Use a finite decimal or scientific literal, one ASCII space, and a case-sensitive "
            "unit token.",
            path,
            field,
            'Write a quantity such as "10 ns".',
        )
    unit = match.group("unit")
    selected = _UNIT_DIMENSION.get(unit)
    if selected is None:
        _fail("UNKNOWN_UNIT", f"Unknown unit token {unit!r}.", path, field)
    if selected[0] != dimension:
        _fail(
            "UNIT_DIMENSION_MISMATCH",
            f"Unit {unit!r} does not describe a {dimension} quantity.",
            path,
            field,
        )
    try:
        number = Decimal(match.group("number"))
    except InvalidOperation as exc:
        raise PlainEDAError(
            "INVALID_QUANTITY", "Quantity value is not a decimal literal.", _location(path, field)
        ) from exc
    if not number.is_finite():
        _fail("NONFINITE_QUANTITY", "Study quantities must be finite.", path, field)
    if len(number.as_tuple().digits) > 128 or abs(number.adjusted()) > 100:
        _fail(
            "QUANTITY_OUT_OF_RANGE",
            "Study quantities need a bounded decimal literal.",
            path,
            field,
        )
    normalized = _scale_decimal(number, selected[1])
    return Quantity(value, normalized, "s", match.group("number"), unit)


def _circuit_path(locator: str, path: Path, graph: SourceGraph) -> Path:
    if Path(locator).suffix.casefold() != ".cir":
        _fail(
            "CIRCUIT_ASSET_REQUIRED",
            "The circuit field must name an explicit .cir raw asset.",
            path,
            "circuit",
            "Select a portable relative .cir file owned by this study.",
        )
    try:
        target = graph.locator(locator, path)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, "circuit"),
            diagnostic.remedy or "Use a relative circuit asset locator.",
        ) from error
    if not Path(locator).is_absolute():
        try:
            CanonicalPath(locator)
        except PlainEDAError as error:
            raise PlainEDAError(
                "INVALID_ASSET_PATH",
                "The circuit asset needs a portable relative path.",
                _location(path, "circuit"),
                "Use forward slashes and omit empty, dot, and parent components.",
            ) from error
    return target


def resolve_study(path: Path, graph: SourceGraph) -> CircuitTransientStudy:
    """Resolve a source and its raw circuit asset into one immutable typed study."""
    source = graph.document(path)
    _fields(source, _ROOT_FIELDS, path)
    schema = _text(_required(source, "schema", path), path, "schema")
    if schema != SCHEMA:
        _fail("SOURCE_DOMAIN_MISMATCH", f"Expected {SCHEMA!r}.", path, "schema")
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "circuit-transient":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND",
            f"Analysis kind {kind!r} is not supported by this source slice.",
            path,
            "kind",
            "Use the supported circuit-transient kind.",
        )

    locator = _text(_required(source, "circuit", path), path, "circuit")
    circuit_path = _circuit_path(locator, path, graph)
    graph.record(str(path), str(circuit_path), "asset")
    try:
        raw_circuit = graph.read_bytes(circuit_path)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, f"circuit -> {locator}"),
            diagnostic.remedy or "Restore the declared circuit asset beside the study.",
        ) from error
    parsed_circuit = parse_circuit(raw_circuit, circuit_path)

    initial_state_text = _text(_required(source, "initial_state", path), path, "initial_state")
    initial_state = cast(InitialState, initial_state_text)
    if initial_state not in {"device-initial-conditions", "equilibrium"}:
        _fail(
            "INITIAL_STATE_UNSUPPORTED",
            f"Initial state {initial_state!r} is not supported.",
            path,
            "initial_state",
            "Choose device-initial-conditions or equilibrium.",
        )
    time = table(_required(source, "time", path), _location(path, "time"))
    _fields(time, _TIME_FIELDS, path, "time")
    stop = _quantity(_required(time, "stop", path, "time"), path, "time.stop", "time")
    maximum_step = _quantity(
        _required(time, "maximum_step", path, "time"), path, "time.maximum_step", "time"
    )
    output_step = _quantity(
        _required(time, "output_step", path, "time"), path, "time.output_step", "time"
    )
    for field, quantity in (
        ("time.stop", stop),
        ("time.maximum_step", maximum_step),
        ("time.output_step", output_step),
    ):
        if quantity.value <= 0:
            _fail("INTERVAL_NOT_POSITIVE", "Time intervals must be positive.", path, field)
    if maximum_step.value > stop.value:
        _fail(
            "INTERVAL_EXCEEDS_STOP",
            "The maximum integration step cannot exceed the stop time.",
            path,
            "time.maximum_step",
        )
    if output_step.value > stop.value:
        _fail(
            "INTERVAL_EXCEEDS_STOP",
            "The output interval cannot exceed the stop time.",
            path,
            "time.output_step",
        )

    save_rows = sequence(_required(source, "save", path), _location(path, "save"))
    if not save_rows:
        _fail(
            "SAVE_VECTOR_REQUIRED",
            "At least one signed voltage vector is required.",
            path,
            "save",
        )
    vectors = tuple(
        parse_voltage_vector(_text(row, path, f"save[{index}]"), path, index)
        for index, row in enumerate(save_rows)
    )
    validate_vectors(vectors, frozenset({"0", parsed_circuit.observed_node}), path)
    return CircuitTransientStudy(
        path.resolve(),
        circuit_path.resolve(),
        locator,
        source,
        initial_state,
        stop,
        maximum_step,
        output_step,
        vectors,
        parsed_circuit,
        raw_circuit,
    )


def _quantity_document(quantity: Quantity) -> Table:
    return table(freeze({"value": quantity.value, "unit": quantity.unit}))


def _semantic(study: CircuitTransientStudy) -> Table:
    circuit = study.circuit
    resistor_nodes = tuple(sorted((circuit.resistor.positive, circuit.resistor.negative)))
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "circuit-transient",
                "initial_state": study.initial_state,
                "time": {
                    "stop": _quantity_document(study.stop),
                    "maximum_step": _quantity_document(study.maximum_step),
                    "output_step": _quantity_document(study.output_step),
                },
                "save": tuple(
                    {"positive": item.positive, "negative": item.negative} for item in study.save
                ),
                "circuit": {
                    "nodes": tuple(sorted({"0", circuit.observed_node})),
                    "observed_node": circuit.observed_node,
                    "resistor": {
                        "name": circuit.resistor.name.casefold(),
                        "terminals": resistor_nodes,
                        "resistance": {"value": circuit.resistor.resistance.value, "unit": "ohm"},
                    },
                    "capacitor": {
                        "name": circuit.capacitor.name.casefold(),
                        "terminals": (circuit.capacitor.positive, circuit.capacitor.negative),
                        "capacitance": {"value": circuit.capacitor.capacitance.value, "unit": "F"},
                        "initial_voltage": {
                            "value": circuit.capacitor.initial_voltage.value,
                            "unit": "V",
                        },
                    },
                },
            }
        )
    )


def _inspection(study: CircuitTransientStudy) -> Table:
    circuit = study.circuit
    issue = table(
        freeze(
            {
                "code": "NATIVE_EXECUTION_UNQUALIFIED",
                "message": "No native transient execution profile has been qualified for "
                "this source slice.",
                "location": f"{study.path}:kind",
                "remedy": "Use source inspection and deck planning offline; qualify a named "
                "backend and version before execution is exposed.",
            }
        )
    )
    circuit_view = {
        "title": circuit.title,
        "observed_node": circuit.observed_node,
        "ground": "0",
        "resistor": {
            "name": circuit.resistor.name,
            "terminals": (circuit.resistor.positive, circuit.resistor.negative),
            "resistance": {"value": circuit.resistor.resistance.value, "unit": "ohm"},
            "authored_value": circuit.resistor.resistance.authored,
        },
        "capacitor": {
            "name": circuit.capacitor.name,
            "positive": circuit.capacitor.positive,
            "negative": circuit.capacitor.negative,
            "capacitance": {"value": circuit.capacitor.capacitance.value, "unit": "F"},
            "initial_voltage": {"value": circuit.capacitor.initial_voltage.value, "unit": "V"},
            "authored_capacitance": circuit.capacitor.capacitance.authored,
            "authored_initial_voltage": circuit.capacitor.initial_voltage.authored,
        },
    }
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "circuit-transient",
                "circuit": study.circuit_locator,
                "initial_state": study.initial_state,
                "save": tuple(item.authored for item in study.save),
                "time": {
                    "stop": _quantity_document(study.stop),
                    "maximum_step": _quantity_document(study.maximum_step),
                    "output_step": _quantity_document(study.output_step),
                },
                "circuit_semantics": circuit_view,
                "readiness": {"status": "blocked", "issues": (issue,)},
            }
        )
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    """Adapt one validated typed study to the existing shared application surface."""
    _ = context
    study = resolve_study(path, graph)
    return Loaded(
        "analysis",
        study.document,
        _semantic(study),
        graph.snapshot(),
        inspection=_inspection(study),
    )


def plan_deck(study: CircuitTransientStudy) -> DeckPlan:
    """Return the effective study directives and staged bytes without side effects."""
    options = ".OPTIONS NUMDGT=8"
    skip = " SKIPBP" if study.initial_state == "device-initial-conditions" else ""
    transient = (
        f".TRAN {study.output_step.spice_literal} {study.stop.spice_literal} "
        f"0 {study.maximum_step.spice_literal}{skip}"
    )
    directives = (options, transient, *(f".PRINT TRAN {item.authored}" for item in study.save))
    return DeckPlan(
        directives,
        plan_circuit(study.circuit, study.raw_circuit, directives=directives),
    )


def summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    document = value.display
    circuit = table(document.require("circuit_semantics"))
    resistor = table(circuit.require("resistor"))
    capacitor = table(circuit.require("capacitor"))
    readiness = table(document.require("readiness"))
    return (
        ("Kind", "circuit-transient"),
        ("Circuit", str(document.require("circuit"))),
        ("Resistor", f"{resistor.require('name')} = {resistor.require('resistance')}"),
        ("Capacitor", f"{capacitor.require('name')} = {capacitor.require('capacitance')}"),
        ("Native execution", str(readiness.require("status"))),
    )


def descriptors() -> tuple[Descriptor, ...]:
    from plaineda.analysis.reference import provide

    return (
        Descriptor(
            "analysis",
            "analysis",
            (SourceType(SCHEMA),),
            load,
            summary=summary,
            reference=provide,
        ),
    )
