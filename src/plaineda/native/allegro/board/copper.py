"""Static and dynamic authored circles/line-and-arc polygons and explicit holes."""

from decimal import Decimal, InvalidOperation
from fractions import Fraction

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Path, Point
from plaineda.core.values import Units, decimal_text, number
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.board import property_dictionary
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import NativeObject, NativeValue, Observation
from plaineda.native.allegro.skill import literal, string
from plaineda.native.allegro.voids import circle_path

_DYN_PROP_KEYS = frozenset(
    {
        "DYN_CLEARANCE_OVERSIZE",
        "DYN_THERMAL_CON_TYPE",
        "DYN_THERMAL_GAP",
        "DYN_FIXED_THERMAL_WIDTH",
        "DYN_MAX_THERMAL_CONNS",
        "DYN_FILL_STYLE",
        "DYN_HATCH_PITCH",
        "DYN_ISLAND_AREA_SUPPRESS",
        "DYN_DELETE_ISLANDS",
    }
)


def supported(boundary: object) -> bool:
    return isinstance(boundary, Circle) or (
        isinstance(boundary, Path)
        and boundary.closed
        and all(
            isinstance(segment, Line)
            or isinstance(segment, Arc)
            and _arc_radius_squared(segment) is not None
            for segment in boundary.segments
        )
    )


def conductor_layers(technology: m.BoardTechnology) -> frozenset[str]:
    """Return only explicitly stacked layers whose model owner calls them conductors."""
    layers = {layer.name: layer for layer in technology.effective_layers}
    return frozenset(
        name
        for stackup in technology.effective_stackups
        for name in stackup.layers
        if name in layers
        and layers[name].function in {m.LayerFunction.SIGNAL, m.LayerFunction.PLANE}
    )


def validate(
    shape: m.CopperShape,
    allowed_layers: frozenset[str] = frozenset({"TOP", "BOTTOM"}),
    property_definitions: tuple[m.PropertyDefinition, ...] = (),
) -> None:
    if (
        shape.kind not in {m.ShapeKind.STATIC, m.ShapeKind.DYNAMIC}
        or not supported(shape.boundary)
        or any(not supported(hole) for hole in shape.voids)
        or shape.layer not in allowed_layers
        or (
            shape.kind == m.ShapeKind.STATIC
            and (shape.priority is not None or shape.parameters is not None)
        )
        or (
            shape.kind == m.ShapeKind.DYNAMIC
            and shape.priority is not None
            and (type(shape.priority) is not int or shape.priority < 0)
        )
    ):
        raise PlainEDAError(
            "BOARD_UNSUPPORTED_NATIVE_SLICE",
            "Copper requires circles or closed line/arc boundaries on a declared "
            "conductor; priority and policy overrides require a dynamic shape.",
            "copper.shapes",
        )

    for hole in shape.voids:
        if not _void_contained(shape.boundary, hole):
            raise PlainEDAError(
                "BOARD_INVALID_COPPER_VOID",
                "A copper void must be strictly contained within its parent boundary.",
                "copper.shapes.voids",
            )

    definitions = {item.name.casefold(): item for item in property_definitions}
    for prop in shape.properties:
        definition = definitions.get(prop.name.casefold())
        if (
            definition is None
            or definition.objects != ("shapes",)
            or definition.hidden
            or definition.units
            or definition.minimum is not None
            or definition.maximum is not None
            or not property_dictionary.supported_declaration(
                definition.data_type, definition.objects
            )
            or not property_dictionary.value_matches(definition.data_type, prop.value)
        ):
            raise PlainEDAError(
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
                "Copper properties require a visible, unbounded STRING/INTEGER/REAL "
                "dictionary declared for native shapes.",
                f"copper.shapes[{shape.net},{shape.layer}].properties[{prop.name}]",
            )


def boundary_program(boundary: Circle | Path, units: Units) -> list[str]:
    return (
        circle_path(boundary, Decimal(0), units)
        if isinstance(boundary, Circle)
        else path_program(boundary, Decimal(0), units)
    )


def _dynamic_policy_properties(policy: m.ShapePolicy) -> list[tuple[str, str | int | bool]]:
    rows: list[tuple[str, str | int | bool]] = []
    if policy.clearance is not None:
        rows.append(("DYN_CLEARANCE_OVERSIZE", decimal_text(policy.clearance)))
    if policy.connection is not None:
        rows.append(("DYN_THERMAL_CON_TYPE", policy.connection.value))
    if policy.thermal_gap is not None:
        rows.append(("DYN_THERMAL_GAP", decimal_text(policy.thermal_gap)))
    if policy.thermal_width is not None:
        rows.append(("DYN_FIXED_THERMAL_WIDTH", decimal_text(policy.thermal_width)))
    if policy.thermal_spokes is not None:
        rows.append(("DYN_MAX_THERMAL_CONNS", policy.thermal_spokes))
    if policy.fill is not None:
        rows.append(("DYN_FILL_STYLE", policy.fill.value))
    if policy.hatch_pitch is not None:
        rows.append(("DYN_HATCH_PITCH", decimal_text(policy.hatch_pitch)))
    if policy.minimum_island_area is not None:
        rows.append(("DYN_ISLAND_AREA_SUPPRESS", decimal_text(policy.minimum_island_area)))
    if policy.remove_islands is not None:
        rows.append(("DYN_DELETE_ISLANDS", policy.remove_islands))
    return rows


def plan(
    shape: m.CopperShape,
    units: Units,
    allowed_layers: frozenset[str] = frozenset({"TOP", "BOTTOM"}),
    property_definitions: tuple[m.PropertyDefinition, ...] = (),
) -> tuple[str, ...]:
    validate(shape, allowed_layers, property_definitions)
    lines = boundary_program(shape.boundary, units)
    layer_class = "BOUNDARY" if shape.kind == m.ShapeKind.DYNAMIC else "ETCH"
    lines.extend(
        (
            "(setq pedaOpenShape (axlDBCreateOpenShape pedaPath t "
            f"{string(f'{layer_class}/{shape.layer}')} {string(shape.net)} nil))",
            '(unless pedaOpenShape (error "BOARD_SHAPE_OPEN_FAILED"))',
        )
    )
    for hole in shape.voids:
        lines.extend(boundary_program(hole, units))
        lines.append(
            '(unless (axlDBCreateVoid pedaOpenShape pedaPath) (error "BOARD_VOID_FAILED"))'
        )
    lines.extend(
        (
            "(setq pedaClosedShapeResult (axlDBCreateCloseShape pedaOpenShape t))",
            "(unless (and pedaClosedShapeResult (car pedaClosedShapeResult)) "
            '(error "BOARD_SHAPE_CLOSE_FAILED"))',
        )
    )
    prop_pairs: list[str] = [
        f"(list {string(prop.name)} {literal(prop.value)})" for prop in shape.properties
    ]
    if shape.kind == m.ShapeKind.DYNAMIC and shape.parameters is not None:
        prop_pairs.extend(
            f"(list {string(name)} {literal(val)})"
            for name, val in _dynamic_policy_properties(shape.parameters)
        )
    if prop_pairs:
        assignments = " ".join(prop_pairs)
        lines.append(
            "(unless (axlDBAddProp (list (car pedaClosedShapeResult)) "
            f'(list {assignments})) (error "BOARD_SHAPE_PROPERTIES_FAILED"))'
        )
    if shape.kind == m.ShapeKind.DYNAMIC:
        if shape.priority is not None:
            lines.append(
                "(unless (axlShapeRaisePriority (car pedaClosedShapeResult)) "
                '(error "BOARD_SHAPE_PRIORITY_FAILED"))'
            )
        lines.append("(axlShapeDynamicUpdate (car pedaClosedShapeResult) t)")
    return tuple(lines)


_Rational = Fraction
_Radical = tuple[_Rational, _Rational, _Rational]
_Vector = tuple[_Radical, _Rational]


def _fraction(value: Decimal) -> Fraction:
    return Fraction(value)


def _radical_sign(value: _Radical) -> int:
    """Sign of a + b*sqrt(radicand), using only exact rational comparisons."""
    a, b, radicand = value
    if b == 0 or radicand == 0:
        return (a > 0) - (a < 0)
    if a == 0:
        return (b > 0) - (b < 0)
    if (a > 0) == (b > 0):
        return 1 if a > 0 else -1
    comparison = a * a - b * b * radicand
    if comparison == 0:
        return 0
    if a > 0:
        return 1 if comparison > 0 else -1
    return -1 if comparison > 0 else 1


def _radical_equal(value: _Radical, rational: Fraction) -> bool:
    return _radical_sign((value[0] - rational, value[1], value[2])) == 0


def _cross_sign(first: _Vector, second: _Vector) -> int:
    first_x, first_y = first
    second_x, second_y = second
    if first_x[1] and second_x[1]:
        raise AssertionError("Arc ordering compares one observed point with a rational endpoint.")
    return _radical_sign(
        (
            first_x[0] * second_y - second_x[0] * first_y,
            first_x[1] * second_y - second_x[1] * first_y,
            first_x[2] if first_x[1] else second_x[2],
        )
    )


def _angle_half(vector: _Vector) -> int:
    x, y = vector
    x_sign = _radical_sign(x)
    return 0 if y > 0 or (y == 0 and x_sign >= 0) else 1


def _angle_less(first: _Vector, second: _Vector) -> bool:
    first_half, second_half = _angle_half(first), _angle_half(second)
    return first_half < second_half or (
        first_half == second_half and _cross_sign(first, second) > 0
    )


def _angle_contains(start: _Vector, end: _Vector, candidate: _Vector) -> bool:
    if _angle_less(start, end):
        return not _angle_less(candidate, start) and not _angle_less(end, candidate)
    return not _angle_less(candidate, start) or not _angle_less(end, candidate)


def _arc_radius_squared(arc: Arc) -> Fraction | None:
    start_x, start_y = (
        _fraction(arc.start.x) - _fraction(arc.center.x),
        _fraction(arc.start.y) - _fraction(arc.center.y),
    )
    end_x, end_y = (
        _fraction(arc.end.x) - _fraction(arc.center.x),
        _fraction(arc.end.y) - _fraction(arc.center.y),
    )
    start_radius = start_x * start_x + start_y * start_y
    end_radius = end_x * end_x + end_y * end_y
    return start_radius if start_radius == end_radius else None


def _arc_vectors(arc: Arc) -> tuple[_Vector, _Vector]:
    return (
        (
            (
                _fraction(arc.start.x) - _fraction(arc.center.x),
                Fraction(0),
                Fraction(0),
            ),
            _fraction(arc.start.y) - _fraction(arc.center.y),
        ),
        (
            (
                _fraction(arc.end.x) - _fraction(arc.center.x),
                Fraction(0),
                Fraction(0),
            ),
            _fraction(arc.end.y) - _fraction(arc.center.y),
        ),
    )


def _arc_contains_vector(arc: Arc, candidate: _Vector) -> bool:
    start, end = _arc_vectors(arc)
    if arc.clockwise:
        start, end = end, start
    return _angle_contains(start, end, candidate)


def _point_on_line(point: Point, line: Line) -> bool:
    ax, ay = _fraction(line.start.x), _fraction(line.start.y)
    bx, by = _fraction(line.end.x), _fraction(line.end.y)
    px, py = _fraction(point.x), _fraction(point.y)
    cross = (bx - ax) * (py - ay) - (px - ax) * (by - ay)
    return cross == 0 and min(ax, bx) <= px <= max(ax, bx) and min(ay, by) <= py <= max(ay, by)


def _point_on_arc(point: Point, arc: Arc) -> bool:
    radius_squared = _arc_radius_squared(arc)
    x = _fraction(point.x) - _fraction(arc.center.x)
    y = _fraction(point.y) - _fraction(arc.center.y)
    return (
        radius_squared is not None
        and x * x + y * y == radius_squared
        and _arc_contains_vector(arc, ((x, Fraction(0), Fraction(0)), y))
    )


def _same_arc_point(arc: Arc, x: _Radical, y: Fraction, endpoint: Point) -> bool:
    return y == _fraction(endpoint.y) - _fraction(arc.center.y) and _radical_equal(
        x, _fraction(endpoint.x) - _fraction(arc.center.x)
    )


def _arc_side_at_endpoint(arc: Arc, *, at_start: bool) -> int:
    """Side of the endpoint's y-coordinate immediately inside this arc."""
    endpoint = arc.start if at_start else arc.end
    dx = _fraction(endpoint.x) - _fraction(arc.center.x)
    dy = _fraction(endpoint.y) - _fraction(arc.center.y)
    direction = -1 if arc.clockwise else 1
    tangent = direction * dx
    if tangent == 0:
        return (-dy > 0) - (-dy < 0)
    if not at_start:
        tangent = -tangent
    return (tangent > 0) - (tangent < 0)


def contains(point: Point, boundary: Circle | Path) -> bool:
    """Exact curved winding; boundary points count as copper."""
    if isinstance(boundary, Circle):
        x = _fraction(point.x) - _fraction(boundary.center.x)
        y = _fraction(point.y) - _fraction(boundary.center.y)
        radius = _fraction(boundary.radius)
        return x * x + y * y <= radius * radius
    if not boundary.closed or not supported(boundary):
        return False

    for segment in boundary.segments:
        if isinstance(segment, Line) and _point_on_line(point, segment):
            return True
        if isinstance(segment, Arc) and _point_on_arc(point, segment):
            return True

    winding = 0
    px, py = _fraction(point.x), _fraction(point.y)
    for segment in boundary.segments:
        if isinstance(segment, Line):
            ax, ay = _fraction(segment.start.x), _fraction(segment.start.y)
            bx, by = _fraction(segment.end.x), _fraction(segment.end.y)
            if min(ay, by) < py < max(ay, by):
                cross = (bx - ax) * (py - ay) - (px - ax) * (by - ay)
                if by > ay and cross > 0:
                    winding += 1
                elif by < ay and cross < 0:
                    winding -= 1
            continue

        if not isinstance(segment, Arc):
            return False
        radius_squared = _arc_radius_squared(segment)
        assert radius_squared is not None
        dy = py - _fraction(segment.center.y)
        discriminant = radius_squared - dy * dy
        if discriminant <= 0:
            continue
        for root_sign in (-1, 1):
            radial_x: _Radical = (
                _fraction(segment.center.x),
                Fraction(root_sign),
                discriminant,
            )
            candidate: _Vector = ((Fraction(0), radial_x[1], radial_x[2]), dy)
            if (
                _radical_sign((_fraction(segment.center.x) - px, radial_x[1], discriminant)) <= 0
                or not _arc_contains_vector(segment, candidate)
                or _same_arc_point(segment, radial_x, dy, segment.start)
                or _same_arc_point(segment, radial_x, dy, segment.end)
            ):
                continue
            horizontal_direction = root_sign
            if segment.clockwise:
                horizontal_direction = -horizontal_direction
            winding += horizontal_direction

    # Strict interior intersections omit segment endpoints. Resolve each shared
    # vertex once from the local sides of its incoming and outgoing geometry.
    segments = boundary.segments
    for index, outgoing in enumerate(segments):
        vertex = outgoing.start
        if _fraction(vertex.y) != py or _fraction(vertex.x) <= px:
            continue
        incoming = segments[index - 1]
        if isinstance(incoming, Line):
            incoming_y = _fraction(incoming.start.y) - py
            before = (incoming_y > 0) - (incoming_y < 0)
        elif isinstance(incoming, Arc):
            before = _arc_side_at_endpoint(incoming, at_start=False)
        else:
            return False
        if isinstance(outgoing, Line):
            outgoing_y = _fraction(outgoing.end.y) - py
            after = (outgoing_y > 0) - (outgoing_y < 0)
        elif isinstance(outgoing, Arc):
            after = _arc_side_at_endpoint(outgoing, at_start=True)
        else:
            return False
        if before <= 0 < after:
            winding += 1
        elif after <= 0 < before:
            winding -= 1
    return winding != 0


def connects(point: Point, shape: m.CopperShape) -> bool:
    return contains(point, shape.boundary) and not any(
        contains(point, hole) for hole in shape.voids
    )


def _void_contained(parent: Circle | Path, hole: Circle | Path) -> bool:
    if isinstance(parent, Circle) and isinstance(hole, Circle):
        rp = _fraction(parent.radius)
        rv = _fraction(hole.radius)
        if rv >= rp:
            return False
        dx = _fraction(hole.center.x) - _fraction(parent.center.x)
        dy = _fraction(hole.center.y) - _fraction(parent.center.y)
        return dx * dx + dy * dy <= (rp - rv) * (rp - rv)
    if isinstance(hole, Circle):
        if not contains(hole.center, parent):
            return False
        for dx, dy in (
            (hole.radius, Decimal(0)),
            (-hole.radius, Decimal(0)),
            (Decimal(0), hole.radius),
            (Decimal(0), -hole.radius),
        ):
            if not contains(Point(hole.center.x + dx, hole.center.y + dy), parent):
                return False
        return True
    if isinstance(hole, Path):
        for seg in hole.segments:
            if not contains(seg.start, parent) or not contains(seg.end, parent):
                return False
        return True
    return False


def _parse_decimal(value: NativeValue) -> Decimal | None:
    if isinstance(value, int | Decimal) and not isinstance(value, bool):
        return number(Decimal(value))
    if isinstance(value, str) and value.strip():
        try:
            return number(Decimal(value.strip()))
        except (InvalidOperation, PlainEDAError):
            return None
    return None


def _decode_dynamic_policy(raw_props: NativeValue) -> tuple[m.ShapePolicy | None, NativeValue]:
    if not isinstance(raw_props, tuple):
        return None, raw_props
    dyn: dict[str, NativeValue] = {}
    remaining: list[NativeValue] = []
    for row in raw_props:
        if (
            isinstance(row, tuple)
            and len(row) == 2
            and isinstance(row[0], str)
            and row[0] in _DYN_PROP_KEYS
        ):
            key, val = row[0], row[1]
            if key in dyn and dyn[key] != val:
                raise PlainEDAError(
                    "BOARD_CONFLICTING_DYNAMIC_POLICY_PROPERTY",
                    "Duplicate conflicting dynamic shape policy property.",
                    key,
                )
            dyn[key] = val
            continue
        remaining.append(row)
    if not dyn:
        return None, raw_props

    def req_decimal(key: str) -> Decimal | None:
        if key not in dyn:
            return None
        val = dyn[key]
        if isinstance(val, int | Decimal) and not isinstance(val, bool):
            return number(val)
        if isinstance(val, str) and val.strip():
            try:
                return number(Decimal(val.strip()))
            except (InvalidOperation, PlainEDAError) as exc:
                raise PlainEDAError(
                    "BOARD_INVALID_DYNAMIC_POLICY_VALUE",
                    f"Invalid decimal value for dynamic policy property {key}.",
                    str(val),
                ) from exc
        raise PlainEDAError(
            "BOARD_INVALID_DYNAMIC_POLICY_VALUE",
            f"Invalid decimal value for dynamic policy property {key}.",
            str(val),
        )

    connection: m.Connection | None = None
    if "DYN_THERMAL_CON_TYPE" in dyn:
        conn_raw = dyn["DYN_THERMAL_CON_TYPE"]
        if not isinstance(conn_raw, str) or conn_raw not in {c.value for c in m.Connection}:
            raise PlainEDAError(
                "BOARD_INVALID_DYNAMIC_POLICY_VALUE",
                "Invalid connection type for dynamic policy.",
                str(conn_raw),
            )
        connection = m.Connection(conn_raw)

    fill: m.Fill | None = None
    if "DYN_FILL_STYLE" in dyn:
        fill_raw = dyn["DYN_FILL_STYLE"]
        if not isinstance(fill_raw, str) or fill_raw not in {f.value for f in m.Fill}:
            raise PlainEDAError(
                "BOARD_INVALID_DYNAMIC_POLICY_VALUE",
                "Invalid fill style for dynamic policy.",
                str(fill_raw),
            )
        fill = m.Fill(fill_raw)

    spokes: int | None = None
    if "DYN_MAX_THERMAL_CONNS" in dyn:
        spokes_raw = dyn["DYN_MAX_THERMAL_CONNS"]
        if type(spokes_raw) is not int or not (1 <= spokes_raw <= 64):
            raise PlainEDAError(
                "BOARD_INVALID_DYNAMIC_POLICY_VALUE",
                "Thermal spokes count must be an integer between 1 and 64.",
                str(spokes_raw),
            )
        spokes = spokes_raw

    remove_islands: bool | None = None
    if "DYN_DELETE_ISLANDS" in dyn:
        rem_raw = dyn["DYN_DELETE_ISLANDS"]
        if not isinstance(rem_raw, bool):
            raise PlainEDAError(
                "BOARD_INVALID_DYNAMIC_POLICY_VALUE",
                "delete_islands flag must be a boolean.",
                str(rem_raw),
            )
        remove_islands = rem_raw

    policy = m.ShapePolicy(
        clearance=req_decimal("DYN_CLEARANCE_OVERSIZE"),
        connection=connection,
        thermal_gap=req_decimal("DYN_THERMAL_GAP"),
        thermal_width=req_decimal("DYN_FIXED_THERMAL_WIDTH"),
        thermal_spokes=spokes,
        fill=fill,
        hatch_pitch=req_decimal("DYN_HATCH_PITCH"),
        minimum_island_area=req_decimal("DYN_ISLAND_AREA_SUPPRESS"),
        remove_islands=remove_islands,
    )
    return (
        (None if policy == m.ShapePolicy() else policy),
        (tuple(remaining) if remaining else None),
    )


def read(
    item: NativeObject,
    observed: Observation,
    units: Units,
    net: str,
    allowed_layers: frozenset[str] = frozenset({"TOP", "BOTTOM"}),
    property_definitions: tuple[m.PropertyDefinition, ...] = (),
) -> m.CopperShape:
    boundary = geometry(item, observed, units)
    holes = tuple(
        geometry(hole, observed, units) for hole in related(item.attributes.get("voids"), observed)
    )
    entries = dict(item.attributes.entries)
    layer = entries.get("layer")
    if isinstance(layer, str) and layer.startswith("BOUNDARY/"):
        kind = m.ShapeKind.DYNAMIC
        scope = layer.removeprefix("BOUNDARY/")
    elif isinstance(layer, str) and layer.startswith("ETCH/"):
        scope = layer.removeprefix("ETCH/")
        kind = (
            m.ShapeKind.DYNAMIC
            if entries.get("shapeIsBoundary") is True
            else m.ShapeKind.STATIC
        )
    else:
        raise PlainEDAError("BOARD_UNSUPPORTED_NATIVE_SLICE", "Copper layer is unclassified.")
    raw_priority = entries.get("priority")
    if raw_priority is not None:
        if type(raw_priority) is not int or raw_priority < 0 or isinstance(raw_priority, bool):
            raise PlainEDAError(
                "BOARD_NATIVE_PRIORITY_INVALID",
                f"Dynamic shape priority must be a non-negative integer, got {raw_priority!r}.",
                item.locator,
            )
        if kind == m.ShapeKind.STATIC:
            raise PlainEDAError(
                "BOARD_UNSUPPORTED_NATIVE_SLICE",
                "Static shape cannot declare priority.",
                item.locator,
            )
        priority = raw_priority
    else:
        priority = None
    parameters, user_props = (
        _decode_dynamic_policy(item.properties)
        if kind == m.ShapeKind.DYNAMIC
        else (None, item.properties)
    )
    properties = property_dictionary.read_assignments(
        user_props,
        property_definitions,
        units,
        "shapes",
        f"copper.shapes[{net},{scope}]",
    )
    shape = m.CopperShape(
        net,
        scope,
        boundary,
        kind=kind,
        voids=holes,
        priority=priority,
        parameters=parameters,
        properties=properties,
    )
    validate(shape, allowed_layers, property_definitions)
    return shape
