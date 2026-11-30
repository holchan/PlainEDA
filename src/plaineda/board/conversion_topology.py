"""Certify contact changes between corresponding owners on two Board grids."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from fractions import Fraction

from plaineda.board import conversion_contacts as contacts
from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.core import boundaries
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Cubic, Line, Path, Point
from plaineda.core.values import Units, decimal_from_fraction
from plaineda.footprint.contacts import (
    PadContext,
    Padstack,
    Pin,
    pad_slots,
    padstack_registry,
    pin_padstack,
)


def _via_lands(board: m.Board, via: m.Via) -> tuple[tuple[str, Circle | m.CopperShape | None], ...]:
    """Place effective REGULAR lands in the local stackup, within the via span."""
    stackups = {stack.name: stack.layers for stack in board.technology.effective_stackups}
    orders = tuple(
        dict.fromkeys(
            stackups[zone.stackup]
            for zone in board.technology.zones
            if boundaries.contains(via.at, zone.boundary)
        )
    ) or (stackups["PRIMARY"],)
    if len(orders) != 1:
        return tuple(
            (layer, None) for layer in dict.fromkeys(name for order in orders for name in order)
        )
    conductors = next(iter(orders))
    layer_functions = {layer.name: layer.function for layer in board.technology.effective_layers}
    conductors = tuple(
        layer
        for layer in conductors
        if layer_functions[layer] in {m.LayerFunction.SIGNAL, m.LayerFunction.PLANE}
    )
    recipe = padstack_registry(board.padstacks)[via.padstack]
    slots = pad_slots(recipe, PadContext(conductors))
    result: list[tuple[str, Circle | m.CopperShape | None]] = []
    physical_layers = {layer.upper(): layer for layer in conductors}
    for selector, category, pad in slots:
        layer = physical_layers.get(selector)
        if layer is None or category != "REGULAR" or not _via_spans_layer(via, layer, conductors):
            continue
        if (
            pad is None
            or pad.flash is not None
            or pad.shape not in {"CIRCLE", "RECTANGLE", "SQUARE"}
        ):
            result.append((layer, None))
            continue
        x = Fraction(via.at.x) + Fraction(pad.offset.x)
        y = Fraction(via.at.y) + Fraction(pad.offset.y)
        dx, dy = Fraction(pad.width) / 2, Fraction(pad.height) / 2
        if pad.shape == "CIRCLE":
            geometry: Circle | m.CopperShape = Circle(
                Point(decimal_from_fraction(x), decimal_from_fraction(y)),
                decimal_from_fraction(dx),
            )
        else:
            corners = tuple(
                Point(decimal_from_fraction(x + a * dx), decimal_from_fraction(y + b * dy))
                for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
            )
            geometry = m.CopperShape(
                via.net,
                layer,
                Path(tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)), closed=True),
            )
        result.append((layer, geometry))
    return tuple(result)


def _via_spans_layer(via: m.Via, layer: str, stackup_layers: tuple[str, ...]) -> bool:
    if not via.from_layer and not via.to_layer:
        return True
    if not stackup_layers:
        return layer.upper() in (via.from_layer.upper(), via.to_layer.upper())
    upper_layers = [lay.upper() for lay in stackup_layers]
    l_up = layer.upper()
    from_up = via.from_layer.upper()
    to_up = via.to_layer.upper()
    if from_up in upper_layers and to_up in upper_layers and l_up in upper_layers:
        idx1 = upper_layers.index(from_up)
        idx2 = upper_layers.index(to_up)
        low, high = min(idx1, idx2), max(idx1, idx2)
        return low <= upper_layers.index(l_up) <= high
    return l_up in (from_up, to_up)


_ShortItem = tuple[
    Decimal,
    Decimal,
    Decimal,
    Decimal,
    str,
    Line | Arc | Circle | Path | m.CopperShape,
    Decimal,
    str,
]


def _short_candidate_pairs(items: list[_ShortItem]) -> Iterator[tuple[int, int]]:
    """Yield normalized bbox overlaps, sweeping the less crowded projection.

    Count closed-interval overlaps on each axis using sorted endpoints and a
    monotone cursor: O(n log n) selection time and O(n) storage, without pair
    enumeration. Ties retain the x sweep. The sweep still needs quadratic work
    for dense projected overlaps; this is not a global linear-work guarantee.
    """
    bounds = [item[:4] for item in items]
    orders: list[list[int]] = []
    overlaps: list[int] = []
    for low in (0, 2):
        order = sorted(range(len(bounds)), key=lambda i: (bounds[i][low], i))
        ends = sorted(bound[low + 1] for bound in bounds)
        expired = 0
        count = 0
        for position, idx in enumerate(order):
            while expired < len(ends) and ends[expired] < bounds[idx][low]:
                expired += 1
            count += position - expired
        orders.append(order)
        overlaps.append(count)
    low = 0 if overlaps[0] <= overlaps[1] else 2
    cross = 2 - low
    active: list[int] = []
    for idx in orders[low // 2]:
        current = bounds[idx]
        active = [other for other in active if bounds[other][low + 1] >= current[low]]
        for other in active:
            candidate = bounds[other]
            if candidate[cross + 1] >= current[cross] and current[cross + 1] >= candidate[cross]:
                yield min(other, idx), max(other, idx)
        active.append(idx)


def verify_no_new_shorts(orig_board: m.Board, conv_board: m.Board) -> None:
    layers: set[str] = set()
    for r in conv_board.routing.routes:
        layers.add(r.layer)
    for s in conv_board.copper.shapes:
        layers.add(s.layer)

    original_lands = [dict(_via_lands(orig_board, via)) for via in orig_board.routing.vias]
    converted_lands = [dict(_via_lands(conv_board, via)) for via in conv_board.routing.vias]
    for via_index, lands in enumerate(converted_lands):
        changed_layers = lands.keys() ^ original_lands[via_index].keys()
        if changed_layers:
            layer = sorted(changed_layers)[0]
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                f"Unit conversion changes the via's applicable conductors on layer '{layer}'.",
                f"routing.vias[index={via_index}].layers[{layer}]",
            )
        layers.update(lands)

    for layer in sorted(layers):
        conv_items: list[_ShortItem] = []
        orig_items: list[tuple[Line | Arc | Circle | Path | m.CopperShape, Decimal]] = []

        for r_idx, r in enumerate(conv_board.routing.routes):
            if r.layer != layer:
                continue
            orig_r = orig_board.routing.routes[r_idx]
            for s_idx, s in enumerate(r.segments):
                orig_s = orig_r.segments[s_idx]
                w = s.width or r.width
                orig_w = orig_s.width or orig_r.width
                b = contacts.element_bounds(s.geometry, w)
                conv_items.append(
                    (
                        b[0],
                        b[1],
                        b[2],
                        b[3],
                        r.net,
                        s.geometry,
                        w,
                        f"routing.routes[index={r_idx},net={r.net}]",
                    )
                )
                orig_items.append((orig_s.geometry, orig_w))

        for v_idx, via in enumerate(conv_board.routing.vias):
            if not via.net:
                continue
            land = converted_lands[v_idx].get(layer)
            original_land = original_lands[v_idx].get(layer)
            # Unsupported contacts are refused by the quantized partition proof.
            # Exact rescaling needs no inferred barrel or clearance geometry.
            if land is None or original_land is None:
                continue
            boundary = land.boundary if isinstance(land, m.CopperShape) else land
            b = contacts.element_bounds(boundary, Decimal(0))
            conv_items.append(
                (
                    b[0],
                    b[1],
                    b[2],
                    b[3],
                    via.net,
                    land,
                    Decimal(0),
                    f"routing.vias[index={v_idx},net={via.net}]",
                )
            )
            orig_items.append((original_land, Decimal(0)))

        for s_idx, shape in enumerate(conv_board.copper.shapes):
            if shape.layer != layer or not shape.net:
                continue
            orig_shape = orig_board.copper.shapes[s_idx]
            b = contacts.element_bounds(shape.boundary, Decimal(0))
            conv_items.append(
                (
                    b[0],
                    b[1],
                    b[2],
                    b[3],
                    shape.net,
                    shape,
                    Decimal(0),
                    f"copper.shapes[index={s_idx},net={shape.net}]",
                )
            )
            orig_items.append((orig_shape, Decimal(0)))

        if len(conv_items) <= 1:
            continue

        for idx1, idx2 in _short_candidate_pairs(conv_items):
            c1, c2 = conv_items[idx1], conv_items[idx2]
            net1, net2 = c1[4], c2[4]
            if net1 == net2:
                continue

            if contacts.item_touches(c1[5], c1[6], c2[5], c2[6]):
                o1 = orig_items[idx1]
                o2 = orig_items[idx2]
                if not contacts.item_touches(o1[0], o1[1], o2[0], o2[1]):
                    msg = (
                        f"Unit quantization caused distinct-net tracks '{net1}' "
                        f"and '{net2}' to collide on layer '{layer}'."
                    )
                    raise PlainEDAError(
                        "BOARD_UNIT_CONVERSION_ROUTE_COLLISION",
                        msg,
                        c1[7],
                    )


_TopologyItem = tuple[str, str, Line | Arc | Circle | m.CopperShape, Decimal, int]


def _barrel_attachment(via: m.Via, recipe: Padstack, land: Circle | m.CopperShape) -> bool | None:
    """Certify a wall arc in a land, separation, or an uncertain attachment."""
    drill = recipe.drill
    if drill.plating == "NON_PLATED" or drill.kind == "NONE":
        return False
    machining = drill.manufacturing
    if (
        drill.plating != "PLATED"
        or drill.kind != "CIRCLE_DRILL"
        or drill.width <= 0
        or machining.actual is not None
        or machining.counter is not None
        or machining.backdrill is not None
        or machining.multidrill is not None
        or machining.nonstandard
        or any(t.plus or t.minus for t in (machining.tolerance, machining.tolerance_y))
    ):
        return None
    x = Fraction(via.at.x) + Fraction(drill.offset.x)
    y = Fraction(via.at.y) + Fraction(drill.offset.y)
    radius = Fraction(drill.width) / 2
    if isinstance(land, Circle):
        distance2 = (x - Fraction(land.center.x)) ** 2 + (y - Fraction(land.center.y)) ** 2
        outer2 = (radius + Fraction(land.radius)) ** 2
        inner2 = (radius - Fraction(land.radius)) ** 2
        if distance2 > outer2 or (radius > Fraction(land.radius) and distance2 < inner2):
            return False
        if distance2 < outer2 and (Fraction(land.radius) > radius or distance2 > inner2):
            return True
        # A single tangent point (or coincident boundary) has no certified
        # positive wall arc in the land interior.
        return None
    edges = contacts.rectangle_edges(land)
    if edges is None:
        return None
    xs = [Fraction(edge.start.x) for edge in edges]
    ys = [Fraction(edge.start.y) for edge in edges]
    near2 = (
        max(min(xs) - x, x - max(xs), Fraction(0)) ** 2
        + max(min(ys) - y, y - max(ys), Fraction(0)) ** 2
    )
    far2 = max(
        (x - Fraction(edge.start.x)) ** 2 + (y - Fraction(edge.start.y)) ** 2 for edge in edges
    )
    if near2 < radius**2 < far2:
        return True
    if radius**2 < near2 or radius**2 > far2:
        return False
    return None


def component_contact_items(board: m.Board, start: int) -> list[_TopologyItem]:
    """Resolve single-layer plain SMD contacts with certified local pin poses.

    Unmirrored centered circles are invariant under local pin rotation. Exact
    local quarter turns also certify offset circles and centered rectangles;
    square extents remain exact under those turns, including when their offsets
    rotate around the physical pin. Mirrored pins remain uncertified. Component
    quarter turns use the shared physical-position transform; no drill or
    thermal geometry is inferred.
    """
    result: list[_TopologyItem] = []
    definitions = {item.id.value: item.footprint for item in board.footprints}
    membership = {pin: net.name for net in board.logical.nets for pin in net.pins}
    shared = padstack_registry(board.padstacks)
    replacements: dict[str, list[tuple[Padstack, Units]]] = {
        key: [(recipe, board.units)] for key, recipe in shared.items()
    }
    for footprint in definitions.values():
        for section in footprint.padstacks:
            recipe = Padstack.read(section.document)
            replacements.setdefault(recipe.name, []).append((recipe, footprint.units))
    index = start
    for component in board.placement.components:
        if Fraction(component.rotation) % 90:
            continue
        footprint = definitions[component.footprint]
        recipes = padstack_registry(
            tuple(Padstack.read(item.document) for item in footprint.padstacks)
        )
        overrides = {item.pin: item.padstack for item in component.pin_overrides}
        for pin in Pin.read_all(footprint.section("pins")):
            # Excluded pins retain their structural slot across quantization.
            index += 1
            net = membership.get(component.refdes + "." + pin.number)
            if net is None or pin.kind != "NUMBERED" or pin.mirrored:
                continue
            replacement = overrides.get(pin.number)
            recipe = pin_padstack(pin.padstack.value, recipes)
            units = footprint.units
            if replacement:
                candidates = replacements.get(replacement, [])
                if not candidates:
                    continue
                recipe, units = candidates[0]
                if any(
                    owner_units != units
                    or candidate.document(compact=False) != recipe.document(compact=False)
                    for candidate, owner_units in candidates[1:]
                ):
                    raise PlainEDAError(
                        "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                        "A replacement contact has conflicting declared recipe owners or units.",
                        f"placement.components[{component.refdes}].pin_overrides[{pin.number}]",
                    )
            if recipe is None or recipe.usage != "SMD" or recipe.drill.kind != "NONE":
                continue
            pads = [pad for pad in recipe.pads if pad.category == "REGULAR"]
            if len(pads) != 1:
                continue
            pad = pads[0]
            layer = pad.selector.upper()
            local_turns = Fraction(pin.rotation) / 90
            local_steps = int(local_turns) % 4 if local_turns.denominator == 1 else 0
            rotated_pad_supported = (
                pad.shape == "CIRCLE" and not (pad.offset.x or pad.offset.y)
            ) or (
                local_turns.denominator == 1
                and (pad.shape in {"CIRCLE", "SQUARE"} or not (pad.offset.x or pad.offset.y))
            )
            if (
                layer not in {"TOP", "BOTTOM"}
                or pad.shape not in {"CIRCLE", "RECTANGLE", "SQUARE"}
                or pad.flash
                or (pin.rotation and not rotated_pad_supported)
            ):
                continue
            if component.side == m.Side.BOTTOM:
                layer = "BOTTOM" if layer == "TOP" else "TOP"
            anchor = component_pin_position(board, component, footprint, pin)
            if anchor is None:
                raise PlainEDAError(
                    "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                    "Quantized component connectivity requires a certified Board-coordinate land.",
                    f"placement.components[{component.refdes}].pins[{pin.number}]",
                )
            scale = Fraction(units.millimeters) / Fraction(board.units.millimeters)

            def position(
                x: Fraction,
                y: Fraction,
                *,
                anchor: Point = anchor,
                scale: Fraction = scale,
                component: m.Component = component,
                local_steps: int = local_steps,
            ) -> Point:
                x, y = x * scale, y * scale
                for _ in range(local_steps):
                    x, y = -y, x
                if component.side == m.Side.BOTTOM:
                    x = -x
                for _ in range(int(Fraction(component.rotation) / 90) % 4):
                    x, y = -y, x
                return Point(
                    decimal_from_fraction(Fraction(anchor.x) + x),
                    decimal_from_fraction(Fraction(anchor.y) + y),
                )

            x, y = Fraction(pad.offset.x), Fraction(pad.offset.y)
            if pad.shape == "CIRCLE":
                geometry: Circle | m.CopperShape = Circle(
                    position(x, y), decimal_from_fraction(Fraction(pad.width) * scale / 2)
                )
            else:
                dx, dy = Fraction(pad.width) / 2, Fraction(pad.height) / 2
                corners = tuple(
                    position(x + a * dx, y + b * dy)
                    for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
                )
                geometry = m.CopperShape(
                    net,
                    layer,
                    Path(
                        tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)), closed=True
                    ),
                )
            result.append((layer, net, geometry, Decimal(0), index - 1))
    return result


def verify_preserved_partitions(original: m.Board, converted: m.Board) -> None:
    """Preserve same-net partitions and certified component contact separation.

    Structural positions correspond across this traversal, not across source edits.
    Uncertified curved/filled contacts use an upper source graph and a lower target
    graph; uncertainty can refuse conversion, never certify a disconnected result.
    Distinct-net component separation uses the opposite contact bounds.
    """

    source_lands = [dict(_via_lands(original, via)) for via in original.routing.vias]
    target_lands = [dict(_via_lands(converted, via)) for via in converted.routing.vias]
    route_count = sum(len(route.segments) for route in original.routing.routes)
    via_ids = {
        (via_index, layer): route_count + index
        for index, (via_index, layer) in enumerate(
            (via_index, layer) for via_index, lands in enumerate(source_lands) for layer in lands
        )
    }
    for via_index, (before_lands, after_lands) in enumerate(
        zip(source_lands, target_lands, strict=True)
    ):
        if before_lands.keys() != after_lands.keys():
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                "A via land has no corresponding conductor on the converted grid.",
                f"routing.vias[index={via_index}].layers",
            )

    def items(
        board: m.Board,
        via_lands: list[dict[str, Circle | m.CopperShape | None]],
        *,
        upper: bool,
    ) -> tuple[list[_TopologyItem], list[tuple[int, int]]]:
        result: list[_TopologyItem] = []
        barrel_edges: list[tuple[int, int]] = []
        recipes = padstack_registry(board.padstacks)
        index = 0
        for route in board.routing.routes:
            if route.dynamic_fillet or any(
                segment.taper or segment.static_fillet for segment in route.segments
            ):
                raise PlainEDAError(
                    "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                    "Quantized managed-route connectivity requires an exact geometry proof.",
                    "routing.routes",
                )
            for segment in route.segments:
                result.append(
                    (
                        route.layer,
                        route.net,
                        segment.geometry,
                        segment.width or route.width,
                        index,
                    )
                )
                index += 1
        for via_index, via in enumerate(board.routing.vias):
            attachments: list[int] = []
            for layer, land in via_lands[via_index].items():
                if land is None:
                    raise PlainEDAError(
                        "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                        f"Quantized via connectivity on layer '{layer}' requires an exact "
                        "supported REGULAR land; barrel-only contacts are unproven.",
                        f"routing.vias[index={via_index},net={via.net}].layers[{layer}]",
                    )
                land_id = via_ids[via_index, layer]
                result.append((layer, via.net, land, Decimal(0), land_id))
                attachment = _barrel_attachment(via, recipes[via.padstack], land)
                if attachment is True or (upper and attachment is None):
                    attachments.append(land_id)
            barrel_edges.extend(zip(attachments, attachments[1:], strict=False))
        index += len(via_ids)
        for shape in board.copper.shapes:
            geometry = shape
            result.append((shape.layer, shape.net, geometry, Decimal(0), index))
            index += 1
        result.extend(component_contact_items(board, index))
        return result, barrel_edges

    source_items, source_barrels = items(original, source_lands, upper=True)
    target_items, target_barrels = items(converted, target_lands, upper=False)
    count = max((item[4] for item in source_items), default=-1) + 1
    component_count = len(component_contact_items(original, 0))
    component_ids: set[int] = (
        {item[4] for item in source_items[-component_count:]} if component_count else set()
    )
    source_by_owner = {(item[4], item[0]): item for item in source_items}
    target_items = [item for item in target_items if (item[4], item[0]) in source_by_owner]
    if {(item[4], item[0]) for item in target_items} != source_by_owner.keys():
        raise PlainEDAError(
            "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
            "A source contact has no certified converted counterpart.",
            "placement.components",
        )

    def partition(
        entries: list[_TopologyItem],
        barrels: list[tuple[int, int]],
        *,
        upper: bool,
        separation: bool = False,
    ) -> list[int]:
        parents = list(range(count))

        def connected(shape: m.CopperShape) -> bool:
            boundary = shape.boundary
            if isinstance(boundary, Circle):
                if not shape.voids:
                    return True
                if len(shape.voids) != 1 or not isinstance(shape.voids[0], Circle):
                    return False
                hole = shape.voids[0]
                margin = Fraction(boundary.radius) - Fraction(hole.radius)
                return (
                    margin > 0
                    and (
                        (Fraction(boundary.center.x) - Fraction(hole.center.x)) ** 2
                        + (Fraction(boundary.center.y) - Fraction(hole.center.y)) ** 2
                    )
                    < margin * margin
                )
            if shape.voids or len(boundary.segments) != 4:
                return False
            if not all(
                isinstance(segment, Line)
                and (segment.start.x == segment.end.x or segment.start.y == segment.end.y)
                for segment in boundary.segments
            ):
                return False
            points = {segment.start for segment in boundary.segments}
            return (
                len(points) == 4 and len({p.x for p in points}) == len({p.y for p in points}) == 2
            )

        def root(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        if not separation:
            for first, second in barrels:
                a, b = root(first), root(second)
                parents[max(a, b)] = min(a, b)

        def contact(a: _TopologyItem, b: _TopologyItem, *, upper: bool = upper) -> bool:
            ga, gb = a[2], b[2]
            # Filled circles have the same contact geometry as disks. Void-bearing
            # copper and noncircular pads remain uncertified by this disk proof.
            if (
                isinstance(ga, m.CopperShape)
                and not ga.voids
                and ga.kind == m.ShapeKind.STATIC
                and isinstance(ga.boundary, Circle)
            ):
                ga = ga.boundary
            if (
                isinstance(gb, m.CopperShape)
                and not gb.voids
                and gb.kind == m.ShapeKind.STATIC
                and isinstance(gb.boundary, Circle)
            ):
                gb = gb.boundary
            if isinstance(ga, Line | Circle) and isinstance(gb, Line | Circle):
                return contacts.exact_track_contact(ga, a[3], gb, b[3])
            if isinstance(ga, Arc) and isinstance(gb, Circle):
                exact = contacts.exact_arc_disk_contact(ga, a[3], gb, b[3])
                return upper if exact is None else exact
            if isinstance(gb, Arc) and isinstance(ga, Circle):
                exact = contacts.exact_arc_disk_contact(gb, b[3], ga, a[3])
                return upper if exact is None else exact
            # An arc endpoint disk is a subset of its stroke, for either sweep.
            if isinstance(ga, Arc) and isinstance(gb, Line):
                exact = contacts.exact_arc_line_contact(ga, a[3], gb, b[3])
                if exact is not None:
                    return exact
                return upper or any(
                    contacts.exact_track_contact(
                        Circle(p, decimal_from_fraction(Fraction(a[3]) / 2)),
                        Decimal(0),
                        gb,
                        b[3],
                    )
                    for p in (ga.start, ga.end)
                )
            if isinstance(gb, Arc) and isinstance(ga, Line):
                exact = contacts.exact_arc_line_contact(gb, b[3], ga, a[3])
                if exact is not None:
                    return exact
                return upper or any(
                    contacts.exact_track_contact(
                        ga,
                        a[3],
                        Circle(p, decimal_from_fraction(Fraction(b[3]) / 2)),
                        Decimal(0),
                    )
                    for p in (gb.start, gb.end)
                )
            ea = contacts.rectangle_edges(ga) if isinstance(ga, m.CopperShape) else None
            eb = contacts.rectangle_edges(gb) if isinstance(gb, m.CopperShape) else None
            if ea is not None or eb is not None:
                edges, other, width = (ea, gb, b[3]) if ea is not None else (eb, ga, a[3])
                assert edges is not None

                def inside(p: Point) -> bool:
                    return min(edge.start.x for edge in edges) <= p.x <= max(
                        edge.start.x for edge in edges
                    ) and min(edge.start.y for edge in edges) <= p.y <= max(
                        edge.start.y for edge in edges
                    )

                if isinstance(other, Arc):
                    exact = contacts.exact_arc_rectangle_contact(other, width, edges)
                    return upper if exact is None else exact
                if isinstance(other, Line | Circle):
                    witnesses = (
                        (other.start, other.end) if isinstance(other, Line) else (other.center,)
                    )
                    return any(inside(p) for p in witnesses) or any(
                        contacts.exact_track_contact(edge, Decimal(0), other, width)
                        for edge in edges
                    )
                if ea is not None and eb is not None:
                    return (
                        any(inside(edge.start) for edge in eb)
                        or any(
                            contacts.exact_track_contact(left, Decimal(0), right, Decimal(0))
                            for left in ea
                            for right in eb
                        )
                        or (
                            min(edge.start.x for edge in eb)
                            <= edges[0].start.x
                            <= max(edge.start.x for edge in eb)
                            and min(edge.start.y for edge in eb)
                            <= edges[0].start.y
                            <= max(edge.start.y for edge in eb)
                        )
                    )
            if isinstance(gb, m.CopperShape) and not isinstance(ga, m.CopperShape):
                ga, gb = gb, ga
            if isinstance(ga, m.CopperShape) and ga.kind == m.ShapeKind.STATIC:
                witnesses = (
                    (gb.start, gb.end)
                    if isinstance(gb, Line | Arc)
                    else (gb.center,)
                    if isinstance(gb, Circle)
                    else ()
                )
                if connected(ga) and any(
                    boundaries.contains(p, ga.boundary)
                    and not any(boundaries.contains(p, hole) for hole in ga.voids)
                    for p in witnesses
                ):
                    return True
                if upper and isinstance(gb, Line | Circle):
                    radius = Fraction(b[3] if ga is a[2] else a[3]) / 2
                    if isinstance(gb, Circle):
                        radius += Fraction(gb.radius)
                    for hole in ga.voids:
                        if isinstance(hole, Circle) and Fraction(hole.radius) > radius:
                            remaining = Fraction(hole.radius) - radius
                            if all(
                                (Fraction(p.x) - Fraction(hole.center.x)) ** 2
                                + (Fraction(p.y) - Fraction(hole.center.y)) ** 2
                                < remaining**2
                                for p in witnesses
                            ):
                                return False
            # Endpoint disks are exact subsets of a curved track.
            if not upper and isinstance(ga, Line | Arc) and isinstance(gb, Line | Arc):
                return any(
                    contacts.exact_track_contact(
                        Circle(p, decimal_from_fraction(Fraction(a[3]) / 2)),
                        Decimal(0),
                        Circle(q, decimal_from_fraction(Fraction(b[3]) / 2)),
                        Decimal(0),
                    )
                    for p in (ga.start, ga.end)
                    for q in (gb.start, gb.end)
                )
            return upper

        buckets: dict[
            tuple[str, str], list[tuple[Fraction, Fraction, Fraction, Fraction, _TopologyItem]]
        ] = {}
        for item in entries:
            geometry = item[2].boundary if isinstance(item[2], m.CopperShape) else item[2]
            # L1 arc bounds are conservative and require no rounded square roots.
            points: list[Point] = []
            radius = Fraction(item[3]) / 2
            if isinstance(geometry, Circle):
                points = [geometry.center]
                radius += Fraction(geometry.radius)
            elif isinstance(geometry, Line | Arc):
                points = [geometry.start, geometry.end]
                if isinstance(geometry, Arc):
                    points = [geometry.center]
                    radius += abs(Fraction(geometry.start.x) - Fraction(geometry.center.x)) + abs(
                        Fraction(geometry.start.y) - Fraction(geometry.center.y)
                    )
            else:
                for segment in geometry.segments:
                    points.extend((segment.start, segment.end))
                    if isinstance(segment, Cubic):
                        points.extend((segment.control1, segment.control2))
                    if isinstance(segment, Arc):
                        r = abs(Fraction(segment.start.x) - Fraction(segment.center.x)) + abs(
                            Fraction(segment.start.y) - Fraction(segment.center.y)
                        )
                        # This branch is only a broad-phase enclosure.
                        radius = max(radius, r)
                        points.append(segment.center)
            bounds = (
                min(Fraction(p.x) for p in points) - radius,
                max(Fraction(p.x) for p in points) + radius,
                min(Fraction(p.y) for p in points) - radius,
                max(Fraction(p.y) for p in points) + radius,
                item,
            )
            buckets.setdefault((item[0], "" if separation else item[1]), []).append(bounds)
        for bucket in buckets.values():
            active: list[tuple[Fraction, Fraction, Fraction, Fraction, _TopologyItem]] = []
            for current in sorted(bucket, key=lambda entry: (entry[0], entry[4][4])):
                active = [other for other in active if other[1] >= current[0]]
                for other in active:
                    if other[3] < current[2] or current[3] < other[2]:
                        continue
                    if separation:
                        first, second = current[4], other[4]
                        if (
                            first[1] == second[1]
                            or not first[1]
                            or not second[1]
                            or not ({first[4], second[4]} & component_ids)
                        ):
                            continue
                        # A possible target contact requires a proven source contact.
                        if contact(first, second) and not contact(
                            source_by_owner[first[4], first[0]],
                            source_by_owner[second[4], second[0]],
                            upper=False,
                        ):
                            raise PlainEDAError(
                                "BOARD_UNIT_CONVERSION_ROUTE_COLLISION",
                                "Unit quantization may introduce a distinct-net component contact.",
                                "placement.components",
                            )
                        continue
                    a, b = root(current[4][4]), root(other[4][4])
                    if a != b and contact(current[4], other[4]):
                        parents[max(a, b)] = min(a, b)
                active.append(current)
        return [root(index) for index in range(count)]

    if component_ids:
        partition(target_items, target_barrels, upper=True, separation=True)
    before = partition(source_items, source_barrels, upper=True)
    after = partition(target_items, target_barrels, upper=False)
    retained: dict[int, int] = {}
    for index, component in enumerate(before):
        if retained.setdefault(component, after[index]) != after[index]:
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN",
                "Unit quantization opens a physical same-net partition or its preservation "
                "cannot be proved exactly.",
                "routing",
                "Choose target units and accuracy that preserve physical contacts exactly.",
            )
