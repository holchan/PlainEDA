"""Board Network study resolution, ordered ports and source inspection."""

from decimal import Decimal, localcontext
from pathlib import Path
from typing import cast

from plaineda.analysis import continuity, dielectric, return_projection
from plaineda.analysis.contacts import (
    contact_document,
    describe_pair,
    load_board_nets,
    resolve_contacts,
)
from plaineda.analysis.model import BoardMaterialBinding, BoardNetworkStudy, BoardPort, Quantity
from plaineda.analysis.quantities import describe_quantity, parse_quantity, quantity_document
from plaineda.analysis.source import SCHEMA, readiness_issue
from plaineda.analysis.source import fail as _fail
from plaineda.analysis.source import fields as _fields
from plaineda.analysis.source import location as _location
from plaineda.analysis.source import required as _required
from plaineda.analysis.source import text as _text
from plaineda.board.validation import pin_selector_map
from plaineda.core.composition import field_part, lookup
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph

_NETWORK_ROOT_FIELDS = frozenset(
    {"schema", "kind", "board", "temperature", "materials", "ports", "sweep"}
)
_PORT_FIELDS = frozenset({"name", "positive", "negative", "reference_impedance"})
_SWEEP_FIELDS = frozenset({"start", "stop", "sampling"})


def _midpoint(start: Decimal, stop: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 256
        return (start + stop) / 2


def resolve(path: Path, graph: SourceGraph) -> BoardNetworkStudy:
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _NETWORK_ROOT_FIELDS, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "board-network":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND", f"Analysis kind {kind!r} is not supported.", path, "kind"
        )
    locator = _text(_required(source, "board", path), path, "board")
    board_path, board_locator, board, nets = load_board_nets(locator, path, graph)
    selectors = pin_selector_map(board)
    temperature = parse_quantity(
        _required(source, "temperature", path), path, "temperature", "temperature"
    )
    materials = table(_required(source, "materials", path), _location(path, "materials"))
    if not materials.entries:
        _fail(
            "MATERIAL_BINDING_REQUIRED",
            "At least one dielectric binding is required.",
            path,
            "materials",
        )
    ports_rows = sequence(_required(source, "ports", path), _location(path, "ports"))
    if len(ports_rows) != 2:
        _fail(
            "PORT_COUNT_UNSUPPORTED",
            "The first Board network profile needs exactly two ports.",
            path,
            "ports",
        )
    sweep = table(_required(source, "sweep", path), _location(path, "sweep"))
    _fields(sweep, _SWEEP_FIELDS, path, "sweep")
    sweep_start = parse_quantity(
        _required(sweep, "start", path, "sweep"), path, "sweep.start", "frequency"
    )
    sweep_stop = parse_quantity(
        _required(sweep, "stop", path, "sweep"), path, "sweep.stop", "frequency"
    )
    for field, value in (("sweep.start", sweep_start), ("sweep.stop", sweep_stop)):
        if value.value <= 0:
            _fail("FREQUENCY_NOT_POSITIVE", "Sweep frequencies must be positive.", path, field)
    if sweep_start.value >= sweep_stop.value:
        _fail("SWEEP_NOT_ASCENDING", "Sweep start must be lower than sweep stop.", path, "sweep")
    sampling = _text(_required(sweep, "sampling", path, "sweep"), path, "sweep.sampling")
    if sampling != "adaptive":
        _fail(
            "SAMPLING_UNSUPPORTED",
            "The first Board network profile requires adaptive sampling.",
            path,
            "sweep.sampling",
        )
    ports: list[BoardPort] = []
    names: set[str] = set()
    for index, raw_port in enumerate(ports_rows):
        port = table(raw_port, _location(path, f"ports[{index}]"))
        prefix = f"ports[{index}]"
        _fields(port, _PORT_FIELDS, path, prefix)
        name = _text(_required(port, "name", path, prefix), path, f"{prefix}.name")
        if not name or name.casefold() in names:
            _fail(
                "PORT_NAME_DUPLICATE",
                "Port names must be non-empty and unique.",
                path,
                f"{prefix}.name",
            )
        names.add(name.casefold())
        contacts = resolve_contacts(port, path, prefix, board, selectors, nets)
        impedance = parse_quantity(
            _required(port, "reference_impedance", path, prefix),
            path,
            f"{prefix}.reference_impedance",
            "resistance",
        )
        if impedance.value <= 0:
            _fail(
                "REFERENCE_IMPEDANCE_NOT_POSITIVE",
                "Reference impedance must be positive.",
                path,
                f"{prefix}.reference_impedance",
            )
        ports.append(BoardPort(name, contacts[0], contacts[1], impedance))
    evaluation_frequencies = (
        sweep_start,
        Quantity("sweep midpoint", _midpoint(sweep_start.value, sweep_stop.value), "Hz", "", "Hz"),
        sweep_stop,
    )
    bindings: list[BoardMaterialBinding] = []
    for key, raw_binding in materials.entries:
        if not isinstance(raw_binding, Table):
            _fail("EXPECTED_TABLE", "A material binding must be a table.", path, f"materials.{key}")
        bindings.append(
            dielectric.bind(
                key, raw_binding, path, board, graph, temperature, evaluation_frequencies
            )
        )
    layer_frequency_issues: list[Table] = []
    for layer in board.technology.layers:
        if layer.frequency is None:
            continue
        origins = explain(
            graph,
            graph.document(board_path),
            ("technology", f"layers[name={canonical_json(layer.name)}]", "frequency"),
            board_path,
        )
        owner = origins[-1]
        layer_frequency_issues.append(
            readiness_issue(
                Path(owner.source),
                "MATERIAL_LAYER_PRECEDENCE_UNDEFINED",
                ".".join(owner.field),
                f"Board layer {layer.name!r} has a frequency setting "
                "with no defined model precedence.",
                "Resolve the layer setting explicitly before physical analysis.",
            )
        )
    return BoardNetworkStudy(
        path.resolve(),
        board_path.resolve(),
        board_locator,
        source,
        board,
        temperature,
        tuple(bindings),
        tuple(ports),
        sweep_start,
        sweep_stop,
        sampling,
        "unverified",
        tuple(layer_frequency_issues),
    )


def experiment(study: BoardNetworkStudy) -> Table:
    common = table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "board-network",
                "temperature": quantity_document(study.temperature),
            }
        )
    )
    return (
        common.with_field(
            "ports",
            tuple(
                table(
                    freeze(
                        {
                            "name": port.name,
                            "positive": contact_document(port.positive),
                            "negative": contact_document(port.negative),
                            "reference_impedance": quantity_document(port.reference_impedance),
                        }
                    )
                )
                for port in study.ports
            ),
        )
        .with_field(
            "sweep",
            table(
                freeze(
                    {
                        "start": quantity_document(study.sweep_start),
                        "stop": quantity_document(study.sweep_stop),
                        "sampling": study.sampling,
                    }
                )
            ),
        )
        .with_field(
            "materials",
            Table(
                tuple(
                    (binding.board_material, dielectric.document(binding.characterization))
                    for binding in study.material_bindings
                )
            ),
        )
    )


def inspection(study: BoardNetworkStudy) -> tuple[Table, list[Table]]:
    issues: list[Table] = list(study.layer_frequency_issues)

    def issue(code: str, field: str, message: str, remedy: str) -> None:
        issues.append(readiness_issue(study.path, code, field, message, remedy))

    result = experiment(study).with_field(
        "continuity",
        continuity.description(study.return_status).with_field(
            "return_path",
            continuity.network_return_path(
                study.board, tuple(port.negative for port in study.ports)
            ),
        ),
    )
    bindings: list[tuple[str, Value]] = []
    for binding in study.material_bindings:
        model = binding.characterization
        if (
            study.sweep_start.value < model.points[0].frequency.value
            or study.sweep_stop.value > model.points[-1].frequency.value
        ):
            issue(
                "MODEL_OUT_OF_RANGE",
                "sweep",
                "The sweep exceeds characterized frequencies.",
                "Restrict the sweep or bind a characterization covering its complete band.",
            )
        if not binding.temperature_covered:
            study_temperature = describe_quantity(quantity_document(study.temperature))
            model_temperature = describe_quantity(quantity_document(model.temperature))
            issue(
                "MODEL_TEMPERATURE_UNCOVERED",
                "temperature",
                f"Material {binding.board_material} is characterized at {model_temperature}; "
                f"the study requests {study_temperature}.",
                "Bind a characterization matching the study temperature.",
            )
        bindings.append(
            (
                binding.board_material,
                table(
                    freeze(
                        {
                            "ref": model.locator,
                            "source": str(model.path),
                            "model": dielectric.document(model),
                            **(
                                {"board_scalar": binding.board_value}
                                if binding.board_value is not None
                                else {}
                            ),
                            "disposition": (
                                "study model replaces Board scalar"
                                if binding.temperature_covered
                                else "unavailable"
                            ),
                            "layers": binding.layers,
                            "evaluations": binding.evaluations,
                        }
                    )
                ),
            )
        )
    result = result.with_field("materials", Table(tuple(bindings)))
    result = result.with_field(
        "output",
        table(
            freeze(
                {
                    "quantity": "full complex two-port S matrix",
                    "port_order": tuple(p.name for p in study.ports),
                    "orientation": "positive minus negative",
                    "basis": "declared real reference impedances",
                    "status": "unavailable",
                    "complex_convention": "unqualified",
                }
            )
        ),
    )
    result = result.with_field("return_projection", return_projection.inspect(study))
    return result, issues


def provenance(
    study: BoardNetworkStudy, graph: SourceGraph, display: Table, path: tuple[str, ...]
) -> tuple[Provenance, ...]:
    if len(path) >= 2 and path[:2] == ("continuity", "return_path"):
        contacts = tuple(port.negative for port in study.ports)
        return continuity.provenance(
            study.board,
            study.board_path,
            graph,
            table(table(display.require("continuity")).require("return_path")),
            contacts,
        )
    if path and field_part(path[0]) == ("return_projection", ""):
        projection = table(display.require("return_projection"))
        if len(path) == 3:
            group, selector = field_part(path[1])
            if (
                group in {"width_scopes", "intervals"}
                and selector
                and field_part(path[2]) in {("from", ""), ("to", "")}
            ):
                point = sequence(lookup(display, path))
                return return_projection.endpoint(study, graph, projection, point, group)
        if (
            len(path) == 2
            and field_part(path[1]) == ("width", "")
            and projection.get("width") is not None
        ):
            return return_projection.width_origins(study, graph, projection, None, "width")
        if len(path) == 4:
            group, scope = field_part(path[1])
            rows, selector = field_part(path[2])
            leaf, suffix = field_part(path[3])
            if (
                group == "width_scopes"
                and scope
                and rows == "rules"
                and selector
                and leaf in {"width_min", "below_minimum"}
                and not suffix
                and lookup(projection, path[1:]) is not None
            ):
                rule = table(lookup(projection, path[1:3]))
                return return_projection.width_origins(study, graph, projection, rule, leaf)
    if len(path) >= 3 and field_part(path[0]) == ("materials", ""):
        name = field_part(path[1])[0]
        binding = next(
            (item for item in study.material_bindings if item.board_material == name), None
        )
        group, selector = field_part(path[2])
        if binding is not None:
            locator = Provenance("inline", str(study.path), (*path[:2], "ref"))
            if group in {"ref", "source"} and len(path) == 3:
                return (locator,)
            if group == "evaluations" and selector and (
                len(path) == 4 or (len(path) == 5 and field_part(path[3]) == ("rounded", ""))
            ):
                field = field_part(path[-1])[0]
                if field in {"relative_permittivity", "loss_tangent", "basis"}:
                    row = table(lookup(display, path[:3]))
                    hz = cast(Decimal, table(row.require("frequency")).require("value"))
                    bounds: tuple[str, ...] = ("start", "stop")
                    if hz == study.sweep_start.value:
                        bounds = ("start",)
                    elif hz == study.sweep_stop.value:
                        bounds = ("stop",)
                    origins = [locator]
                    for bound in bounds:
                        origins.extend(
                            explain(graph, graph.document(study.path), ("sweep", bound), study.path)
                        )
                    origins.extend(
                        explain(graph, graph.document(study.path), ("temperature",), study.path)
                    )
                    origins.extend(
                        dielectric.coefficient_origins(
                            binding.characterization,
                            hz,
                            "relative_permittivity" if field == "basis" else field,
                            study.path,
                            graph,
                        )
                    )
                    return tuple(dict.fromkeys(origins))
    return explain(graph, graph.document(study.path), path, study.path)


def summary_rows(document: Table) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    network_continuity = table(document.require("continuity"))
    for raw in sequence(document.require("ports")):
        port = table(raw)
        rows.append(
            (
                str(port.require("name")),
                describe_pair(port) + ", " + describe_quantity(port.require("reference_impedance")),
            )
        )
    sweep = table(document.require("sweep"))
    rows.append(
        (
            "Sweep",
            describe_quantity(sweep.require("start"))
            + " to "
            + describe_quantity(sweep.require("stop"))
            + ", "
            + str(sweep.require("sampling")),
        )
    )
    for name, binding in table(document.require("materials")).entries:
        rows.append(("Material " + name, str(table(binding).require("source"))))
    rows.append(("Output", str(table(document.require("output")).require("status"))))
    return_path_value = network_continuity.get("return_path")
    if isinstance(return_path_value, Table):
        return_path = return_path_value
        contacts = tuple(str(contact) for contact in sequence(return_path.require("contacts")))
        status = str(return_path.require("status"))
        detail = status
        if status == "connected":
            path_owners = tuple(str(owner) for owner in sequence(return_path.require("path")))
            detail += ": " + " → ".join(path_owners)
        elif return_path.get("reason") is not None:
            detail += " (" + str(return_path.require("reason")) + ")"
        terminal_value = return_path.get("terminals")
        contact_details: list[str] = []
        if terminal_value is not None:
            for raw_terminal in sequence(terminal_value):
                terminal = table(raw_terminal)
                contact = str(terminal.require("contact"))
                layer = str(terminal.require("layer"))
                vias = tuple(str(owner) for owner in sequence(terminal.require("vias")))
                landings = tuple(
                    table(raw_landing) for raw_landing in sequence(terminal.require("landings"))
                )
                if vias:
                    contact_details.append(contact + " " + layer + " via " + ", ".join(vias))
                else:
                    contact_details.append(contact + " " + layer + " terminal")
                for landing in landings:
                    contact_details.append(
                        contact
                        + " "
                        + str(landing.require("layer"))
                        + " "
                        + str(landing.require("shape"))
                    )
        suffix = "; terminal contact: " + "; ".join(contact_details)
        if not contact_details:
            fields = return_path.get("fields")
            if fields is not None:
                suffix += "; unresolved: " + ", ".join(str(field) for field in sequence(fields))
        rows.append(
            (
                "Return path",
                str(return_path.require("net"))
                + " from "
                + contacts[0]
                + " to "
                + contacts[-1]
                + " "
                + detail
                + suffix,
            )
        )
    projection_value = document.get("return_projection")
    if isinstance(projection_value, Table):
        projection = projection_value
        if projection.get("status") != "described":
            rows.append(
                (
                    "Return projection",
                    "Unavailable: "
                    + str(projection.require("reason"))
                    + " at "
                    + str(projection.require("field")),
                )
            )
        if projection.get("route") is not None:
            ports = tuple(table(raw) for raw in sequence(document.require("ports")))
            first_positive = table(ports[0].require("positive"))
            last_positive = table(ports[-1].require("positive"))
            limit = projection.get("width_limitation")
            width_description = (
                "width comparison unavailable at " + str(limit.require("field"))
                if isinstance(limit, Table)
                else "drawn width "
                + str(projection.require("width"))
                + " "
                + str(projection.require("unit"))
            )
            rows.append(
                (
                    (
                        "Return projection"
                        if projection.get("status") == "described"
                        else "Signal trace"
                    ),
                    str(projection.require("signal_net"))
                    + "/"
                    + str(projection.require("signal_layer"))
                    + " from "
                    + str(first_positive.require("contact"))
                    + " to "
                    + str(last_positive.require("contact"))
                    + (
                        "; return "
                        + str(projection.require("return_net"))
                        + "/"
                        + str(projection.require("return_layer"))
                        if projection.get("return_layer") is not None
                        else ""
                    )
                    + "; "
                    + width_description,
                )
            )
            if projection.get("lengths") is not None:
                lengths = table(projection.require("lengths"))
                rows.append(
                    (
                        "Return coverage",
                        ", ".join(
                            str(lengths.require(state))
                            + " "
                            + str(projection.require("unit"))
                            + " "
                            + label
                            for state, label in (
                                ("covered", "covered"),
                                ("opening", "opening"),
                                ("layer-absent", "layer absent"),
                                ("uncovered", "uncovered"),
                            )
                        ),
                    )
                )
                for raw_interval in sequence(projection.require("intervals")):
                    interval = table(raw_interval)
                    state = str(interval.require("state"))
                    if state == "covered":
                        continue
                    start_point = sequence(interval.require("from"))
                    end_point = sequence(interval.require("to"))
                    cause = "no declared same-net copper"
                    openings = tuple(str(item) for item in sequence(interval.require("openings")))
                    if state == "opening":
                        cause = "opening " + ", ".join(openings)
                    elif state == "layer-absent":
                        zone = interval.get("zone")
                        cause = (
                            str(projection.require("return_layer"))
                            + " absent from "
                            + str(interval.require("stackup"))
                            + (" zone " + str(zone) if zone is not None else " stackup")
                        )
                    rows.append(
                        (
                            "Return gap",
                            "from "
                            + canonical_json(start_point)
                            + " to "
                            + canonical_json(end_point)
                            + " "
                            + str(projection.require("unit"))
                            + ": "
                            + cause,
                        )
                    )
            scope_limit = projection.get("width_scope_limitation")
            if isinstance(scope_limit, Table):
                rows.append(
                    (
                        "Width scopes",
                        "Unavailable: "
                        + str(scope_limit.require("reason"))
                        + " at "
                        + str(scope_limit.require("field")),
                    )
                )
            for raw_scope in sequence(projection.get("width_scopes", ())):
                scope = table(raw_scope)
                start_point = sequence(scope.require("from"))
                end_point = sequence(scope.require("to"))
                owners: list[str] = []
                for raw_rule in sequence(scope.require("rules")):
                    rule = table(raw_rule)
                    owners.append(
                        str(rule.require("region"))
                        + "/"
                        + str(rule.require("class"))
                        + "/"
                        + str(rule.require("cset"))
                        + " min "
                        + str(rule.require("width_min"))
                        + " "
                        + str(projection.require("unit"))
                        + (" (below)" if rule.get("below_minimum") else "")
                    )
                rows.append(
                    (
                        "Width scope",
                        canonical_json(start_point)
                        + " to "
                        + canonical_json(end_point)
                        + " "
                        + str(projection.require("unit"))
                        + ": "
                        + "; ".join(owners)
                        + "; precedence "
                        + str(scope.require("precedence")),
                    )
                )
    return rows
