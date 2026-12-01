"""Domain-owned analysis source descriptors and offline study planning."""

from decimal import Decimal
from pathlib import Path
from typing import cast

from plaineda.analysis import (
    contacts,
    dc,
    dielectric,
    em_ports,
    network,
    port_geometry,
    power_map,
    rc_response,
    thermal,
)
from plaineda.analysis.circuit import (
    parse_circuit,
    parse_voltage_vector,
    plan_circuit,
    validate_vectors,
)
from plaineda.analysis.contacts import resolve_contacts as resolve_contacts
from plaineda.analysis.deck import recover_deck
from plaineda.analysis.em_ports import EmLumpedPortsStudy
from plaineda.analysis.model import (
    BoardDcDropStudy,
    BoardNetworkStudy,
    CircuitTransientStudy,
    DeckPlan,
    InitialState,
    Study,
    ThermalPowerMapStudy,
)
from plaineda.analysis.quantities import describe_quantity
from plaineda.analysis.quantities import parse_quantity as _quantity
from plaineda.analysis.quantities import quantity_document as _quantity_document
from plaineda.analysis.source import SCHEMA as SCHEMA
from plaineda.analysis.source import fail as _fail
from plaineda.analysis.source import fields as _fields
from plaineda.analysis.source import location as _location
from plaineda.analysis.source import readiness_issue
from plaineda.analysis.source import required as _required
from plaineda.analysis.source import text as _text
from plaineda.application import (
    BuildRequest,
    Context,
    Descriptor,
    ExtractRequest,
    FieldReading,
    Loaded,
    Result,
    SourceType,
)
from plaineda.board import source as board_source
from plaineda.core.comparison import Change
from plaineda.core.composition import field_part, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication

_contact_document = contacts.contact_document
_board_and_nets = contacts.load_board_nets

_RC_ROOT_FIELDS = frozenset({"schema", "kind", "circuit", "initial_state", "time", "save"})
_TIME_FIELDS = frozenset({"stop", "maximum_step", "output_step"})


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
    return target


def _resolve_circuit_study(path: Path, graph: SourceGraph) -> CircuitTransientStudy:
    """Resolve a source and its raw circuit asset into one immutable typed study."""
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _RC_ROOT_FIELDS, path)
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


def _study_location(location: str, source: Table, entry: Path, graph: SourceGraph) -> str:
    """Qualify a selected study field without relocating dependency diagnostics."""
    owner = graph.owner(source, entry)
    prefix = f"{owner}:"
    if not location.startswith(prefix):
        return location
    origin = explain(graph, graph.document(entry), (), entry)[-1]
    field = ".".join((*origin.field, location[len(prefix) :]))
    return f"{origin.source}:{field}"


def resolve_study(path: Path, graph: SourceGraph) -> Study:
    """Dispatch the selected kind while retaining the original entry and graph."""
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    owner = graph.owner(source, path)
    try:
        kind = _text(_required(source, "kind", owner), owner, "kind")
        if kind == "em-lumped-ports":
            return em_ports.resolve(
                path, graph, lambda v, p, f: _quantity(v, p, f, "resistance").value
            )
        if kind == "circuit-transient":
            return _resolve_circuit_study(path, graph)
        if kind == "board-dc-drop":
            return dc.resolve(path, graph)
        if kind == "board-network":
            return network.resolve(path, graph)
        if kind == "thermal-power-map":
            return thermal.resolve(path, graph)
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND",
            f"Analysis kind {kind!r} is not supported by this source slice.",
            owner,
            "kind",
            "Choose circuit-transient, board-dc-drop, board-network, thermal-power-map, or "
            "em-lumped-ports.",
        )
    except PlainEDAError as error:
        if source.get("kind") in {"board-dc-drop", "board-network"}:
            raise
        diagnostic = error.diagnostic
        location = _study_location(diagnostic.location, source, path, graph)
        if location == diagnostic.location:
            raise
        raise PlainEDAError(
            diagnostic.code, diagnostic.message, location, diagnostic.remedy
        ) from error


def _circuit_semantic(study: CircuitTransientStudy) -> Table:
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


def _circuit_inspection(study: CircuitTransientStudy) -> Table:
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
    response = rc_response.natural_response(study)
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
                "natural_response": response,
                "readiness": {"status": "blocked", "issues": (issue,)},
            }
        )
    )


def _semantic(study: Study) -> Table:
    if isinstance(study, EmLumpedPortsStudy):
        return em_ports.semantic(study)
    if isinstance(study, CircuitTransientStudy):
        return _circuit_semantic(study)
    if isinstance(study, ThermalPowerMapStudy):
        return thermal.semantic(study)
    board = board_source.data(study.board)
    logical = table(board.get("logical"))
    pins_by_net = {
        net.name: tuple(sorted(net.pins, key=lambda value: (value.casefold(), value)))
        for net in study.board.logical.nets
    }
    nets = tuple(
        table(net).with_field("pins", pins_by_net[str(table(net).require("name"))])
        for net in sequence(logical.get("nets"), "Nets")
    )
    board = board.with_field("logical", logical.with_field("nets", nets))
    experiment = (
        dc.semantic_experiment(study)
        if isinstance(study, BoardDcDropStudy)
        else network.experiment(study)
    )
    return experiment.with_field("board", board)


def _inspection(study: Study) -> Table:
    if isinstance(study, EmLumpedPortsStudy):
        return em_ports.inspection(study)
    if isinstance(study, CircuitTransientStudy):
        return _circuit_inspection(study)
    if isinstance(study, ThermalPowerMapStudy):
        return thermal.inspection(study)
    issues: list[Table] = []

    def issue(code: str, field: str, message: str, remedy: str) -> None:
        issues.append(readiness_issue(study.path, code, field, message, remedy))

    issue(
        "NATIVE_EXECUTION_UNQUALIFIED",
        "kind",
        "No Board solver profile is qualified.",
        "Inspect the source offline; qualify a backend before execution.",
    )
    issue(
        "RETURN_PATH_UNVERIFIED",
        "board",
        "Physical return continuity is not certified.",
        "Verify conducting geometry, contact layers and return transitions independently.",
    )

    if isinstance(study, BoardDcDropStudy):
        result, study_issues = dc.inspection(study)
    else:
        result, study_issues = network.inspection(study)
    issues.extend(study_issues)
    result = result.with_field("board", study.board_locator).with_field(
        "board_source", str(study.board_path)
    )
    return result.with_field(
        "readiness", table(freeze({"status": "blocked", "issues": tuple(issues)}))
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    """Adapt one validated typed study to the existing shared application surface."""
    _ = context
    root = graph.resolve_table(path)
    if root.get("schema") == power_map.SCHEMA:
        model = power_map.resolve(path, graph)
        facts = power_map.document(model)
        return Loaded("analysis", model.document, facts, graph.snapshot(), inspection=facts)
    if root.get("schema") == port_geometry.SCHEMA:
        geometry = port_geometry.parse(root, graph.owner(root, path))
        facts = port_geometry.document(geometry)
        return Loaded(
            "analysis",
            root,
            facts,
            graph.snapshot(),
            inspection=port_geometry.document(geometry, sort_faces=False),
        )
    if root.get("schema") == dielectric.SCHEMA:
        model = dielectric.load(path.name, path, "", graph)
        facts = dielectric.document(model)
        return Loaded("analysis", model.document, facts, graph.snapshot(), inspection=facts)
    study = resolve_study(path, graph)
    inspection = _inspection(study)
    if isinstance(study, CircuitTransientStudy | EmLumpedPortsStudy | ThermalPowerMapStudy):
        readiness = table(inspection.require("readiness"))
        issues = tuple(
            table(row).with_field(
                "location",
                _study_location(str(table(row).require("location")), study.document, path, graph),
            )
            for row in sequence(readiness.require("issues"))
        )
        inspection = inspection.with_field("readiness", readiness.with_field("issues", issues))
    return Loaded(
        "analysis",
        study.document,
        _semantic(study),
        graph.snapshot(),
        inspection=inspection,
    )


def compare_sources(before: Loaded, after: Loaded) -> tuple[Change, ...] | None:
    """Bind standalone port-geometry differences to each operand's inspection order."""
    if (
        before.document.get("schema") != port_geometry.SCHEMA
        or after.document.get("schema") != port_geometry.SCHEMA
    ):
        return None
    if before.path is None or after.path is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Comparison requires source paths.")
    return port_geometry.compare(
        before.semantic,
        after.semantic,
        before.display,
        after.display,
        before.path,
        after.path,
    )


def plan_deck(study: CircuitTransientStudy) -> DeckPlan:
    """Return the effective study directives and staged bytes without side effects."""
    options = ".OPTIONS NUMDGT=8"
    skip = " SKIPBP" if study.initial_state == "device-initial-conditions" else ""
    transient = (
        f".TRAN {study.output_step.spice_literal} {study.stop.spice_literal} "
        f"0 {study.maximum_step.spice_literal}{skip}"
    )
    directives = (
        options,
        transient,
        *(".PRINT TRAN " + item.authored.strip(" \t") for item in study.save),
    )
    return DeckPlan(
        directives,
        plan_circuit(study.circuit, study.raw_circuit, directives=directives),
    )


def extract(request: ExtractRequest, context: Context) -> Result:
    """Recover a standalone deck without consulting a native runtime."""
    acquisition = context.resolver.source_graph()
    raw = acquisition.read_bytes(request.native)
    snapshot = acquisition.snapshot()
    manifest, circuit = recover_deck(raw, request.native)
    destination = request.destination
    if request.native.resolve().is_relative_to(destination.resolve()):
        raise PlainEDAError("INPUT_OUTPUT_OVERLAP", "The output overlaps the acquisition deck.")
    with Publication(
        destination,
        context.state(destination),
        replace=request.replace,
        inputs=snapshot.publication_inputs,
        input_guard=snapshot.verify_bindings,
        keep_previous=request.keep,
    ) as publication:
        publication.staged.mkdir()
        study_path = publication.staged / "study.toml"
        study_path.write_bytes(manifest)
        (publication.staged / "circuit.cir").write_bytes(circuit)
        graph = Resolver(()).source_graph(portable=True)
        study = _resolve_circuit_study(study_path, graph)
        expected = _circuit_semantic(study)
        plan = plan_deck(study)
        graph.snapshot().verify()

        def verify(staged: Path) -> None:
            independent = Resolver(()).source_graph(portable=True)
            if independent.read_bytes(staged / "study.toml") != manifest:
                raise PlainEDAError(
                    "CANDIDATE_CHANGED", "The staged manifest differs from recovery."
                )
            observed = _resolve_circuit_study(staged / "study.toml", independent)
            if (
                observed.document != study.document
                or observed.raw_circuit != circuit
                or _circuit_semantic(observed) != expected
                or plan_deck(observed) != plan
            ):
                raise PlainEDAError("CANDIDATE_CHANGED", "The staged study differs from recovery.")
            independent.snapshot().verify()

        publication.commit(verify)
    path = destination / "study.toml"
    return Result(path, table(freeze({"path": str(path.resolve()), "verified": True})))


def build(request: BuildRequest, context: Context, loaded: Loaded) -> Result:
    """Publish only a passive circuit-transient deck from the captured source graph."""
    if loaded.document.get("kind") != "circuit-transient":
        raise PlainEDAError("OPERATION_UNSUPPORTED", "Analysis does not support build.", "analysis")
    if request.output is None:
        raise PlainEDAError("DESTINATION_REQUIRED", "Select --output FILE.cir.")
    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Build requires a resolved source closure.")
    loaded.snapshot.verify()
    study = _resolve_circuit_study(loaded.path, loaded.graph)
    snapshot = loaded.graph.snapshot()
    destination = request.output
    if any(item.path.is_relative_to(destination.resolve()) for item in snapshot.inputs):
        raise PlainEDAError("INPUT_OUTPUT_OVERLAP", "The output overlaps a declared source input.")
    plan = plan_deck(study)
    expected = _circuit_semantic(study)
    with Publication(
        destination,
        context.state(destination),
        replace=request.replace,
        inputs=snapshot.publication_inputs,
        input_guard=snapshot.verify_bindings,
    ) as publication:
        publication.staged.write_bytes(plan.deck)

        def verify(staged: Path) -> None:
            raw = staged.read_bytes()
            manifest, circuit = recover_deck(raw, staged)
            observed_root = publication.directory / "observed"
            observed_root.mkdir()
            observed_path = observed_root / "study.toml"
            observed_path.write_bytes(manifest)
            (observed_root / "circuit.cir").write_bytes(circuit)
            independent = Resolver(()).source_graph(portable=True)
            observed = _resolve_circuit_study(observed_path, independent)
            if (
                raw != plan.deck
                or circuit != study.raw_circuit
                or _circuit_semantic(observed) != expected
                or plan_deck(observed).deck != raw
            ):
                raise PlainEDAError("CANDIDATE_CHANGED", "The staged deck differs from its study.")
            independent.snapshot().verify()

        publication.commit(verify)
    return Result(
        destination, table(freeze({"path": str(destination.resolve()), "verified": True}))
    )


def provenance(value: Loaded, path: tuple[str, ...]) -> tuple[Provenance, ...]:
    """Explain derived study fields through their declaring sources and assets."""
    if value.graph is None or value.path is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Explanation requires a source closure.")
    graph, owner = value.graph, value.path
    value.snapshot.verify()
    if value.document.get("schema") == port_geometry.SCHEMA:
        return explain(graph, graph.document(owner), path, owner)
    if value.document.get("schema") == dielectric.SCHEMA:
        return dielectric.provenance(graph, owner, value.display, path)
    if value.document.get("schema") == power_map.SCHEMA:
        return power_map.provenance(graph, owner, value.display, path)
    study = resolve_study(owner, graph)
    if isinstance(study, CircuitTransientStudy) and path[:1] == ("circuit_semantics",):
        origins = explain(graph, graph.document(owner), ("circuit",), owner)
        circuit = study.circuit
        components = (
            (
                "resistor",
                circuit.resistor.name,
                circuit.resistor_line,
                {
                    "name": ("name",),
                    "terminals": ("positive", "negative"),
                    "resistance": ("value",),
                    "authored_value": ("value",),
                },
            ),
            (
                "capacitor",
                circuit.capacitor.name,
                circuit.capacitor_line,
                {
                    "name": ("name",),
                    "positive": ("positive",),
                    "negative": ("negative",),
                    "capacitance": ("value",),
                    "authored_capacitance": ("value",),
                    "initial_voltage": ("IC",),
                    "authored_initial_voltage": ("IC",),
                },
            ),
        )
        for component, name, line, operands in components:
            if len(path) > 1 and path[1] != component:
                continue
            selected = (
                operands.get(path[2], ())
                if len(path) > 2
                else tuple(dict.fromkeys(operand for row in operands.values() for operand in row))
            )
            origins += tuple(
                Provenance("asset", str(study.circuit_path), (name, operand), line=line)
                for operand in selected
            )
        graph.snapshot().verify()
        return origins
    if isinstance(study, CircuitTransientStudy) and path[:1] == ("natural_response",):
        circuit = study.circuit
        origins = explain(graph, graph.document(owner), ("circuit",), owner)
        response_path = path[1:]
        if response_path and response_path[0] == "time_constant":
            components = (
                (circuit.resistor.name, circuit.resistor_line, "value"),
                (circuit.capacitor.name, circuit.capacitor_line, "value"),
            )
            origins += tuple(
                Provenance("asset", str(study.circuit_path), (name, operand), line=line)
                for name, line, operand in components
            )
        elif response_path and response_path[0].startswith("voltages["):
            selector = response_path[0]
            prefix, marker = "voltages[index=", "]"
            if not selector.startswith(prefix) or not selector.endswith(marker):
                raise PlainEDAError(
                    "FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path)
                )
            try:
                index = int(selector[len(prefix) : -len(marker)])
            except ValueError as error:
                raise PlainEDAError(
                    "FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path)
                ) from error
            if not 0 <= index < len(study.save):
                raise PlainEDAError(
                    "FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path)
                )
            origins += explain(graph, graph.document(owner), (f"save[index={index}]",), owner)
            origins += explain(graph, graph.document(owner), ("initial_state",), owner)
            vector = study.save[index]
            if study.initial_state != "equilibrium" and vector.positive != vector.negative:
                origins += (
                    Provenance(
                        "asset",
                        str(study.circuit_path),
                        (circuit.capacitor.name, "IC"),
                        line=circuit.capacitor_line,
                    ),
                )
        elif response_path and response_path[0] == "time_constant_limitation":
            origins += (
                Provenance(
                    "asset",
                    str(study.circuit_path),
                    (circuit.resistor.name, "value"),
                    line=circuit.resistor_line,
                ),
                Provenance(
                    "asset",
                    str(study.circuit_path),
                    (circuit.capacitor.name, "value"),
                    line=circuit.capacitor_line,
                ),
            )
        graph.snapshot().verify()
        return origins
    if isinstance(study, BoardNetworkStudy):
        return network.provenance(study, graph, value.display, path)
    if isinstance(study, BoardDcDropStudy):
        return dc.provenance(study, owner, graph, path)
    if isinstance(study, EmLumpedPortsStudy):
        return em_ports.provenance(study, owner, graph, path)
    if isinstance(study, ThermalPowerMapStudy):
        return thermal.provenance(study, owner, graph, value.display, path)
    return explain(graph, graph.document(owner), path, owner)


def read(value: Loaded, path: tuple[str, ...]) -> FieldReading | None:
    """Attach resolved units and frames to individual thermal block readings."""
    display = value.display
    if display.get("schema") == power_map.SCHEMA:
        view, local_path = display, path
    elif display.get("kind") == "thermal-power-map" and path[:1] == ("power_map",):
        view, local_path = table(display.require("power_map")), path[1:]
    else:
        return None
    if len(local_path) < 2:
        return None
    field, selector = field_part(local_path[0])
    leaf, _ = field_part(local_path[1])
    if field != "blocks" or not selector or leaf not in {"center", "corners", "density"}:
        return None
    selected = lookup(view, local_path)
    if selected is None:
        return None
    coordinate = leaf in {"center", "corners"}
    return FieldReading(
        selected,
        provenance(value, path),
        str(view.require("length_unit" if coordinate else "density_unit")),
        str(view.require("frame")) if coordinate else "",
    )


def summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    document = value.display
    if document.get("schema") == power_map.SCHEMA:
        return (("Kind", "power-map"), *power_map.summary_rows(document))
    if document.get("schema") == port_geometry.SCHEMA:
        return (
            ("Kind", "port-geometry"),
            ("Length unit", str(document.require("length_unit"))),
            ("Conductors", ", ".join(k for k, _ in table(document.require("conductors")).entries)),
            ("Sheets", ", ".join(k for k, _ in table(document.require("sheets")).entries)),
        )
    if document.get("kind") == "em-lumped-ports":
        return (
            ("Kind", "em-lumped-ports"),
            ("Geometry source", str(document.require("geometry_source"))),
            *(
                (str(port.require("name")), canonical_json(port))
                for port in map(table, sequence(document.require("ports")))
            ),
            ("Readiness", "blocked; native execution unqualified; network output unavailable"),
        )
    if document.get("kind") != "circuit-transient":
        rows = [
            ("Kind", str(document.get("kind", "dielectric-characterization"))),
            ("Source", str(document.get("board", document.get("material", "")))),
        ]

        if document.get("kind") == "thermal-power-map":
            rows.extend(thermal.summary_rows(document))
        if document.get("kind") in {"board-dc-drop", "board-network"}:
            rows.append(("Board source", str(document.require("board_source"))))
            rows.append(("Temperature", describe_quantity(document.require("temperature"))))
            continuity = table(document.require("continuity"))
            rows.append(("Physical continuity", str(continuity.require("status"))))
        if document.get("kind") == "board-dc-drop":
            rows.extend(dc.summary_rows(document))
        elif document.get("kind") == "board-network":
            rows.extend(network.summary_rows(document))
        readiness = document.get("readiness")
        if isinstance(readiness, Table):
            rows.append(("Readiness", str(readiness.require("status"))))
            for raw in sequence(readiness.require("issues")):
                item = table(raw)
                rows.append(
                    (
                        "Cannot run",
                        str(item.require("code"))
                        + ": "
                        + str(item.require("message"))
                        + " "
                        + str(item.require("remedy")),
                    )
                )
        return tuple(rows)
    circuit = table(document.require("circuit_semantics"))
    resistor = table(circuit.require("resistor"))
    capacitor = table(circuit.require("capacitor"))
    natural = table(document.require("natural_response"))
    readiness = table(document.require("readiness"))
    rows = [
        ("Kind", "circuit-transient"),
        ("Circuit", str(document.require("circuit"))),
        (
            "Resistor",
            f"{resistor.require('name')} = {describe_quantity(resistor.require('resistance'))}",
        ),
        (
            "Capacitor",
            f"{capacitor.require('name')} = {describe_quantity(capacitor.require('capacitance'))}",
        ),
    ]
    time_constant = natural.get("time_constant")
    if isinstance(time_constant, Table):
        rows.append(("Time constant", describe_quantity(time_constant)))
    else:
        limitation = table(natural.require("time_constant_limitation"))
        rows.append(("Time constant", f"unavailable ({limitation.require('reason')})"))
    for item in sequence(natural.require("voltages")):
        voltage = table(item)
        initial = table(voltage.require("initial_voltage"))
        rows.append(
            (
                "Initial voltage",
                f"{voltage.require('expression')} = "
                f"{rc_response.signed_voltage(cast(Decimal, initial.require('value')))} V",
            )
        )
    rows.append(("Native execution", str(readiness.require("status"))))
    return tuple(rows)


def descriptors() -> tuple[Descriptor, ...]:
    from plaineda.analysis.reference import provide

    return (
        Descriptor(
            "analysis",
            "analysis",
            (
                SourceType(SCHEMA),
                SourceType(dielectric.SCHEMA),
                SourceType(port_geometry.SCHEMA),
                SourceType(power_map.SCHEMA),
            ),
            load,
            build=build,
            extract=extract,
            native_inputs=(".cir",),
            native_outputs=(".cir",),
            manifests=("study.toml",),
            summary=summary,
            provenance=provenance,
            read=read,
            reference=provide,
            differ=compare_sources,
        ),
    )
