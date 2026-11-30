"""Board DC drop resolution, signed contacts and source inspection."""

from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Literal, NoReturn, cast

from plaineda.analysis import continuity, trace_resistance
from plaineda.analysis import metal as metal_characterization
from plaineda.analysis import occurrence as logical
from plaineda.analysis.contacts import (
    contact_document,
    describe_pair,
    load_board_nets,
    resolve_contact,
    resolve_contacts,
)
from plaineda.analysis.model import BoardContact, BoardDcDropStudy, GroupedSink, Quantity
from plaineda.analysis.quantities import describe_quantity, parse_quantity, quantity_document
from plaineda.analysis.source import SCHEMA, readiness_issue
from plaineda.analysis.source import fail as _fail
from plaineda.analysis.source import fields as _fields
from plaineda.analysis.source import location as _location
from plaineda.analysis.source import required as _required
from plaineda.analysis.source import text as _text
from plaineda.board import model as board_model
from plaineda.board.validation import pin_selector_map
from plaineda.core.composition import field_part, selector_parts
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.footprint.contacts import Pin

_DC_ROOT_FIELDS = frozenset(
    {"schema", "kind", "board", "project", "temperature", "source", "sink", "materials"}
)
_DC_SOURCE_FIELDS = frozenset({"positive", "negative", "voltage", "sense"})
_DC_SINK_FIELDS = frozenset(
    {"positive", "negative", "current", "component", "distribution", "occurrence"}
)


def _current_total(contacts: tuple[BoardContact, ...]) -> Decimal:
    values = tuple(c.requested_current for c in contacts if c.requested_current is not None)
    if not values:
        return Decimal(0)
    exponent = min(cast(int, value.as_tuple().exponent) for value in values)
    precision = max(value.adjusted() for value in values) - exponent + len(str(len(values))) + 2
    with localcontext() as context:
        context.prec = precision
        return sum(values, Decimal(0)).copy_abs()


def _grouped_sink(
    row: Table,
    path: Path,
    board: board_model.Board,
    selectors: dict[str, tuple[str, str]],
    nets: dict[str, tuple[str, ...]],
) -> GroupedSink:
    component = _text(_required(row, "component", path, "sink"), path, "sink.component")
    occurrence = next(
        (item for item in board.placement.components if item.refdes == component), None
    )

    def fail(code: str, message: str, field: str) -> NoReturn:
        _fail(
            code,
            message,
            path,
            field,
            "Choose exact local numbered pins or a Board net within this occurrence; "
            "correct the selector, exclusions or Board membership.",
        )

    if occurrence is None:
        fail(
            "CONTACT_COMPONENT_UNKNOWN",
            f"Unknown exact Board occurrence {component!r}.",
            "sink.component",
        )
    distribution = row.get("distribution")
    if distribution is None:
        _fail(
            "CONTACT_DISTRIBUTION_REQUIRED",
            "A scoped sink requires an explicit distribution.",
            path,
            "sink.distribution",
            "Choose equal-current-per-pin, equipotential or specified-current-per-pin.",
        )
    distribution = _text(distribution, path, "sink.distribution")
    if distribution not in {"equal-current-per-pin", "equipotential", "specified-current-per-pin"}:
        _fail(
            "CONTACT_DISTRIBUTION_UNSUPPORTED",
            f"Unsupported distribution {distribution!r}.",
            path,
            "sink.distribution",
            "Choose equal-current-per-pin, equipotential or specified-current-per-pin.",
        )
    specified = distribution == "specified-current-per-pin"
    if specified and row.get("current") is not None:
        _fail(
            "CONTACT_CURRENT_CONFLICT",
            "Specified pin currents derive the aggregate; sink.current is not allowed.",
            path,
            "sink.current",
            "Remove sink.current and author each current beside its local pin.",
        )
    footprint = next(
        item.footprint for item in board.footprints if item.id.value == occurrence.footprint
    )
    numbered = {
        pin.number for pin in Pin.read_all(footprint.section("pins")) if pin.kind == "NUMBERED"
    }
    disconnected = {
        override.pin for override in occurrence.pin_overrides if override.no_connect is True
    }
    local = {pin: selector for selector, (owner, pin) in selectors.items() if owner == component}

    def pin_list(value: Value, field: str) -> tuple[str, ...]:
        pins = tuple(
            _text(item, path, f"{field}[{index}]")
            for index, item in enumerate(sequence(value, _location(path, field)))
        )
        if len(set(pins)) != len(pins):
            fail("CONTACT_MEMBER_DUPLICATE", "Duplicate local pin number.", field)
        return pins

    def side(name: str) -> tuple[BoardContact, ...]:
        field = "sink." + name
        value = _required(row, name, path, "sink")
        currents: dict[str, Decimal] = {}
        if specified:
            if not isinstance(value, tuple):
                fail("EXPECTED_ARRAY", "Specify an array of local pin/current records.", field)
            records = value
            for index, item in enumerate(records):
                origin = f"{field}[{index}]"
                if not isinstance(item, Table):
                    fail("EXPECTED_TABLE", "Specify one local pin and current in a record.", origin)
                record = item
                _fields(record, frozenset({"pin", "current"}), path, origin)
                pin = _text(_required(record, "pin", path, origin), path, origin + ".pin")
                if not pin or pin in currents:
                    fail(
                        "CONTACT_MEMBER_DUPLICATE",
                        "Use one distinct nonempty local pin.",
                        origin + ".pin",
                    )
                try:
                    current = parse_quantity(
                        _required(record, "current", path, origin),
                        path,
                        origin + ".current",
                        "current",
                    )
                except PlainEDAError as error:
                    diagnostic = error.diagnostic
                    _fail(
                        diagnostic.code,
                        diagnostic.message,
                        path,
                        origin + ".current",
                        "Set a positive current magnitude with A, mA or uA units.",
                    )
                if current.value <= 0:
                    _fail(
                        "CURRENT_NOT_POSITIVE",
                        "Pin current must be positive.",
                        path,
                        origin + ".current",
                        "Set a positive current magnitude with A, mA or uA units.",
                    )
                currents[pin] = current.value if name == "positive" else current.value.copy_negate()
            pins = tuple(currents)
        elif isinstance(value, Table):
            _fields(value, frozenset({"net", "exclude"}), path, field)
            net = _text(_required(value, "net", path, field), path, field + ".net")
            if net not in nets:
                fail("CONTACT_NET_UNKNOWN", f"Unknown exact Board net {net!r}.", field + ".net")
            pins = tuple(
                pin
                for pin, selector in local.items()
                if pin in numbered and pin not in disconnected and selector in nets[net]
            )
            exclusion_value = value.get("exclude")
            excluded = pin_list(
                exclusion_value if exclusion_value is not None else (), field + ".exclude"
            )
            for pin in excluded:
                if pin not in pins:
                    fail(
                        "CONTACT_EXCLUSION_NOT_MEMBER",
                        f"Excluded {component}.{pin} is not a usable member of {net!r}.",
                        field + ".exclude",
                    )
            pins = tuple(pin for pin in pins if pin not in excluded)
        else:
            pins = pin_list(value, field)
        if not pins:
            fail("CONTACT_GROUP_EMPTY", f"{field} selects no usable contacts.", field)
        contacts: list[BoardContact] = []
        for pin in sorted(pins):
            if pin not in local:
                fail("CONTACT_PIN_UNKNOWN", f"Unknown local pin {component}.{pin}.", field)
            if (
                pin not in numbered
                or pin in disconnected
                or not any(local[pin] in members for members in nets.values())
            ):
                fail(
                    "CONTACT_PIN_UNCONNECTED",
                    f"{component}.{pin} is not a connected numbered electrical pin.",
                    field,
                )
            contact = resolve_contact(local[pin], path, field, board, selectors, nets)
            contacts.append(replace(contact, requested_current=currents.get(pin)))
        selected_nets = {contact.net for contact in contacts}
        if len(selected_nets) != 1:
            fail(
                "CONTACT_GROUP_MULTIPLE_NETS",
                f"{field} spans nets {', '.join(sorted(selected_nets))}.",
                field,
            )
        return tuple(contacts)

    positive, negative = side("positive"), side("negative")
    if positive[0].net == negative[0].net:
        fail(
            "CONTACT_POLARITY_CONFLICT",
            "Positive and negative groups must belong to distinct nets.",
            "sink",
        )
    if specified and _current_total(positive) != _current_total(negative):
        _fail(
            "CONTACT_CURRENT_IMBALANCE",
            "Positive and negative current sums must match exactly.",
            path,
            "sink",
            "Correct the per-pin magnitudes so both sides have exactly equal amperes.",
        )
    return GroupedSink(
        component,
        positive,
        negative,
        cast(
            'Literal["equal-current-per-pin", "equipotential", "specified-current-per-pin"]',
            distribution,
        ),
    )


def resolve(path: Path, graph: SourceGraph) -> BoardDcDropStudy:
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _DC_ROOT_FIELDS, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "board-dc-drop":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND", f"Analysis kind {kind!r} is not supported.", path, "kind"
        )
    captured = None
    if source.get("project") is not None:
        if source.get("board") is not None:
            _fail(
                "STUDY_DESIGN_AMBIGUOUS",
                "Choose exactly one of project or board.",
                path,
                "project",
                "Remove either the board or project locator.",
            )
        locator = _text(source.require("project"), path, "project")
        captured = logical.project(locator, path, graph)
        board_path, board_locator, board = captured.board_path, locator, captured.board
        nets = {net.name: tuple(net.pins) for net in board.logical.nets}
    else:
        locator = _text(_required(source, "board", path), path, "board")
        board_path, board_locator, board, nets = load_board_nets(locator, path, graph)
    selectors = pin_selector_map(board)
    temperature = parse_quantity(
        _required(source, "temperature", path), path, "temperature", "temperature"
    )
    source_row = table(_required(source, "source", path), _location(path, "source"))
    _fields(source_row, _DC_SOURCE_FIELDS, path, "source")
    sink_row = table(_required(source, "sink", path), _location(path, "sink"))
    _fields(sink_row, _DC_SINK_FIELDS, path, "sink")
    source_contacts = resolve_contacts(source_row, path, "source", board, selectors, nets)
    sink_contacts: tuple[BoardContact, BoardContact] | GroupedSink
    occurrence: tuple[str, ...] = ()
    if sink_row.get("occurrence") is not None:
        if sink_row.get("component") is not None:
            _fail(
                "CONTACT_SELECTOR_CONFLICT",
                "Choose component or occurrence.",
                path,
                "sink.occurrence",
                "Select a Project and one full primitive occurrence path.",
            )
        if captured is None:
            _fail(
                "CONTACT_PROJECT_REQUIRED",
                "An occurrence requires an explicit Project.",
                path,
                "sink.occurrence",
                "Select a Project and one full primitive occurrence path.",
            )
        _fields(
            sink_row, frozenset({"positive", "negative", "current", "occurrence"}), path, "sink"
        )
        occurrence = logical.select_path(sink_row.require("occurrence"), path)
        sink_contacts = logical.contacts(sink_row, path, graph, captured, occurrence)
    elif sink_row.get("component") is not None:
        sink_contacts = _grouped_sink(sink_row, path, board, selectors, nets)
    else:
        _fields(sink_row, frozenset({"positive", "negative", "current"}), path, "sink")
        sink_contacts = resolve_contacts(sink_row, path, "sink", board, selectors, nets)
    sense = None
    if source_row.get("sense") is not None:
        if isinstance(sink_contacts, GroupedSink) or occurrence:
            _fail(
                "UNSUPPORTED_SENSE_CONTACTS",
                "Explicit sense requires a scalar physical Board pin sink.",
                path,
                "source.sense",
                "Use scalar physical sink contacts or omit source.sense.",
            )
        sense_row = table(source_row.require("sense"), _location(path, "source.sense"))
        _fields(sense_row, frozenset({"positive", "negative"}), path, "source.sense")
        sense = resolve_contacts(sense_row, path, "source.sense", board, selectors, nets)
    voltage = parse_quantity(
        _required(source_row, "voltage", path, "source"), path, "source.voltage", "voltage"
    )
    if (
        isinstance(sink_contacts, GroupedSink)
        and sink_contacts.distribution == "specified-current-per-pin"
    ):
        total = _current_total(sink_contacts.positive)
        current = Quantity(str(total) + " A", total, "A", str(total), "A")
    else:
        current = parse_quantity(
            _required(sink_row, "current", path, "sink"), path, "sink.current", "current"
        )
    if voltage.value <= 0:
        _fail(
            "VOLTAGE_NOT_POSITIVE", "The source voltage must be positive.", path, "source.voltage"
        )
    if current.value <= 0:
        _fail("CURRENT_NOT_POSITIVE", "The sink current must be positive.", path, "sink.current")
    return BoardDcDropStudy(
        path.resolve(),
        board_path.resolve(),
        board_locator,
        source,
        board,
        temperature,
        source_contacts,
        voltage,
        sink_contacts,
        current,
        "unverified",
        occurrence,
        metal_characterization.resolve(
            source, path, board, temperature.value, graph, board_path=board_path
        ),
        sense,
    )


def _sink_document(study: BoardDcDropStudy, *, authored: bool = False) -> Table:
    sink = study.sink
    if not isinstance(sink, GroupedSink):
        result = table(
            freeze(
                {
                    "positive": contact_document(sink[0]),
                    "negative": contact_document(sink[1]),
                    "current": quantity_document(study.sink_current),
                }
            )
        )
        return result.with_field("occurrence", study.occurrence) if study.occurrence else result
    resolved: dict[str, Value] = {}
    for name, contacts, sign in (("positive", sink.positive, 1), ("negative", sink.negative, -1)):
        resolved[name] = tuple(
            table(
                freeze(
                    {
                        "component": contact.refdes,
                        "pin": contact.pin,
                        "net": contact.net,
                        **(
                            {"requested_current": {"value": contact.requested_current, "unit": "A"}}
                            if contact.requested_current is not None
                            else {}
                        ),
                    }
                )
            )
            for contact in contacts
        )
        if sink.distribution == "equal-current-per-pin":
            resolved[name + "_current_per_pin"] = table(
                freeze(
                    {
                        "total": quantity_document(study.sink_current),
                        "divisor": len(contacts),
                        "sign": sign,
                        "direction": "into-sink" if sign == 1 else "out-of-sink",
                        "status": "requested",
                    }
                )
            )
        elif sink.distribution == "equipotential":
            resolved[name + "_constraint"] = "common-potential"
    result = table(
        freeze(
            {
                "component": sink.component,
                "distribution": sink.distribution,
                "current": quantity_document(study.sink_current),
                "resolved": Table(tuple(sorted(resolved.items()))),
            }
        )
    )
    if authored:
        source = table(study.document.require("sink"))
        result = result.with_field("source", str(study.path))
        result = result.with_field("positive", source.require("positive"))
        result = result.with_field("negative", source.require("negative"))
    return result


def _experiment(study: BoardDcDropStudy, *, authored: bool = False) -> Table:
    common = table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "board-dc-drop",
                "temperature": quantity_document(study.temperature),
            }
        )
    )
    return common.with_field(
        "source",
        table(
            freeze(
                {
                    "positive": contact_document(study.source[0]),
                    "negative": contact_document(study.source[1]),
                    "voltage": quantity_document(study.source_voltage),
                    "sense": {
                        "selection": "explicit" if study.sense is not None else "force-contacts",
                        "positive": contact_document((study.sense or study.source)[0]),
                        "negative": contact_document((study.sense or study.source)[1]),
                    },
                }
            )
        ),
    ).with_field(
        "sink",
        _sink_document(study, authored=authored),
    )


def semantic_experiment(study: BoardDcDropStudy) -> Table:
    experiment = _experiment(study)
    if study.material_bindings:
        experiment = experiment.with_field(
            "materials", metal_characterization.semantic(study.material_bindings)
        )
    if isinstance(study.sink, GroupedSink):
        sink = table(experiment.require("sink"))
        resolved = table(sink.require("resolved"))
        for side, contacts in (
            ("positive", study.sink.positive),
            ("negative", study.sink.negative),
        ):
            resolved = resolved.with_field(
                side,
                table(
                    freeze(
                        {
                            study.sink.component: {
                                contact.pin: {
                                    "net": contact.net,
                                    **(
                                        {
                                            "requested_current": {
                                                "value": contact.requested_current,
                                                "unit": "A",
                                            }
                                        }
                                        if contact.requested_current is not None
                                        else {}
                                    ),
                                }
                                for contact in contacts
                            }
                        }
                    )
                ),
            )
        experiment = experiment.with_field("sink", sink.with_field("resolved", resolved))
    return experiment


def inspection(study: BoardDcDropStudy) -> tuple[Table, list[Table]]:
    result = _experiment(study, authored=True)
    issues = list(metal_characterization.issues(study.material_bindings))
    if study.material_bindings:
        result = result.with_field(
            "materials", metal_characterization.inspection(study.material_bindings)
        )
    paths = continuity.description(study.return_status)
    if not isinstance(study.sink, GroupedSink):
        for index, key, code in (
            (0, "supply_path", "SUPPLY_PATH_OPEN"),
            (1, "return_path", "RETURN_PATH_OPEN"),
        ):
            path = continuity.scalar_path(study.board, (study.source[index], study.sink[index]))
            paths = paths.with_field(key, path)
            if path.require("status") == "separated":
                issues.append(
                    readiness_issue(
                        study.path,
                        code,
                        "sink." + ("positive" if index == 0 else "negative"),
                        f"Declared copper separates the {key.replace('_', ' ')}.",
                        "Inspect the reported conductors, gaps and contact layers; "
                        "repair the rail.",
                    )
                )
    return result.with_field("continuity", paths), issues


def provenance(
    study: BoardDcDropStudy, owner: Path, graph: SourceGraph, path: tuple[str, ...]
) -> tuple[Provenance, ...]:
    if (
        len(path) >= 2
        and path[0] == "continuity"
        and path[1] in {"supply_path", "return_path"}
        and not isinstance(study.sink, GroupedSink)
    ):
        index = 0 if path[1] == "supply_path" else 1
        contacts = (study.source[index], study.sink[index])
        return continuity.provenance(
            study.board,
            study.board_path,
            graph,
            continuity.scalar_path(study.board, contacts),
            contacts,
        )
    if len(path) >= 3 and path[:2] == ("source", "sense") and path[2] in {"positive", "negative"}:
        target = ("source", "sense", path[2]) if study.sense is not None else ("source", path[2])
        return explain(graph, graph.document(owner), target, owner)
    if len(path) >= 3 and path[0] == "materials":
        name, _ = field_part(path[1])
        binding = next(
            (item for item in study.material_bindings if item.board_material == name), None
        )
        if binding is not None:
            if path[2].startswith("evaluations["):
                return metal_characterization.provenance(binding, study.path, graph)
            if path[2].startswith("layers["):
                layer_field, selector = field_part(path[2])
                selector_key, _, layer_name = selector_parts(selector)
                if layer_field == "layers" and selector_key == "name":
                    if len(path) >= 4 and path[3].startswith("trace_segments["):
                        _, segment_selector = field_part(path[3])
                        key, _, index = selector_parts(segment_selector)
                        if key == "index":
                            resistance = len(path) >= 5 and path[4].startswith("resistance")
                            trace_origins = trace_resistance.provenance(
                                study.board,
                                study.board_path,
                                graph,
                                layer_name,
                                int(index),
                                resistance=resistance,
                            )
                            if resistance:
                                trace_origins += metal_characterization.provenance(
                                    binding,
                                    study.path,
                                    graph,
                                    layer_name=layer_name,
                                    board=study.board,
                                    board_path=study.board_path,
                                )
                            return tuple(dict.fromkeys(trace_origins))
                    return metal_characterization.provenance(
                        binding,
                        study.path,
                        graph,
                        layer_name=layer_name,
                        board=study.board,
                        board_path=study.board_path,
                    )
    if (
        study.occurrence
        and len(path) >= 2
        and path[0] == "sink"
        and path[1] in {"positive", "negative"}
        and not isinstance(study.sink, GroupedSink)
    ):
        contact = study.sink[0 if path[1] == "positive" else 1]
        return (
            *explain(graph, graph.document(owner), ("sink", "occurrence"), owner),
            *explain(graph, graph.document(owner), ("sink", path[1]), owner),
            *contact.origins,
        )
    if (
        path == ("sink", "current")
        and isinstance(study.sink, GroupedSink)
        and study.sink.distribution == "specified-current-per-pin"
    ):
        return tuple(
            dict.fromkeys(
                origin
                for side in ("positive", "negative")
                for index, _ in enumerate(
                    sequence(table(study.document.require("sink")).require(side))
                )
                for origin in explain(
                    graph,
                    graph.document(owner),
                    ("sink", f"{side}[index={index}]", "current"),
                    owner,
                )
            )
        )
    if len(path) >= 2 and path[:2] == ("sink", "resolved") and isinstance(study.sink, GroupedSink):
        sides = ("positive", "negative")
        if len(path) > 2:
            sides = tuple(side for side in sides if path[2].startswith(side))
        origins: list[Provenance] = []
        for side in sides:
            for field in (side, "component", "distribution", "current"):
                if table(study.document.require("sink")).get(field) is not None:
                    origins.extend(explain(graph, graph.document(owner), ("sink", field), owner))
            contacts = study.sink.positive if side == "positive" else study.sink.negative
            if study.sink.distribution == "specified-current-per-pin":
                selected_contacts = contacts
                if len(path) > 2:
                    _, identity = field_part(path[2])
                    if identity:
                        key, _, selected = selector_parts(identity)
                        selected_contacts = tuple(
                            contact
                            for index, contact in enumerate(contacts)
                            if (key == "index" and str(index) == selected)
                            or (key == "pin" and contact.pin == selected)
                        )
                selected_pins = {contact.pin for contact in selected_contacts}
                for index, record in enumerate(
                    sequence(table(study.document.require("sink")).require(side))
                ):
                    if table(record).require("pin") in selected_pins:
                        for field in ("pin", "current"):
                            origins.extend(
                                explain(
                                    graph,
                                    graph.document(owner),
                                    ("sink", f"{side}[index={index}]", field),
                                    owner,
                                )
                            )
            origins.extend(
                explain(
                    graph,
                    graph.document(study.board_path),
                    ("logical", f"nets[name={contacts[0].net}]", "pins"),
                    study.board_path,
                )
            )
        return tuple(dict.fromkeys(origins))
    return explain(graph, graph.document(owner), path, owner)


def summary_rows(document: Table) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    source = table(document.require("source"))
    sense = table(source.require("sense"))
    rows.append(
        (
            "Sense",
            describe_pair(sense) + ", setpoint " + describe_quantity(source.require("voltage")),
        )
    )
    dc_continuity = table(document.require("continuity"))
    for key in ("supply_path", "return_path"):
        path = dc_continuity.get(key)
        if isinstance(path, Table):
            names = " -> ".join(str(item) for item in sequence(path.require("contacts")))
            detail = f"{path.require('net')}: {names}, {path.require('status')}"
            if path.get("reason") is not None:
                detail += f" ({path.require('reason')})"
            rows.append((key.replace("_", " ").capitalize(), detail))
    for name, raw in table(document.get("materials", Table(()))).entries:
        binding = table(raw)
        detail = str(binding.require("material"))
        for evaluation in sequence(binding.require("evaluations")):
            detail += "; " + describe_quantity(table(evaluation).require("conductivity"))
        rows.append(("Material " + name, detail))
        for raw_layer in sequence(binding.get("layers", ())):
            layer = table(raw_layer)
            layer_name = str(layer.require("name"))
            segments = tuple(table(row) for row in sequence(layer.get("trace_segments", ())))
            measured = sum(row.get("resistance") is not None for row in segments)
            rows.append(
                (
                    "Trace segments " + layer_name,
                    f"{measured} measured, {len(segments) - measured} limited",
                )
            )
            sheet = layer.get("sheet_resistance")
            if isinstance(sheet, Table):
                rows.append(
                    (
                        "Sheet resistance " + layer_name,
                        describe_quantity(sheet) + f", rounded={layer.require('rounded')}",
                    )
                )
            else:
                limitation = layer.get("sheet_resistance_limitation")
                if isinstance(limitation, Table):
                    rows.append(
                        (
                            "Sheet resistance " + layer_name,
                            "unavailable (" + str(limitation.require("reason")) + ")",
                        )
                    )
    for label, field, setting in (
        ("Force", "source", "voltage"),
        ("Load", "sink", "current"),
    ):
        item = table(document.require(field))
        if field == "sink" and item.get("resolved") is not None:
            rows.append(
                (
                    "Load " + str(item.require("component")),
                    describe_quantity(item.require("current"))
                    + ", "
                    + str(item.require("distribution")),
                )
            )
            resolved = table(item.require("resolved"))
            for side in ("positive", "negative"):
                contacts = tuple(table(row) for row in sequence(resolved.require(side)))
                if item.require("distribution") == "specified-current-per-pin":
                    for contact in contacts:
                        rows.append(
                            (
                                side.capitalize() + " · " + str(contact.require("net")),
                                str(contact.require("component"))
                                + "."
                                + str(contact.require("pin"))
                                + "; "
                                + describe_quantity(contact.require("requested_current")),
                            )
                        )
                    continue
                names = ", ".join(
                    str(row.require("component")) + "." + str(row.require("pin"))
                    for row in contacts
                )
                constraint = (
                    describe_quantity(item.require("current"))
                    + f" / {len(contacts)} at each "
                    + ("into sink" if side == "positive" else "out of sink")
                    if item.require("distribution") == "equal-current-per-pin"
                    else "common potential; individual currents unavailable"
                )
                rows.append(
                    (
                        side.capitalize() + " · " + str(contacts[0].require("net")),
                        names + "; " + constraint,
                    )
                )
                selector = item.get(side)
                if isinstance(selector, Table) and selector.get("exclude"):
                    excluded = ", ".join(
                        str(item.require("component")) + "." + str(pin)
                        for pin in sequence(selector.require("exclude"))
                    )
                    rows.append(("Excluded", excluded + " on " + str(selector.require("net"))))
        else:
            detail = describe_pair(item)
            if field == "sink":
                detail += ", " + describe_quantity(item.require(setting))
            rows.append((label, detail))
    return rows
