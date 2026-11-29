"""Domain-owned analysis source descriptors and offline study planning."""

from collections.abc import Callable
from decimal import Decimal, localcontext
from pathlib import Path
from typing import cast

from plaineda.analysis import continuity, dc, em_ports, port_geometry, thermal
from plaineda.analysis.circuit import (
    parse_circuit,
    parse_voltage_vector,
    plan_circuit,
    validate_vectors,
)
from plaineda.analysis.contacts import contact_document as _contact_document
from plaineda.analysis.contacts import describe_pair
from plaineda.analysis.contacts import load_board_nets as _board_and_nets
from plaineda.analysis.contacts import resolve_contacts as resolve_contacts
from plaineda.analysis.deck import recover_deck
from plaineda.analysis.em_ports import EmLumpedPortsStudy
from plaineda.analysis.model import (
    BoardDcDropStudy,
    BoardMaterialBinding,
    BoardNetworkStudy,
    BoardPort,
    CircuitTransientStudy,
    DeckPlan,
    DielectricCharacterization,
    DielectricPoint,
    InitialState,
    Quantity,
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
    Loaded,
    Result,
    SourceType,
)
from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.board.validation import pin_selector_map
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table
from plaineda.core.geometry import Geometry, Line
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.provenance import Provenance, explain
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import Ref, SourceGraph
from plaineda.core.transactions import Publication

_RC_ROOT_FIELDS = frozenset({"schema", "kind", "circuit", "initial_state", "time", "save"})
_NETWORK_ROOT_FIELDS = frozenset(
    {"schema", "kind", "board", "temperature", "materials", "ports", "sweep"}
)
_TIME_FIELDS = frozenset({"stop", "maximum_step", "output_step"})
_PORT_FIELDS = frozenset({"name", "positive", "negative", "reference_impedance"})
_SWEEP_FIELDS = frozenset({"start", "stop", "sampling"})
_CHARACTERIZATION_FIELDS = frozenset(
    {"schema", "material", "temperature", "interpolation", "points"}
)
_CHARACTERIZATION_POINT_FIELDS = frozenset({"frequency", "relative_permittivity", "loss_tangent"})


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


def _decimal(value: Value, path: Path, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        _fail("EXPECTED_NUMBER", "Expected a finite decimal number.", path, field)
    number = Decimal(value)
    if not number.is_finite():
        _fail("NONFINITE_NUMBER", "The number must be finite.", path, field)
    return number


class _ReturnProjectionUnavailable(Exception):
    def __init__(self, reason: str, field: str) -> None:
        super().__init__(reason, field)
        self.reason = reason
        self.field = field


def _projection_bounds(geometry: Geometry, field: str) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    if (
        not isinstance(geometry, GeometryPath)
        or not geometry.closed
        or len(geometry.segments) != 4
        or any(not isinstance(segment, Line) for segment in geometry.segments)
    ):
        raise _ReturnProjectionUnavailable("unsupported-geometry", field)
    vertices = tuple(segment.start for segment in geometry.segments)
    left = min(point.x for point in vertices)
    right = max(point.x for point in vertices)
    bottom = min(point.y for point in vertices)
    top = max(point.y for point in vertices)
    corners = {
        (left, bottom),
        (left, top),
        (right, bottom),
        (right, top),
    }
    if (
        len(vertices) != 4
        or len(corners) != 4
        or left == right
        or bottom == top
        or any(
            segment.start.x != segment.end.x and segment.start.y != segment.end.y
            for segment in geometry.segments
        )
        or set((point.x, point.y) for point in vertices) != corners
    ):
        raise _ReturnProjectionUnavailable("unsupported-geometry", field)
    return left, bottom, right, top


def _projection_cross_section(
    bounds: tuple[Decimal, Decimal, Decimal, Decimal],
    y: Decimal,
    route_start: Decimal,
    route_end: Decimal,
    field: str,
) -> tuple[Decimal, Decimal] | None:
    left, bottom, right, top = bounds
    route_low, route_high = sorted((route_start, route_end))
    if y in (bottom, top):
        if max(left, route_low) < min(right, route_high):
            raise _ReturnProjectionUnavailable("boundary-coincidence", field)
        return None
    return (left, right) if bottom < y < top else None


def _projection_partition(
    start: Decimal,
    end: Decimal,
    y: Decimal,
    bounds: tuple[tuple[Decimal, Decimal] | None, ...],
    describe: Callable[[Decimal], dict[str, object] | None],
) -> list[dict[str, object]]:
    cuts = {start, end}
    route_low, route_high = sorted((start, end))
    for span in bounds:
        if span is not None:
            cuts.update(value for value in span if route_low < value < route_high)
    ordered = sorted(cuts, reverse=start > end)
    rows: list[dict[str, object]] = []
    previous: dict[str, object] | None = None
    for left, right in zip(ordered, ordered[1:], strict=False):
        midpoint = (left + right) / 2
        facts = describe(midpoint)
        if facts is None:
            previous = None
            continue
        if rows and facts == previous and rows[-1]["to"] == [left, y]:
            rows[-1]["to"] = [right, y]
        else:
            rows.append({"from": [left, y], "to": [right, y], **facts})
        previous = facts
    return rows


def _board_return_projection(study: BoardNetworkStudy) -> Table:
    """Project only an explicitly anchored horizontal route across rectangular sources."""

    def unavailable(reason: str, field: str) -> Table:
        return table(freeze({"status": "unavailable", "reason": reason, "field": field}))

    try:
        with localcontext() as context:
            context.prec = max(context.prec, 200)
            board = study.board
            first_port, last_port = study.ports
            signal_net = first_port.positive.net
            return_net = first_port.negative.net
            if (
                signal_net == return_net
                or last_port.positive.net != signal_net
                or last_port.negative.net != return_net
            ):
                raise _ReturnProjectionUnavailable("incompatible-ports", "ports")
            positive_pins = (first_port.positive.authored, last_port.positive.authored)
            matches = [
                (index, route)
                for index, route in enumerate(board.routing.routes)
                if route.net == signal_net
                and {route.start_pin, route.end_pin} == set(positive_pins)
            ]
            if len(matches) > 1:
                raise _ReturnProjectionUnavailable("ambiguous-route", "routing.routes")
            if not matches:
                raise _ReturnProjectionUnavailable("route-not-found", "routing.routes")
            route_index, route = matches[0]
            route_field = f"routing.routes[index={route_index}]"
            if (
                board.units.name != "mm"
                or route.layer != "TOP"
                or len(route.segments) != 1
                or not isinstance(route.segments[0].geometry, Line)
            ):
                raise _ReturnProjectionUnavailable("unsupported-route", route_field)
            segment = route.segments[0]
            route_start = segment.geometry.start
            route_end = segment.geometry.end
            if route_start.y != route_end.y or route_start.x == route_end.x:
                raise _ReturnProjectionUnavailable("unsupported-route", route_field)
            start, end = (
                (route_start, route_end)
                if route.start_pin == positive_pins[0]
                else (route_end, route_start)
            )
            y = start.y
            outline_rows = [
                (index, item)
                for index, item in enumerate(board.drawing.geometry)
                if item.role is board_model.MechanicalRole.DESIGN_OUTLINE
            ]
            if len(outline_rows) != 1:
                raise _ReturnProjectionUnavailable("unsupported-outline", "drawing.geometry")
            outline_index, outline = outline_rows[0]
            outline_field = f"drawing.geometry[index={outline_index}]"
            outline_bounds = _projection_bounds(outline.geometry, outline_field)
            left, bottom, right, top = outline_bounds
            route_low, route_high = sorted((start.x, end.x))
            if y in (bottom, top) or route_low < left or route_high > right or not bottom < y < top:
                raise _ReturnProjectionUnavailable("route-outside-outline", outline_field)

            stacks = {item.name: item.layers for item in board.technology.effective_stackups}
            primary = stacks.get("PRIMARY")
            if primary is None:
                raise _ReturnProjectionUnavailable("primary-stackup-missing", "technology.stackups")
            zones: list[tuple[tuple[Decimal, Decimal] | None, board_model.Zone, int]] = []
            for index, zone in enumerate(board.technology.zones):
                field = f"technology.zones[index={index}]"
                zone_bounds = _projection_bounds(zone.boundary, field)
                span = _projection_cross_section(zone_bounds, y, start.x, end.x, field)
                zones.append((span, zone, index))
            active_zones = [
                (span, zone, index)
                for span, zone, index in zones
                if span is not None and max(route_low, span[0]) < min(route_high, span[1])
            ]
            for first_index, (first_span, _, _) in enumerate(active_zones):
                for second_span, _, _ in active_zones[first_index + 1 :]:
                    if max(route_low, first_span[0], second_span[0]) < min(
                        route_high, first_span[1], second_span[1]
                    ):
                        raise _ReturnProjectionUnavailable("ambiguous-stackup", "technology.zones")

            canonical_indexes = continuity.copper_indexes(board)
            return_shapes = [
                (canonical_indexes[index], shape)
                for index, shape in enumerate(board.copper.shapes)
                if shape.net == return_net
            ]
            return_shapes.sort(key=lambda item: item[0])
            layers = {shape.layer for _, shape in return_shapes}
            if len(layers) > 1:
                raise _ReturnProjectionUnavailable("ambiguous-return-layer", "copper.shapes")
            if not return_shapes:
                raise _ReturnProjectionUnavailable("return-copper-missing", "copper.shapes")
            (return_layer,) = layers
            copper: list[
                tuple[
                    str,
                    tuple[Decimal, Decimal] | None,
                    tuple[tuple[tuple[Decimal, Decimal] | None, str], ...],
                ]
            ] = []
            bounds: list[tuple[Decimal, Decimal] | None] = [span for span, _, _ in zones]
            for index, shape in return_shapes:
                shape_field = f"copper.shapes[index={index}]"
                if (
                    shape.kind is not board_model.ShapeKind.STATIC
                    or shape.parameters is not None
                    or shape.priority is not None
                ):
                    raise _ReturnProjectionUnavailable("unsupported-geometry", shape_field)
                outer_bounds = _projection_bounds(shape.boundary, shape_field)
                outer = _projection_cross_section(outer_bounds, y, start.x, end.x, shape_field)
                voids: list[tuple[tuple[Decimal, Decimal] | None, str]] = []
                for void_index, void in enumerate(shape.voids):
                    void_field = f"{shape_field}.voids[index={void_index}]"
                    void_bounds = _projection_bounds(void, void_field)
                    span = _projection_cross_section(void_bounds, y, start.x, end.x, void_field)
                    voids.append((span, void_field))
                    bounds.append(span)
                copper.append((shape_field, outer, tuple(voids)))
                bounds.append(outer)

            def interval_facts(x: Decimal) -> dict[str, object]:
                local_zones = [
                    (zone, index)
                    for span, zone, index in zones
                    if span is not None and span[0] < x < span[1]
                ]
                zone, _ = local_zones[0] if local_zones else (None, None)
                stackup_name = zone.stackup if zone is not None else "PRIMARY"
                stackup_layers = stacks.get(stackup_name)
                if stackup_layers is None:
                    raise _ReturnProjectionUnavailable(
                        "unknown-stackup", f"technology.zones[index={local_zones[0][1]}]"
                    )
                facts: dict[str, object] = {
                    "stackup": stackup_name,
                    "state": "uncovered",
                    "copper": [],
                    "openings": [],
                }
                if zone is not None and zone.name is not None:
                    facts["zone"] = zone.name
                if return_layer not in stackup_layers:
                    facts["state"] = "layer-absent"
                    return facts
                contributors: list[str] = []
                openings: list[str] = []
                for selector, outer, voids in copper:
                    if outer is None or not outer[0] < x < outer[1]:
                        continue
                    active_voids = [
                        void_field
                        for span, void_field in voids
                        if span is not None and span[0] < x < span[1]
                    ]
                    if active_voids:
                        openings.extend(active_voids)
                    else:
                        contributors.append(selector)
                facts["copper"] = contributors
                facts["openings"] = openings
                facts["state"] = (
                    "covered" if contributors else "opening" if openings else "uncovered"
                )
                return facts

            intervals = _projection_partition(start.x, end.x, y, tuple(bounds), interval_facts)
            lengths = {
                name: Decimal(0) for name in ("covered", "opening", "layer-absent", "uncovered")
            }
            for interval in intervals:
                interval_start = cast(list[Decimal], interval["from"])
                interval_end = cast(list[Decimal], interval["to"])
                lengths[str(interval["state"])] += abs(interval_end[0] - interval_start[0])

            board_net = next(net for net in board.logical.nets if net.name == signal_net)
            physical_class = board_net.classes.physical
            csets = {item.name: item for item in board.constraints.csets}
            region_spans: list[
                tuple[
                    tuple[Decimal, Decimal] | None,
                    board_model.Region,
                    board_model.RegionClassRule,
                    Decimal,
                ]
            ] = []
            for region in board.constraints.regions:
                matching_rules = [
                    rule
                    for rule in region.class_rules
                    if rule.domain is board_model.NetClassDomain.PHYSICAL
                    and rule.class_name == physical_class
                ]
                if not matching_rules:
                    continue
                if len(region.shapes) != 1:
                    raise _ReturnProjectionUnavailable(
                        "unsupported-geometry", f"constraints.regions[{region.name}].shapes"
                    )
                shape = region.shapes[0]
                region_field = f"constraints.regions[{region.name}]"
                if shape.layer != "CONSTRAINT REGION/OUTER_LAYERS":
                    raise _ReturnProjectionUnavailable(
                        "unsupported-geometry", f"{region_field}.shapes[index=0].layer"
                    )
                span = _projection_cross_section(
                    _projection_bounds(shape.geometry, f"{region_field}.shapes[index=0]"),
                    y,
                    start.x,
                    end.x,
                    f"{region_field}.shapes[index=0]",
                )
                for rule in matching_rules:
                    cset = csets.get(rule.cset)
                    if cset is None or cset.family != "physical" or cset.layers:
                        raise _ReturnProjectionUnavailable(
                            "unsupported-width-rule", f"{region_field}.class_rules"
                        )
                    minimum_value = next(
                        (item.value for item in cset.rules if item.name == "width_min"), None
                    )
                    if isinstance(minimum_value, bool) or not isinstance(
                        minimum_value, Decimal | int
                    ):
                        raise _ReturnProjectionUnavailable(
                            "unsupported-width-rule", f"{region_field}.class_rules"
                        )
                    region_spans.append((span, region, rule, Decimal(minimum_value)))

            width = segment.width if segment.width is not None else route.width

            def width_facts(x: Decimal) -> dict[str, object] | None:
                active = sorted(
                    (
                        (region, rule, minimum)
                        for span, region, rule, minimum in region_spans
                        if span is not None and span[0] < x < span[1]
                    ),
                    key=lambda item: (item[0].name.casefold(), item[0].name),
                )
                if not active:
                    return None
                rules = [
                    {
                        "region": region.name,
                        "class": rule.class_name,
                        "cset": rule.cset,
                        "width_min": minimum,
                        "below_minimum": width < minimum,
                    }
                    for region, rule, minimum in active
                ]
                return {"rules": rules, "precedence": "unresolved" if len(rules) > 1 else "single"}

            width_scopes = _projection_partition(
                start.x,
                end.x,
                y,
                tuple(span for span, _, _, _ in region_spans),
                width_facts,
            )
            return table(
                freeze(
                    {
                        "status": "described",
                        "unit": board.units.name,
                        "route": route_field,
                        "signal_net": signal_net,
                        "signal_layer": route.layer,
                        "return_net": return_net,
                        "return_layer": return_layer,
                        "width": width,
                        "intervals": intervals,
                        "lengths": lengths,
                        "width_scopes": width_scopes,
                    }
                )
            )
    except _ReturnProjectionUnavailable as refusal:
        return unavailable(refusal.reason, refusal.field)


def _characterization(
    locator: str,
    path: Path,
    field: str,
    graph: SourceGraph,
) -> DielectricCharacterization:
    try:
        target = graph.locator(locator, path)
        graph.record(str(path), str(target), "ref")
        raw = graph.read_bytes(target)
        document = graph.resolve_table(
            Ref(locator), owner=path, expected_schema="plaineda/dielectric-characterization/1"
        )
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, field),
            diagnostic.remedy or "Restore the declared dielectric characterization source.",
        ) from error
    owner = graph.owner(document, target)
    _fields(document, _CHARACTERIZATION_FIELDS, owner, "")
    material = _text(_required(document, "material", owner), owner, "material")
    temperature = _quantity(
        _required(document, "temperature", owner), owner, "temperature", "temperature"
    )
    interpolation = _text(_required(document, "interpolation", owner), owner, "interpolation")
    if interpolation != "linear-in-frequency":
        _fail(
            "INTERPOLATION_UNSUPPORTED",
            "Only linear-in-frequency dielectric interpolation is supported.",
            owner,
            "interpolation",
            "Choose linear-in-frequency.",
        )
    rows = sequence(_required(document, "points", owner), _location(owner, "points"))
    if len(rows) < 2:
        _fail(
            "CHARACTERIZATION_TOO_FEW_POINTS",
            "A dielectric characterization needs at least two frequency points.",
            owner,
            "points",
        )
    points: list[DielectricPoint] = []
    previous: Decimal | None = None
    for index, raw_point in enumerate(rows):
        point = table(raw_point, _location(owner, f"points[{index}]"))
        prefix = f"points[{index}]"
        _fields(point, _CHARACTERIZATION_POINT_FIELDS, owner, prefix)
        frequency = _quantity(
            _required(point, "frequency", owner, prefix),
            owner,
            f"{prefix}.frequency",
            "frequency",
        )
        if frequency.value <= 0:
            _fail(
                "FREQUENCY_NOT_POSITIVE",
                "Frequencies must be positive.",
                owner,
                f"{prefix}.frequency",
            )
        if previous is not None and frequency.value <= previous:
            code = (
                "DUPLICATE_FREQUENCY" if frequency.value == previous else "FREQUENCY_NOT_ASCENDING"
            )
            _fail(
                code,
                "Dielectric frequencies must be unique and ascending.",
                owner,
                f"{prefix}.frequency",
            )
        permittivity = _decimal(
            _required(point, "relative_permittivity", owner, prefix),
            owner,
            f"{prefix}.relative_permittivity",
        )
        if permittivity <= 0:
            _fail(
                "PERMITTIVITY_NOT_POSITIVE",
                "Relative permittivity must be positive.",
                owner,
                f"{prefix}.relative_permittivity",
            )
        loss = _decimal(
            _required(point, "loss_tangent", owner, prefix), owner, f"{prefix}.loss_tangent"
        )
        if loss < 0:
            _fail(
                "LOSS_TANGENT_NEGATIVE",
                "Loss tangent must be nonnegative.",
                owner,
                f"{prefix}.loss_tangent",
            )
        points.append(DielectricPoint(frequency, permittivity, loss))
        previous = frequency.value
    return DielectricCharacterization(
        target.resolve(),
        locator,
        document,
        material,
        temperature,
        interpolation,
        tuple(points),
        raw,
    )


def _material_binding(
    key: str,
    relation: Table,
    path: Path,
    board: board_model.Board,
    graph: SourceGraph,
    evaluation_frequencies: tuple[Quantity, ...],
) -> BoardMaterialBinding:
    _fields(relation, frozenset({"ref"}), path, f"materials.{key}")
    locator = _text(
        _required(relation, "ref", path, f"materials.{key}"), path, f"materials.{key}.ref"
    )
    characterization = _characterization(locator, path, f"materials.{key}.ref", graph)
    if characterization.material != key:
        _fail(
            "MATERIAL_IDENTITY_MISMATCH",
            f"Characterization material {characterization.material!r} "
            f"does not match Board identity {key!r}.",
            path,
            f"materials.{key}.ref",
            "Bind a characterization whose material identity is declared by the Board.",
        )
    board_material = next((item for item in board.technology.materials if item.name == key), None)
    if board_material is None:
        _fail(
            "MATERIAL_IDENTITY_NOT_FOUND",
            f"Board material identity {key!r} is not declared by the referenced Board.",
            path,
            f"materials.{key}",
            "Use the exact material identity from Board Technology.",
        )
    layers = tuple(
        table(
            freeze(
                {
                    "name": layer.name,
                    "function": layer.function.value,
                    "material": layer.material,
                    **(
                        {"board_scalar": board_material.dielectric_constant}
                        if board_material.dielectric_constant is not None
                        else {}
                    ),
                    **(
                        {"conductivity": layer.conductivity}
                        if layer.conductivity is not None
                        else {}
                    ),
                    **({"frequency": layer.frequency} if layer.frequency is not None else {}),
                    "disposition": "bound" if layer.material == key else "not-selected",
                }
            )
        )
        for layer in board.technology.layers
        if layer.material == key or layer.frequency is not None
    )
    evaluations = tuple(
        _evaluate_characterization(characterization, frequency, path, "sweep")
        for frequency in evaluation_frequencies
        if characterization.points[0].frequency.value
        <= frequency.value
        <= characterization.points[-1].frequency.value
    )
    return BoardMaterialBinding(
        key,
        characterization,
        board_material.dielectric_constant,
        layers,
        evaluations,
    )


def _midpoint(start: Decimal, stop: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 256
        return (start + stop) / 2


def _evaluate_characterization(
    model: DielectricCharacterization,
    frequency: Quantity,
    path: Path,
    location: str,
) -> Table:
    points = model.points
    exact = next((point for point in points if point.frequency.value == frequency.value), None)
    if exact is not None:
        permittivity, loss, method = exact.relative_permittivity, exact.loss_tangent, "exact"
        basis = f"{model.path}:points[{points.index(exact)}]"
    else:
        lower = next(
            (
                point
                for point, upper in zip(points, points[1:], strict=False)
                if point.frequency.value < frequency.value <= upper.frequency.value
            ),
            None,
        )
        if lower is None:
            _fail(
                "MODEL_OUT_OF_RANGE",
                "The requested frequency is outside the characterization.",
                path,
                location,
            )
        upper = next(point for point in points if point.frequency.value > lower.frequency.value)
        with localcontext() as context:
            context.prec = 50
            ratio = (frequency.value - lower.frequency.value) / (
                upper.frequency.value - lower.frequency.value
            )
            permittivity = lower.relative_permittivity + ratio * (
                upper.relative_permittivity - lower.relative_permittivity
            )
            loss = lower.loss_tangent + ratio * (upper.loss_tangent - lower.loss_tangent)
        method = "interpolated"
        basis = f"{model.path}:points[{points.index(lower)}:{points.index(upper)}]"
    return table(
        freeze(
            {
                "frequency": {"value": frequency.value, "unit": frequency.unit},
                "relative_permittivity": permittivity,
                "loss_tangent": loss,
                "evaluation": method,
                "source": str(model.path),
                "model": model.material,
                "basis": basis,
            }
        )
    )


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


def _resolve_board_network(path: Path, graph: SourceGraph) -> BoardNetworkStudy:
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _NETWORK_ROOT_FIELDS, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "board-network":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND", f"Analysis kind {kind!r} is not supported.", path, "kind"
        )
    locator = _text(_required(source, "board", path), path, "board")
    board_path, board_locator, board, nets = _board_and_nets(locator, path, graph)
    selectors = pin_selector_map(board)
    temperature = _quantity(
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
    sweep_start = _quantity(
        _required(sweep, "start", path, "sweep"), path, "sweep.start", "frequency"
    )
    sweep_stop = _quantity(_required(sweep, "stop", path, "sweep"), path, "sweep.stop", "frequency")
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
        impedance = _quantity(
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
            _material_binding(key, raw_binding, path, board, graph, evaluation_frequencies)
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
    )


def resolve_study(path: Path, graph: SourceGraph) -> Study:
    """Dispatch one analysis root while retaining the RC resolver's public API."""
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind == "em-lumped-ports":
        return em_ports.resolve(path, graph, lambda v, p, f: _quantity(v, p, f, "resistance").value)
    if kind == "circuit-transient":
        return _resolve_circuit_study(path, graph)
    if kind == "board-dc-drop":
        return dc.resolve(path, graph)
    if kind == "board-network":
        return _resolve_board_network(path, graph)
    if kind == "thermal-power-map":
        return thermal.resolve(path, graph)
    _fail(
        "UNSUPPORTED_ANALYSIS_KIND",
        f"Analysis kind {kind!r} is not supported by this source slice.",
        path,
        "kind",
        "Choose circuit-transient, board-dc-drop, board-network, thermal-power-map, or "
        "em-lumped-ports.",
    )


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


def _characterization_document(model: DielectricCharacterization) -> Table:
    return table(
        freeze(
            {
                "schema": "plaineda/dielectric-characterization/1",
                "material": model.material,
                "temperature": _quantity_document(model.temperature),
                "interpolation": model.interpolation,
                "points": tuple(
                    {
                        "frequency": _quantity_document(point.frequency),
                        "relative_permittivity": point.relative_permittivity,
                        "loss_tangent": point.loss_tangent,
                    }
                    for point in model.points
                ),
            }
        )
    )


def _network_experiment(study: BoardNetworkStudy) -> Table:
    common = table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "board-network",
                "temperature": _quantity_document(study.temperature),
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
                            "positive": _contact_document(port.positive),
                            "negative": _contact_document(port.negative),
                            "reference_impedance": _quantity_document(port.reference_impedance),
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
                        "start": _quantity_document(study.sweep_start),
                        "stop": _quantity_document(study.sweep_stop),
                        "sampling": study.sampling,
                    }
                )
            ),
        )
        .with_field(
            "materials",
            Table(
                tuple(
                    (binding.board_material, _characterization_document(binding.characterization))
                    for binding in study.material_bindings
                )
            ),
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
        else _network_experiment(study)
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
        result, dc_issues = dc.inspection(study)
        issues.extend(dc_issues)
    else:
        result = _network_experiment(study).with_field(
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
            if study.temperature.value != model.temperature.value:
                issue(
                    "MODEL_TEMPERATURE_UNCOVERED",
                    "temperature",
                    "The model covers another temperature.",
                    "Use the characterized temperature or bind a matching model.",
                )
            for layer in binding.layers:
                if layer.get("frequency") is not None:
                    issue(
                        "MATERIAL_LAYER_PRECEDENCE_UNDEFINED",
                        "materials." + binding.board_material,
                        "The Board layer frequency setting has no defined model precedence.",
                        "Resolve the layer setting explicitly before physical analysis.",
                    )
            bindings.append(
                (
                    binding.board_material,
                    table(
                        freeze(
                            {
                                "ref": model.locator,
                                "source": str(model.path),
                                "model": _characterization_document(model),
                                **(
                                    {"board_scalar": binding.board_value}
                                    if binding.board_value is not None
                                    else {}
                                ),
                                "disposition": "study model replaces Board scalar",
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
        result = result.with_field("return_projection", _board_return_projection(study))
    result = result.with_field("board", study.board_locator).with_field(
        "board_source", str(study.board_path)
    )
    return result.with_field(
        "readiness", table(freeze({"status": "blocked", "issues": tuple(issues)}))
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    """Adapt one validated typed study to the existing shared application surface."""
    _ = context
    root = graph.document(path)
    if root.get("schema") == port_geometry.SCHEMA:
        geometry = port_geometry.parse(root, path)
        facts = port_geometry.document(geometry)
        return Loaded(
            "analysis",
            root,
            facts,
            graph.snapshot(),
            inspection=port_geometry.document(geometry, sort_faces=False),
        )
    if root.get("schema") == "plaineda/dielectric-characterization/1":
        model = _characterization(path.name, path, "", graph)
        facts = _characterization_document(model)
        return Loaded("analysis", model.document, facts, graph.snapshot(), inspection=facts)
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
    """Explain expanded sink members through the study and Board source owners."""
    if value.graph is None or value.path is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Explanation requires a source closure.")
    graph, owner = value.graph, value.path
    if value.document.get("schema") == port_geometry.SCHEMA:
        return explain(graph, value.document, path, owner)
    study = resolve_study(owner, graph)
    if isinstance(study, BoardDcDropStudy):
        return dc.provenance(study, owner, graph, path)
    if isinstance(study, EmLumpedPortsStudy):
        return em_ports.provenance(study, graph, path)
    if isinstance(study, ThermalPowerMapStudy):
        return thermal.provenance(study, owner, graph, value.display, path)
    return explain(graph, graph.document(owner), path, owner)


def summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    document = value.display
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
            network_continuity = table(document.require("continuity"))
            for raw in sequence(document.require("ports")):
                port = table(raw)
                rows.append(
                    (
                        str(port.require("name")),
                        describe_pair(port)
                        + ", "
                        + describe_quantity(port.require("reference_impedance")),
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
                contacts = tuple(
                    str(contact) for contact in sequence(return_path.require("contacts"))
                )
                status = str(return_path.require("status"))
                detail = status
                if status == "connected":
                    path_owners = tuple(
                        str(owner) for owner in sequence(return_path.require("path"))
                    )
                    detail += ": " + " → ".join(path_owners)
                elif return_path.get("reason") is not None:
                    detail += " (" + str(return_path.require("reason")) + ")"
                terminal_value = return_path.get("terminals")
                contact_details: list[str] = []
                if terminal_value is not None:
                    for raw_terminal in sequence(terminal_value):
                        terminal = table(raw_terminal)
                        contact = str(terminal.require("contact"))
                        top_vias = tuple(
                            str(owner) for owner in sequence(terminal.require("top_vias"))
                        )
                        landings = tuple(
                            table(raw_landing)
                            for raw_landing in sequence(terminal.require("landings"))
                        )
                        if top_vias:
                            contact_details.append(contact + " TOP via " + ", ".join(top_vias))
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
                        suffix += "; unresolved: " + ", ".join(
                            str(field) for field in sequence(fields)
                        )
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
                else:
                    ports = tuple(table(raw) for raw in sequence(document.require("ports")))
                    first_positive = table(ports[0].require("positive"))
                    last_positive = table(ports[-1].require("positive"))
                    rows.append(
                        (
                            "Return projection",
                            str(projection.require("signal_net"))
                            + "/"
                            + str(projection.require("signal_layer"))
                            + " from "
                            + str(first_positive.require("contact"))
                            + " to "
                            + str(last_positive.require("contact"))
                            + "; return "
                            + str(projection.require("return_net"))
                            + "/"
                            + str(projection.require("return_layer"))
                            + "; drawn width "
                            + str(projection.require("width"))
                            + " "
                            + str(projection.require("unit")),
                        )
                    )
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
                        openings = tuple(
                            str(item) for item in sequence(interval.require("openings"))
                        )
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
                                + str(start_point[0])
                                + " to "
                                + str(end_point[0])
                                + " "
                                + str(projection.require("unit"))
                                + ": "
                                + cause,
                            )
                        )
                    for raw_scope in sequence(projection.require("width_scopes")):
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
                                + (" (below)" if rule.require("below_minimum") else "")
                            )
                        rows.append(
                            (
                                "Width scope",
                                str(start_point[0])
                                + " to "
                                + str(end_point[0])
                                + " "
                                + str(projection.require("unit"))
                                + ": "
                                + "; ".join(owners)
                                + "; precedence "
                                + str(scope.require("precedence")),
                            )
                        )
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
            (
                SourceType(SCHEMA),
                SourceType("plaineda/dielectric-characterization/1"),
                SourceType(port_geometry.SCHEMA),
            ),
            load,
            build=build,
            extract=extract,
            native_inputs=(".cir",),
            native_outputs=(".cir",),
            manifests=("study.toml",),
            summary=summary,
            provenance=provenance,
            reference=provide,
        ),
    )
