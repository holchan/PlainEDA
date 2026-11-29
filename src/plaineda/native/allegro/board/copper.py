"""Static and dynamic authored circles/line-and-arc polygons and explicit holes."""

from decimal import Decimal, InvalidOperation

from plaineda.board import model as m
from plaineda.core.boundaries import contains, strictly_contains, supported
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Path, Point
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
        if not strictly_contains(shape.boundary, hole):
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


def connects(point: Point, shape: m.CopperShape) -> bool:
    """Return whether a point reaches positive copper rather than a void."""
    return contains(point, shape.boundary) and not any(
        contains(point, hole) for hole in shape.voids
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
