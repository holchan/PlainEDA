"""Project an ordered two-port route over declared Board geometry."""

from collections.abc import Callable, Iterator
from decimal import Decimal, localcontext
from pathlib import Path
from typing import cast

from plaineda.analysis import continuity
from plaineda.analysis.model import BoardNetworkStudy
from plaineda.board import model as board_model
from plaineda.board.source_selectors import route_positions, void_positions
from plaineda.board.validation import cset_scopes
from plaineda.core.composition import lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table, text
from plaineda.core.geometry import Geometry, Line
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph, source
from plaineda.core.values import number


class _ReturnProjectionUnavailable(Exception):
    def __init__(self, reason: str, field: str) -> None:
        super().__init__(reason, field)
        self.reason = reason
        self.field = field


def _source_route_path(study: BoardNetworkStudy) -> tuple[str, ...]:
    first_port, last_port = study.ports
    positive_pins = (first_port.positive.authored, last_port.positive.authored)
    matches = [
        index
        for index, route in enumerate(study.board.routing.routes)
        if route.net == first_port.positive.net
        and {route.start_pin, route.end_pin} == set(positive_pins)
    ]
    if len(matches) != 1:
        raise PlainEDAError(
            "FIELD_NOT_FOUND", "The projected route has no unique authored Board row."
        )
    return ("routing", f"routes[index={matches[0]}]")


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


def _projection_axis(start: tuple[Value, ...], end: tuple[Value, ...], field: str) -> int:
    if start[1] == end[1] and start[0] != end[0]:
        return 0
    if start[0] == end[0] and start[1] != end[1]:
        return 1
    raise _ReturnProjectionUnavailable("unsupported-route", field)


def _projection_point(value: Decimal, fixed: Decimal, axis: int) -> list[Decimal]:
    return [value, fixed] if axis == 0 else [fixed, value]


def _projection_cross_section(
    bounds: tuple[Decimal, Decimal, Decimal, Decimal],
    fixed: Decimal,
    route_start: Decimal,
    route_end: Decimal,
    field: str,
    axis: int,
) -> tuple[Decimal, Decimal] | None:
    low, high = bounds[axis], bounds[axis + 2]
    cross_low, cross_high = bounds[1 - axis], bounds[3 - axis]
    route_low, route_high = sorted((route_start, route_end))
    if fixed in (cross_low, cross_high):
        if max(low, route_low) < min(high, route_high):
            raise _ReturnProjectionUnavailable("boundary-coincidence", field)
        return None
    return (low, high) if cross_low < fixed < cross_high else None


def _projection_partition(
    start: Decimal,
    end: Decimal,
    fixed: Decimal,
    bounds: tuple[tuple[Decimal, Decimal] | None, ...],
    describe: Callable[[Decimal], dict[str, object] | None],
    axis: int,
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
        if rows and facts == previous and rows[-1]["to"] == _projection_point(left, fixed, axis):
            rows[-1]["to"] = _projection_point(right, fixed, axis)
        else:
            rows.append(
                {
                    "from": _projection_point(left, fixed, axis),
                    "to": _projection_point(right, fixed, axis),
                    **facts,
                }
            )
        previous = facts
    return rows


def _width_scopes(
    board: board_model.Board,
    route: board_model.Route,
    start_value: Decimal,
    end_value: Decimal,
    fixed: Decimal,
    axis: int,
    width: Decimal,
    varying: bool,
) -> dict[str, object]:
    try:
        board_net = next(net for net in board.logical.nets if net.name == route.net)
        physical_class = board_net.classes.physical
        csets = {
            item.source.name: item
            for item in cset_scopes(board)
            if item.source.family == "physical"
        }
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
            applicable: list[tuple[board_model.RegionClassRule, Decimal]] = []
            for rule in matching_rules:
                cset = csets[rule.cset]
                minimum = next(
                    (
                        item.value
                        for item in cset.values_for(route.layer)
                        if item.name == "width_min"
                    ),
                    None,
                )
                if minimum is not None:
                    applicable.append((rule, number(minimum)))
            if not applicable:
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
                fixed,
                start_value,
                end_value,
                f"{region_field}.shapes[index=0]",
                axis,
            )
            for rule, minimum in applicable:
                region_spans.append((span, region, rule, minimum))

        def width_facts(coordinate: Decimal) -> dict[str, object] | None:
            active = sorted(
                (
                    (region, rule, minimum)
                    for span, region, rule, minimum in region_spans
                    if span is not None and span[0] < coordinate < span[1]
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
                    **({} if varying else {"below_minimum": width < minimum}),
                }
                for region, rule, minimum in active
            ]
            return {"rules": rules, "precedence": "unresolved" if len(rules) > 1 else "single"}

        width_scopes = _projection_partition(
            start_value,
            end_value,
            fixed,
            tuple(span for span, _, _, _ in region_spans),
            width_facts,
            axis,
        )
        return {"width_scopes": width_scopes}
    except _ReturnProjectionUnavailable as refusal:
        return {"width_scope_limitation": {"reason": refusal.reason, "field": refusal.field}}


def inspect(study: BoardNetworkStudy) -> Table:
    """Project only an explicitly anchored axis-aligned route across rectangular sources."""

    signal: dict[str, object] = {}

    def unavailable(reason: str, field: str) -> Table:
        return table(
            freeze({"status": "unavailable", "reason": reason, "field": field, **signal})
        )

    try:
        with localcontext() as context:
            context.prec = max(context.prec, 200)
            board = study.board
            first_port, last_port = study.ports
            signal_net = first_port.positive.net
            return_net = first_port.negative.net
            if last_port.positive.net != signal_net:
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
            source_route_index, route = matches[0]
            displayed_route_index = route_positions(board).get(source_route_index)
            if displayed_route_index is None:
                raise _ReturnProjectionUnavailable("unsupported-route", "routing.routes")
            route_field = f"routing.routes[index={displayed_route_index}]"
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
            axis = _projection_axis(
                (route_start.x, route_start.y), (route_end.x, route_end.y), route_field
            )
            start, end = (
                (route_start, route_end)
                if route.start_pin == positive_pins[0]
                else (route_end, route_start)
            )
            start_value = (start.x, start.y)[axis]
            end_value = (end.x, end.y)[axis]
            fixed = (start.x, start.y)[1 - axis]
            width = segment.width if segment.width is not None else route.width
            varying = segment.taper is not None and segment.taper.end_width != width
            width_scopes = _width_scopes(
                board, route, start_value, end_value, fixed, axis, width, varying
            )
            signal = {
                "unit": board.units.name,
                "route": route_field,
                "signal_net": signal_net,
                "signal_layer": route.layer,
                **(
                    {
                        "width_limitation": {
                            "reason": "variable-width",
                            "field": f"{route_field}.segments[index=0].taper",
                        }
                    }
                    if varying
                    else {"width": width}
                ),
                **width_scopes,
            }
            if signal_net == return_net or last_port.negative.net != return_net:
                raise _ReturnProjectionUnavailable("incompatible-ports", "ports")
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
            low, high = outline_bounds[axis], outline_bounds[axis + 2]
            cross_low, cross_high = outline_bounds[1 - axis], outline_bounds[3 - axis]
            route_low, route_high = sorted((start_value, end_value))
            if route_low < low or route_high > high or not cross_low < fixed < cross_high:
                raise _ReturnProjectionUnavailable("route-outside-outline", outline_field)

            stacks = {item.name: item.layers for item in board.technology.effective_stackups}
            primary = stacks.get("PRIMARY")
            if primary is None:
                raise _ReturnProjectionUnavailable("primary-stackup-missing", "technology.stackups")
            zones: list[tuple[tuple[Decimal, Decimal] | None, board_model.Zone, int]] = []
            for index, zone in enumerate(board.technology.zones):
                field = f"technology.zones[index={index}]"
                zone_bounds = _projection_bounds(zone.boundary, field)
                span = _projection_cross_section(
                    zone_bounds, fixed, start_value, end_value, field, axis
                )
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

            def active_stackup(
                coordinate: Decimal,
            ) -> tuple[str, tuple[str, ...], board_model.Zone | None]:
                local_zones = [
                    (zone, index)
                    for span, zone, index in zones
                    if span is not None and span[0] < coordinate < span[1]
                ]
                zone, _ = local_zones[0] if local_zones else (None, None)
                name = zone.stackup if zone is not None else "PRIMARY"
                layers = stacks.get(name)
                if layers is None:
                    raise _ReturnProjectionUnavailable(
                        "unknown-stackup", f"technology.zones[index={local_zones[0][1]}]"
                    )
                return name, layers, zone

            def check_signal_layer(coordinate: Decimal) -> None:
                name, layers, _ = active_stackup(coordinate)
                if route.layer not in layers:
                    raise _ReturnProjectionUnavailable(
                        "signal-layer-absent",
                        f"technology.stackups[name={canonical_json(name)}].layers",
                    )

            _projection_partition(
                start_value,
                end_value,
                fixed,
                tuple(span for span, _, _ in zones),
                check_signal_layer,
                axis,
            )
            conducting_layers = {
                layer.name
                for layer in board.technology.effective_layers
                if layer.function
                in (board_model.LayerFunction.SIGNAL, board_model.LayerFunction.PLANE)
            }
            canonical_indexes = continuity.copper_indexes(board)
            return_shapes = [
                (canonical_indexes[index], index, shape)
                for index, shape in enumerate(board.copper.shapes)
                if shape.net == return_net and shape.layer in conducting_layers
            ]
            if not return_shapes:
                raise _ReturnProjectionUnavailable("return-copper-missing", "copper.shapes")
            return_shapes = [item for item in return_shapes if item[2].layer != route.layer]
            if not return_shapes:
                raise _ReturnProjectionUnavailable("coplanar-return-only", "copper.shapes")
            return_shapes.sort(key=lambda item: item[0])
            layers = {shape.layer for _, _, shape in return_shapes}
            if len(layers) > 1:
                raise _ReturnProjectionUnavailable("ambiguous-return-layer", "copper.shapes")
            (return_layer,) = layers
            copper: list[
                tuple[
                    str,
                    tuple[Decimal, Decimal] | None,
                    tuple[tuple[tuple[Decimal, Decimal] | None, str], ...],
                ]
            ] = []
            bounds: list[tuple[Decimal, Decimal] | None] = [span for span, _, _ in zones]
            for index, source_shape_index, shape in return_shapes:
                shape_field = f"copper.shapes[index={index}]"
                if (
                    shape.kind is not board_model.ShapeKind.STATIC
                    or shape.parameters is not None
                    or shape.priority is not None
                ):
                    raise _ReturnProjectionUnavailable("unsupported-geometry", shape_field)
                outer_bounds = _projection_bounds(shape.boundary, shape_field)
                outer = _projection_cross_section(
                    outer_bounds, fixed, start_value, end_value, shape_field, axis
                )
                voids: list[tuple[tuple[Decimal, Decimal] | None, str]] = []
                displayed_void_indexes = void_positions(board, source_shape_index)
                for void_index, void in enumerate(shape.voids):
                    displayed_void_index = displayed_void_indexes.get(void_index)
                    if displayed_void_index is None:
                        raise _ReturnProjectionUnavailable("unsupported-geometry", shape_field)
                    void_field = f"{shape_field}.voids[index={displayed_void_index}]"
                    void_bounds = _projection_bounds(void, void_field)
                    span = _projection_cross_section(
                        void_bounds, fixed, start_value, end_value, void_field, axis
                    )
                    voids.append((span, void_field))
                    bounds.append(span)
                copper.append((shape_field, outer, tuple(voids)))
                bounds.append(outer)

            def interval_facts(coordinate: Decimal) -> dict[str, object]:
                stackup_name, stackup_layers, zone = active_stackup(coordinate)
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
                    if outer is None or not outer[0] < coordinate < outer[1]:
                        continue
                    active_voids = [
                        void_field
                        for span, void_field in voids
                        if span is not None and span[0] < coordinate < span[1]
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

            intervals = _projection_partition(
                start_value, end_value, fixed, tuple(bounds), interval_facts, axis
            )
            lengths = {
                name: Decimal(0) for name in ("covered", "opening", "layer-absent", "uncovered")
            }
            for interval in intervals:
                interval_start = cast(list[Decimal], interval["from"])
                interval_end = cast(list[Decimal], interval["to"])
                lengths[str(interval["state"])] += abs(interval_end[axis] - interval_start[axis])

            return table(
                freeze(
                    {
                        "status": "described",
                        **signal,
                        "return_net": return_net,
                        "return_layer": return_layer,
                        "intervals": intervals,
                        "lengths": lengths,
                    }
                )
            )
    except _ReturnProjectionUnavailable as refusal:
        return unavailable(refusal.reason, refusal.field)


def _boundaries(
    study: BoardNetworkStudy, adjacent: tuple[Table, ...]
) -> Iterator[tuple[tuple[str, ...], Geometry]]:
    stacks = {(row.get("stackup"), row.get("zone")) for row in adjacent}
    if len(stacks) > 1:
        for index, zone in enumerate(study.board.technology.zones):
            assignment = (zone.stackup, zone.name)
            if assignment != ("PRIMARY", None) and assignment in stacks:
                yield ("technology", f"zones[index={index}]", "boundary"), zone.boundary

    visible = {
        text(item)
        for row in adjacent
        for key in ("copper", "openings")
        for item in sequence(row.require(key))
    }
    for index, canonical in continuity.copper_indexes(study.board).items():
        shape = study.board.copper.shapes[index]
        selector = f"copper.shapes[index={canonical}]"
        path = ("copper", f"shapes[index={index}]")
        if selector in visible or any(item.startswith(selector + ".") for item in visible):
            yield (*path, "boundary"), shape.boundary
        displayed_void_indexes = void_positions(study.board, index)
        for void_index, void in enumerate(shape.voids):
            displayed_key = f"voids[index={displayed_void_indexes[void_index]}]"
            if f"{selector}.{displayed_key}" in visible:
                yield (*path, f"voids[index={void_index}]"), void


def _edge_points(raw: Table, coordinate: Value, axis: int) -> Iterator[tuple[str, ...]]:
    """Identify the authored fields defining this rectangle edge."""
    if raw.require("type") == "rectangle":
        yield ("origin",)
        if sequence(raw.require("origin"))[axis] != coordinate:
            yield ("size",)
        return
    compact = raw.get("start") is not None
    if compact and sequence(raw.require("start"))[axis] == coordinate:
        yield ("start",)
    for index, entry in enumerate(sequence(raw.require("segments"))):
        segment = table(entry)
        for key in ("to",) if compact else ("start", "end"):
            if sequence(segment.require(key))[axis] == coordinate:
                yield f"segments[index={index}]", key


def _raw_field(graph: SourceGraph, board: Path, path: tuple[str, ...]) -> Table:
    root = graph.resolve_table(board, allow_compose=False)
    declaration = table(root.require(path[0]))
    section = graph.resolve_table(source(declaration), owner=graph.owner(declaration, board))
    return table(lookup(section, path[1:]))


def _scope_boundaries(
    study: BoardNetworkStudy, graph: SourceGraph, adjacent: tuple[Table, ...]
) -> Iterator[tuple[tuple[str, ...], Geometry]]:
    changed: set[str] = set()
    for row in adjacent:
        changed.symmetric_difference_update(
            {text(table(rule).require("region")) for rule in sequence(row.require("rules"))}
        )
    for region in study.board.constraints.regions:
        if region.name in changed:
            path = ("constraints", f"regions[name={canonical_json(region.name)}]")
            raw = _raw_field(graph, study.board_path, path)
            suffix = (
                ("shapes[index=0]", "geometry") if raw.get("shapes") is not None else ("boundary",)
            )
            yield (*path, *suffix), region.shapes[0].geometry


def endpoint(
    study: BoardNetworkStudy,
    graph: SourceGraph,
    projection: Table,
    point: tuple[Value, ...],
    collection: str,
) -> tuple[Provenance, ...]:
    board, owner = study.board_path, study.path

    def board_field(path: tuple[str, ...]) -> tuple[Provenance, ...]:
        return explain(graph, graph.document(board), path, board)

    origins = list(explain(graph, graph.document(owner), ("board",), owner))
    route_path = _source_route_path(study)
    route = _raw_field(graph, board, route_path)
    start = ("start",)
    end = ("segments[index=0]", "to")
    for coordinate_path, anchor in ((start, "start_pin"), (end, "end_pin")):
        if point == lookup(route, coordinate_path):
            pin = route.require(anchor)
            port = next(i for i, p in enumerate(study.ports) if p.positive.authored == pin)
            origins.extend(
                explain(graph, graph.document(owner), (f"ports[index={port}]", "positive"), owner)
            )
            origins.extend(board_field((*route_path, anchor)))
            origins.extend(board_field((*route_path, *coordinate_path)))
            if collection == "intervals":
                return tuple(dict.fromkeys(origins))
            break
    else:
        for coordinate_path in (start, end):
            origins.extend(board_field((*route_path, *coordinate_path)))
    adjacent = tuple(
        row
        for row in map(table, sequence(projection.require(collection)))
        if point in (row.require("from"), row.require("to"))
    )
    axis = _projection_axis(
        sequence(lookup(route, start)),
        sequence(lookup(route, end)),
        text(projection.require("route")),
    )
    coordinate, fixed = number(point[axis]), number(point[1 - axis])
    boundaries = (
        _scope_boundaries(study, graph, adjacent)
        if collection == "width_scopes"
        else _boundaries(study, adjacent)
    )
    for path, geometry in boundaries:
        if isinstance(geometry, GeometryPath) and any(
            (segment.start.x, segment.start.y)[axis]
            == coordinate
            == (segment.end.x, segment.end.y)[axis]
            and min(
                (segment.start.x, segment.start.y)[1 - axis],
                (segment.end.x, segment.end.y)[1 - axis],
            )
            < fixed
            < max(
                (segment.start.x, segment.start.y)[1 - axis],
                (segment.end.x, segment.end.y)[1 - axis],
            )
            for segment in geometry.segments
        ):
            for suffix in _edge_points(_raw_field(graph, board, path), coordinate, axis):
                origins.extend(board_field((*path, *suffix)))
    return tuple(dict.fromkeys(origins))


def width_origins(
    study: BoardNetworkStudy, graph: SourceGraph, projection: Table, rule: Table | None, field: str
) -> tuple[Provenance, ...]:
    board = study.board_path
    paths: list[tuple[str, ...]] = []
    if rule is not None:
        region_key = f"regions[name={canonical_json(rule.require('region'))}]"
        region_path = ("constraints", region_key)
        region = _raw_field(graph, board, region_path)
        class_name, cset_name = rule.require("class"), rule.require("cset")
        for index, row in enumerate(map(table, sequence(region.require("class_rules")))):
            spelling = "class" if row.get("class") is not None else "class_name"
            if row.require("domain") == "physical" and row.require(spelling) == class_name:
                relation = (*region_path, f"class_rules[index={index}]")
                break
        else:
            raise PlainEDAError(
                "FIELD_NOT_FOUND", "The selected Region-Class rule is absent.", region_key
            )
        constraints = _raw_field(graph, board, ("constraints",))
        csets = [table(r) for r in sequence(constraints.require("csets"))]
        matches = [(i, r) for i, r in enumerate(csets) if r.require("name") == cset_name]
        index = next(i for i, r in matches if r.require("family") == "physical")
        cset_key = (
            f"csets[name={canonical_json(cset_name)}]"
            if len(matches) == 1
            else f"csets[index={index}]"
        )
        cset = ("constraints", cset_key)
        declaration = next(r for i, r in matches if i == index)
        minimum_path = (*cset, "rules", "width_min")
        for group_index, raw_group in enumerate(sequence(declaration.get("layers", ()))):
            group = table(raw_group)
            if projection.require("signal_layer") in sequence(group.require("names")) and (
                group.get("width_min") is not None
            ):
                group_path = (*cset, f"layers[index={group_index}]")
                paths.append((*group_path, "names"))
                minimum_path = (*group_path, "width_min")
                break
        net = f"nets[name={canonical_json(projection.require('signal_net'))}]"
        paths.extend(
            [
                ("logical", net, "classes", "physical"),
                (*region_path, "name"),
                (*relation, "domain"),
                (*relation, spelling),
                (*relation, "cset"),
                (*cset, "family"),
                (*cset, "name"),
                minimum_path,
                (*_source_route_path(study), "layer"),
            ]
        )
    if field in {"width", "below_minimum"}:
        route = _source_route_path(study)
        segment = (*route, "segments[index=0]")
        explicit = _raw_field(graph, board, segment).get("width") is not None
        paths.append((*(segment if explicit else route), "width"))
    origins = list(explain(graph, graph.document(study.path), ("board",), study.path))
    for path in paths:
        origins.extend(explain(graph, graph.document(board), path, board))
    return tuple(dict.fromkeys(origins))
