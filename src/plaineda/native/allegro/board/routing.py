"""A bounded named-net, static circular copper and connected routed-etch slice.

All geometry and net names are authored source. No helper copper, pad, hidden
anchor or native identity is introduced to make a floating route retain its net.
The independent observer is followed by the full residual-state audit.
"""

from dataclasses import replace
from decimal import Decimal

from plaineda.board import constraints as board_constraints
from plaineda.board import model as m
from plaineda.board.source import blank, data, from_data
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Path, Point
from plaineda.core.values import Units
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.board import (
    components,
    connections,
    copper,
    flash,
    property_dictionary,
    stackups,
    technology,
    vias,
)
from plaineda.native.allegro.board import (
    drawing as board_drawing,
)
from plaineda.native.allegro.contacts import numeric, related
from plaineda.native.allegro.electrical import inventory as net_inventory
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import Foreign, NativeObject, NativeValue, Observation
from plaineda.native.allegro.skill import string
from plaineda.native.allegro.source_reader import read_units
from plaineda.native.allegro.voids import circle_path

FUNCTIONS = (
    "axlDBChangeDesignUnits",
    "axlDBCreateNet",
    "axlPathStart",
    "axlPathStartCircle",
    "axlPathLine",
    "axlPathArcCenter",
    "axlDBCreatePath",
    "axlDBCreateOpenShape",
    "axlDBCreateCloseShape",
    "axlDBCreateVoid",
    "axlDBCreateFillet",
    *technology.FUNCTIONS,
    *stackups.FUNCTIONS,
    *vias.FUNCTIONS,
    *components.FUNCTIONS,
    *connections.FUNCTIONS,
)


def unsupported(message: str, location: str = "") -> PlainEDAError:
    return PlainEDAError(
        "BOARD_UNSUPPORTED_NATIVE_SLICE",
        message,
        location,
        "Keep the canonical source; select a profile that supports the required authored state.",
    )


def canonical(board: m.Board) -> m.Board:
    """Use the domain's canonical ordering rather than native insertion/handle order."""
    return from_data(data(board).without("footprints"), footprints=board.footprints)


def _validate_net_width_overrides(board: m.Board) -> None:
    """Constrain local overrides to characterized named-Net Physical width owners."""
    if not board.constraints.overrides:
        return
    if len(board.constraints.overrides) > 1 and any(
        override.values.maximum_width is not None for override in board.constraints.overrides
    ):
        raise unsupported(
            "Multiple local Net overrides are characterized only for minimum_width on each Net.",
            "constraints.overrides",
        )
    if board.constraints.regions:
        raise unsupported(
            "Local Net width overrides with Region rules have uncharacterized precedence.",
            "constraints.overrides",
        )
    folded_nets = [net.name.casefold() for net in board.logical.nets]
    folded_classes = [item.name.casefold() for item in board.constraints.net_classes]
    if len(folded_nets) != len(set(folded_nets)) or len(folded_classes) != len(set(folded_classes)):
        raise unsupported(
            "Local override owners have ambiguous native names.", "constraints.overrides"
        )
    nets = {net.name.casefold(): net for net in board.logical.nets}
    classes = {item.name.casefold(): item for item in board.constraints.net_classes}
    seen: set[tuple[str, m.ConstraintFamily]] = set()
    inherited_owner: tuple[str, str, Decimal] | None = None
    for index, override in enumerate(board.constraints.overrides):
        location = f"constraints.overrides[{index}]"
        values = override.values
        width_values = tuple(
            value for value in (values.minimum_width, values.maximum_width) if value is not None
        )
        if (
            override.family is not m.ConstraintFamily.PHYSICAL
            or not override.target.net
            or not width_values
            or any(value <= 0 for value in width_values)
            or any(
                value is not None
                for value in (
                    values.minimum_spacing,
                    values.minimum_line_to_pad,
                    values.maximum_length,
                    values.minimum_length,
                    values.maximum_delay,
                    values.relative_delay,
                    values.impedance,
                    values.vias,
                )
            )
        ):
            raise unsupported(
                "A local Physical override must contain one or both positive width values on "
                "a named Net.",
                location,
            )
        key = (override.target.net.casefold(), override.family)
        if key in seen:
            raise unsupported("A Net can have only one characterized local override.", location)
        seen.add(key)
        net = nets.get(key[0])
        if net is None:
            raise unsupported("The local override target is not a declared named Net.", location)
        if any((net.csets.physical, net.csets.spacing, net.csets.same_net)):
            raise unsupported(
                "Local override with direct Net CSet assignments has uncharacterized precedence.",
                location,
            )
        if not net.classes.physical:
            raise unsupported(
                "A local override requires a Physical NetClass owner in this profile.", location
            )
        net_class = classes.get(net.classes.physical.casefold())
        if (
            net_class is None
            or net_class.domain is not m.NetClassDomain.PHYSICAL
            or not net_class.cset
        ):
            raise unsupported(
                "The Physical NetClass must own a Physical CSet for inherited comparison.",
                location,
            )
        csets = tuple(
            cset
            for cset in board.constraints.csets
            if cset.name == net_class.cset and cset.family == "physical"
        )
        width_min_rules = (
            tuple(rule for rule in csets[0].rules if rule.name == "width_min")
            if len(csets) == 1
            else ()
        )
        if len(csets) != 1 or csets[0].layers or len(width_min_rules) != 1:
            raise unsupported(
                "The inherited Physical CSet must contain a global width_min rule.",
                f"{location}.target.net={net.name}",
            )
        inherited_minimum = width_min_rules[0].value
        if not isinstance(inherited_minimum, Decimal):
            raise unsupported(
                "The inherited Physical width_min value must be a dimensional value.",
                f"{location}.target.net={net.name}",
            )
        owner = (net_class.name.casefold(), csets[0].name.casefold(), inherited_minimum)
        if inherited_owner is None:
            inherited_owner = owner
        elif owner != inherited_owner:
            raise unsupported(
                "All local width overrides in this profile must share one Physical NetClass "
                "and global width_min CSet.",
                f"{location}.target.net={net.name}",
            )
        if values.maximum_width is not None and values.maximum_width <= inherited_minimum:
            raise unsupported(
                "A local MAX_LINE_WIDTH must be greater than the inherited Physical "
                "width_min value.",
                f"{location}.target.net={net.name}",
            )


def validate(board: m.Board) -> m.Board:
    board = canonical(board)
    board_constraints.require_supported_relations(board)
    allowed = {
        "schema",
        "id",
        "name",
        "units",
        "accuracy",
        "technology",
        "constraints",
        "logical",
        "routing",
        "copper",
        "padstacks",
        "footprints",
        "placement",
        "drawing",
        "properties",
    }
    extra = {name for name, _ in data(board).entries} - allowed
    if extra:
        raise unsupported(
            "This native slice cannot materialize the authored sections.", ", ".join(sorted(extra))
        )
    if (
        replace(
            board.constraints,
            csets=(),
            net_classes=(),
            class_pairs=(),
            modes=(),
            regions=(),
            overrides=(),
        )
        != m.BoardConstraints()
    ):
        raise unsupported(
            "Typed Board constraint values and assignments remain gated.",
            "constraints",
        )
    _validate_net_width_overrides(board)
    if board.properties.values or board.properties.assignments or board.properties.groups:
        raise unsupported(
            "Property assignments and groups remain outside this dictionary-only native slice.",
            "properties",
        )
    if board.logical != m.BoardLogical(
        nets=board.logical.nets,
        diff_pairs=board.logical.diff_pairs,
        net_groups=board.logical.net_groups,
        pin_pairs=board.logical.pin_pairs,
        match_groups=board.logical.match_groups,
        schedules=board.logical.schedules,
        buses=board.logical.buses,
        xnets=board.logical.xnets,
    ):
        raise unsupported(
            "Only named nets, inherited-gap directed DiffPairs, non-overlapping named NetGroups, "
            "ordered Buses of directly named nets, direct-net PinPairs retained by membership-only "
            "MatchGroups, and complete ordered schedules of direct physical pins are "
            "characterized.",
            "logical",
        )
    definitions = {item.name.casefold(): item for item in board.properties.definitions}
    for definition in board.properties.definitions:
        if definition.name.casefold() in property_dictionary.BUILTIN_NET_PROPERTY_TYPES:
            raise unsupported(
                f"{definition.name} is an Allegro built-in Net property and cannot be redeclared "
                "as a user dictionary.",
                f"properties.definitions[{definition.name}]",
            )
    for net in board.logical.nets:
        for prop in net.properties:
            location = f"logical.nets[{net.name}].properties[{prop.name}]"
            definition = definitions.get(prop.name.casefold())
            built_in_type = property_dictionary.BUILTIN_NET_PROPERTY_TYPES.get(prop.name.casefold())
            if built_in_type is not None:
                if definition is not None:
                    raise unsupported(
                        f"{prop.name} is an Allegro built-in Net property and cannot be "
                        "redeclared as a user dictionary.",
                        location,
                    )
                if built_in_type == "DESIGN_UNITS":
                    raise unsupported(
                        "MIN_LINE_WIDTH and MAX_LINE_WIDTH must be authored as typed local "
                        "constraint overrides, "
                        "not as a generic Net property.",
                        location,
                    )
                if not isinstance(prop.value, int) or isinstance(prop.value, bool):
                    raise unsupported(
                        "MAX_VIA_COUNT requires its native INTEGER value on a Net.", location
                    )
                continue
            if (
                definition is None
                or definition.objects != ("nets",)
                or definition.hidden
                or definition.units
                or definition.minimum is not None
                or definition.maximum is not None
                or not property_dictionary.supported_declaration(
                    definition.data_type, definition.objects
                )
            ):
                raise unsupported(
                    "Net assignments require a visible Board-owned STRING/INTEGER dictionary, "
                    "or a scalar REAL dictionary declared for nets, without units or ranges.",
                    location,
                )
            valid_value = property_dictionary.value_matches(definition.data_type, prop.value)
            if not valid_value:
                raise unsupported("Net property value differs from its declared type.", location)
    if board.routing != m.BoardRouting(routes=board.routing.routes, vias=board.routing.vias):
        raise unsupported(
            "Via and managed route-group construction is not characterized.", "routing"
        )
    vias.plan(board)
    components.validate(board)
    copper_or_routes = bool(board.copper.shapes or board.routing.routes or board.routing.vias)
    technology.validate(board.technology, geometry=copper_or_routes, units=board.units)
    conductor_layers = copper.conductor_layers(board.technology)
    for shape in board.copper.shapes:
        copper.validate(shape, conductor_layers, board.properties.definitions)
    for route in board.routing.routes:
        if any(
            (
                route.start_pin,
                route.end_pin,
                route.start_via,
                route.end_via,
            )
        ):
            raise unsupported(
                "Pin/via endpoint assertions need their native routes.",
                "routing.routes",
            )
        if route.layer not in conductor_layers:
            raise unsupported(
                "Routes may use only explicitly stacked signal conductor layers.", route.layer
            )
        if route.segments[0].width not in {None, route.width}:
            raise unsupported(
                "Use the first segment's effective width as the route width.",
                "routing.routes.width",
            )
        if route.dynamic_fillet is not None and any(
            (
                route.dynamic_fillet.radius is not None,
                route.dynamic_fillet.maximum_length is not None,
                route.dynamic_fillet.minimum_angle is not None,
            )
        ):
            raise unsupported(
                "Per-route dynamic fillet parameters require their characterized native route.",
                "routing.routes.dynamic_fillet",
            )
        for segment in route.segments:
            if any((segment.route_tab, segment.fixed)):
                raise unsupported(
                    "Managed segment features require their characterized native route.",
                    "routing.routes.segments",
                )
        endpoints = (route.segments[0].geometry.start, route.segments[-1].geometry.end)
        if (
            not any(
                shape.net == route.net
                and shape.layer == route.layer
                and any(copper.connects(point, shape) for point in endpoints)
                for shape in board.copper.shapes
            )
            and not any(via.net == route.net and via.at in endpoints for via in board.routing.vias)
            and not any(
                components.connects(point, route.net, route.layer, board) for point in endpoints
            )
        ):
            raise PlainEDAError(
                "BOARD_UNSUPPORTED_FLOATING_ROUTE",
                "This native API retains a named route only when it touches a pin, via or shape. "
                "This profile requires an endpoint on authored same-net copper, a through via "
                "or a characterized component pin origin.",
                route.net,
                "Declare the intended copper explicitly; hidden anchors are never added.",
            )
    return board


def plan(board: m.Board, *, include_setup: bool = True) -> tuple[str, ...]:
    """Validate every requested field before returning any executable native code."""
    board = validate(board)
    lines: list[str] = []
    if include_setup:
        lines.extend(property_dictionary.plan(board.properties.definitions))
        lines.extend(
            technology.plan(
                board.technology,
                geometry=bool(board.copper.shapes or board.routing.routes or board.routing.vias),
                units=board.units,
            )
        )
        lines.extend(stackups.plan(board.technology, board.units))
    for net in board.logical.nets:
        lines.append(f'(unless (axlDBCreateNet {string(net.name)}) (error "BOARD_NET_FAILED"))')
    lines.extend(connections.diff_pairs_plan(board))
    lines.extend(connections.net_groups_plan(board))
    lines.extend(connections.buses_plan(board))
    lines.extend(connections.xnets_plan(board))
    lines.extend(connections.net_properties_plan(board))
    lines.extend(connections.net_csets_plan(board))
    lines.extend(connections.net_overrides_plan(board))
    lines.extend(connections.net_classes_plan(board))
    lines.extend(connections.regions_plan(board))
    lines.extend(connections.class_pairs_plan(board))
    lines.extend(vias.plan(board))
    lines.extend(components.plan(board))
    lines.extend(components.pin_padstack_plan(board))
    lines.extend(connections.plan(board))
    lines.extend(connections.pin_pairs_plan(board))
    lines.extend(connections.match_groups_plan(board))
    lines.extend(connections.schedules_plan(board))
    lines.extend(components.pin_assignments_plan(board))
    for shape in board.copper.shapes:
        lines.extend(
            copper.plan(
                shape,
                board.units,
                copper.conductor_layers(board.technology),
                board.properties.definitions,
            )
        )
    for route in board.routing.routes:
        lines.extend(
            path_program(
                Path(tuple(segment.geometry for segment in route.segments)),
                route.width,
                board.units,
                tuple(
                    segment.width if segment.width is not None else route.width
                    for segment in route.segments
                ),
            )
        )
        # Set the property as part of creation: otherwise Allegro can merge
        # this CLINE with a neighbor before a property can be assigned.
        properties = ' (list (list "FIXED" t))' if route.fixed else ""
        layer_arg = string("ETCH/" + route.layer)
        has_fillets = route.dynamic_fillet is not None or any(
            segment.taper is not None or segment.static_fillet is not None
            for segment in route.segments
        )
        if not has_fillets:
            lines.append(
                f"(unless (axlDBCreatePath pedaPath {layer_arg} "
                f'{string(route.net)} nil{properties}) (error "BOARD_ROUTE_FAILED"))'
            )
        else:
            lines.append(
                f"(setq pedaRouteResult (axlDBCreatePath pedaPath {layer_arg} "
                f"{string(route.net)} nil{properties}))"
            )
            lines.append(
                '(unless (and pedaRouteResult (car pedaRouteResult)) (error "BOARD_ROUTE_FAILED"))'
            )
            if route.dynamic_fillet is not None:
                fillet_val = "t" if route.dynamic_fillet.enabled else "nil"
                lines.append(
                    f"(unless (axlDBAddProp (car pedaRouteResult) "
                    f'(list (list "DYNAMIC_FILLET" {fillet_val}))) '
                    '(error "BOARD_ROUTE_FILLET_FAILED"))'
                )
            for segment in route.segments:
                if segment.taper is not None:
                    taper_width = segment.taper.end_width
                    taper_path = _taper_path(segment.geometry, segment.taper.length, board.units)
                    lines.extend(path_program(taper_path, taper_width, board.units))
                    lines.append(
                        f"(unless (axlDBCreateFillet pedaPath {layer_arg} (car pedaRouteResult)) "
                        '(error "BOARD_ROUTE_TAPER_FAILED"))'
                    )
                if segment.static_fillet is not None:
                    fillet_circle = Circle(segment.geometry.start, segment.static_fillet.radius)
                    lines.extend(circle_path(fillet_circle, Decimal(0), board.units))
                    lines.append(
                        f"(unless (axlDBCreateFillet pedaPath {layer_arg} (car pedaRouteResult)) "
                        '(error "BOARD_ROUTE_FILLET_FAILED"))'
                    )
    return tuple(lines)


def read_fixed(path: NativeObject) -> bool:
    """Read the CLINE's own property without inferring effective fixed state."""
    raw = path.properties
    if raw is None:
        return False
    if not isinstance(raw, tuple):
        raise unsupported("Observed CLINE properties are malformed.", path.locator)
    values: list[NativeValue] = []
    for row in raw:
        if isinstance(row, tuple) and row and row[0] == "FIXED":
            if len(row) != 2:
                raise unsupported("Observed CLINE FIXED property is malformed.", path.locator)
            values.append(row[1])
    if not values:
        return False
    if len(values) != 1 or values[0] is not True:
        raise unsupported("Observed CLINE FIXED property is ambiguous or invalid.", path.locator)
    return True


def read_dynamic_fillet(path: NativeObject) -> m.DynamicFilletPolicy | None:
    """Read an explicit DYNAMIC_FILLET property on a CLINE if present."""
    raw = path.properties
    if not isinstance(raw, tuple):
        return None
    found: bool | None = None
    for row in raw:
        if not isinstance(row, tuple) or not row:
            continue
        if row[0] == "DYNAMIC_FILLET":
            if len(row) != 2 or not isinstance(row[1], bool):
                raise PlainEDAError(
                    "BOARD_INVALID_DYNAMIC_FILLET",
                    "DYNAMIC_FILLET property requires a single boolean value.",
                    path.locator,
                )
            if found is not None:
                raise PlainEDAError(
                    "BOARD_DUPLICATE_DYNAMIC_FILLET",
                    "Multiple DYNAMIC_FILLET properties declared on route path.",
                    path.locator,
                )
            found = row[1]
    return m.DynamicFilletPolicy(enabled=found) if found is not None else None


def _taper_path(geometry: Line | Arc, length: Decimal | None, units: Units) -> Path:
    from decimal import localcontext

    if not isinstance(geometry, Line):
        raise unsupported(
            "Taper on an Arc route segment requires a characterized native representation.",
            "routing.routes.segments.taper",
        )
    if length is not None:
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            dx = geometry.end.x - geometry.start.x
            dy = geometry.end.y - geometry.start.y
            total = (dx * dx + dy * dy).sqrt()
            if total > 0 and length > total:
                raise unsupported(
                    "Taper length exceeds segment length.",
                    "routing.routes.segments.taper.length",
                )
            if total > 0 and length < total:
                ratio = length / total
                quantum = units.quantum
                end = Point(
                    (geometry.start.x + dx * ratio).quantize(quantum),
                    (geometry.start.y + dy * ratio).quantize(quantum),
                )
                return Path((Line(geometry.start, end),))
    return Path((Line(geometry.start, geometry.end),))


def _read_segment_taper(segment: NativeObject, units: Units) -> m.Taper | None:
    attrs = dict(segment.attributes.entries)
    raw_end = attrs.get("taperEndWidth")
    if raw_end is None:
        return None
    end_width = numeric(raw_end, units)
    raw_len = attrs.get("taperLength")
    length = numeric(raw_len, units) if raw_len is not None else None
    return m.Taper(end_width=end_width, length=length)


def _read_segment_fillet(segment: NativeObject, units: Units) -> m.StaticFillet | None:
    raw_radius = dict(segment.attributes.entries).get("filletRadius")
    if raw_radius is None:
        return None
    return m.StaticFillet(radius=numeric(raw_radius, units))


def read(
    observed: Observation,
    property_definitions: tuple[m.PropertyDefinition, ...] = (),
    *,
    allow_multisegment_drawing: bool = False,
) -> m.Board:
    """Read live names, geometry and per-segment widths, never a builder plan/cache."""
    units = read_units(observed)
    flash_members = flash.read(observed).members
    observed_technology = stackups.read(observed, units)
    conductor_layers = copper.conductor_layers(observed_technology)
    nets = tuple(
        m.Net(str(item.attributes.get("name")))
        for item in net_inventory(observed)
        if item.attributes.get("name")
    )

    def net_name(item: NativeObject) -> str:
        reference = item.attributes.get("net")
        if not isinstance(reference, Foreign):
            raise unsupported(
                "Observed etch has no explicit native named-net membership.", item.locator
            )
        native = observed.object(reference.representation)
        name = native.attributes.get("name")
        if native.attributes.get("objType") != "net" or not isinstance(name, str) or not name:
            raise unsupported("Observed etch has an unclassified net relation.", item.locator)
        return name

    routes: list[m.Route] = []
    shapes: list[m.CopperShape] = []
    holes = {
        hole.locator
        for item in observed.objects
        if dict(item.attributes.entries).get("objType") == "shape"
        for hole in related(item.attributes.get("voids"), observed)
    }
    for item in observed.objects:
        if item.locator in flash_members:
            continue
        fields = dict(item.attributes.entries)
        kind, layer = fields.get("objType"), fields.get("layer")
        if not isinstance(layer, str) or not (
            layer.startswith("ETCH/") or layer.startswith("BOUNDARY/")
        ):
            continue
        if kind == "shape" and item.locator not in holes:
            if fields.get("net") is None:
                raise unsupported(
                    "Observed etch has no explicit native named-net membership.", item.locator
                )
            shapes.append(
                copper.read(
                    item,
                    observed,
                    units,
                    net_name(item),
                    conductor_layers,
                    property_definitions,
                )
            )
        elif kind == "path" and fields.get("isEtch") is True and fields.get("net") is not None:
            path = geometry(item, observed, units)
            if not isinstance(path, Path):
                raise unsupported("This native route is not a line/arc path.", item.locator)
            native_segments = related(fields.get("segments"), observed)
            if len(path.segments) != len(native_segments) or not native_segments:
                raise unsupported("Native route segment acquisition is incomplete.", item.locator)
            widths = tuple(
                numeric(segment.attributes.get("width"), units) for segment in native_segments
            )
            segments: list[m.RouteSegment] = []
            for part, native_seg, width in zip(path.segments, native_segments, widths, strict=True):
                if not isinstance(part, Line | Arc):
                    raise unsupported(
                        "Native routing has an unsupported segment kind.", item.locator
                    )
                segments.append(
                    m.RouteSegment(
                        part,
                        width if width != widths[0] else None,
                        taper=_read_segment_taper(native_seg, units),
                        static_fillet=_read_segment_fillet(native_seg, units),
                    )
                )
            routes.append(
                m.Route(
                    net_name(item),
                    layer.removeprefix("ETCH/"),
                    widths[0],
                    tuple(segments),
                    fixed=read_fixed(item),
                    dynamic_fillet=read_dynamic_fillet(item),
                )
            )
    base = from_data(blank(unit=units.name, accuracy=units.accuracy))
    recipes, placed_vias = vias.read(observed)
    return canonical(
        replace(
            base,
            technology=observed_technology,
            logical=m.BoardLogical(nets, xnets=connections.read_xnets(observed)),
            routing=m.BoardRouting(tuple(routes), placed_vias),
            copper=m.BoardCopper(tuple(shapes)),
            drawing=board_drawing.read(
                observed, units, allow_multisegment=allow_multisegment_drawing
            ),
            padstacks=recipes,
        )
    )
