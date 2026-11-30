"""Declared Board conductor paths and their physical certification status."""

from collections import defaultdict, deque
from dataclasses import dataclass, replace
from decimal import (
    MAX_EMAX,
    MIN_EMIN,
    Context,
    Decimal,
    DecimalException,
    Inexact,
    Rounded,
    localcontext,
)
from pathlib import Path
from typing import cast

from plaineda.analysis.model import BoardContact
from plaineda.board import model as board_model
from plaineda.board.placement import component_pin_position
from plaineda.board.source_selectors import copper_positions, inspected_routing
from plaineda.core.composition import field_part, field_path, selector_parts
from plaineda.core.document import Table, canonical_json, freeze, sequence, table
from plaineda.core.geometry import Circle, Geometry, Line
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.footprint.contacts import Pad, Padstack
from plaineda.footprint.sources import Sources


def description(status: str) -> Table:
    return table(
        freeze(
            {
                "status": status,
                "basis": "Logical membership is resolved; geometric continuity is unproven.",
            }
        )
    )


def copper_indexes(board: board_model.Board) -> dict[int, int]:
    return copper_positions(board)


_ReturnBox = tuple[Decimal, Decimal, Decimal, Decimal]


@dataclass(frozen=True)
class _ReturnMetal:
    owner: str
    layer: str
    net: str
    box: _ReturnBox
    holes: tuple[_ReturnBox, ...] = ()
    possible_holes: tuple[_ReturnBox, ...] | None = None
    possible_box: _ReturnBox | None = None
    stroke_radius: Decimal | None = None
    stroke_axis: int = 0
    coverage: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ReturnPiece:
    metal: _ReturnMetal
    box: _ReturnBox
    index: int


class _ReturnContinuityUnavailable(Exception):
    def __init__(self, reason: str, fields: tuple[str, ...]) -> None:
        super().__init__(reason, fields)
        self.reason = reason
        self.fields = fields


def _return_intersection(first: _ReturnBox, second: _ReturnBox) -> _ReturnBox:
    return (
        max(first[0], second[0]),
        max(first[1], second[1]),
        min(first[2], second[2]),
        min(first[3], second[3]),
    )


def _return_box_contact(first: _ReturnBox, second: _ReturnBox, *, boundary: bool) -> bool:
    left, bottom, right, top = _return_intersection(first, second)
    if boundary:
        return left <= right and bottom <= top
    return left < right and bottom < top


def _return_subtract(box: _ReturnBox, hole: _ReturnBox) -> list[_ReturnBox]:
    left, bottom, right, top = _return_intersection(box, hole)
    if left >= right or bottom >= top:
        return [box]
    outer_left, outer_bottom, outer_right, outer_top = box
    tiles = (
        (outer_left, outer_bottom, left, outer_top),
        (right, outer_bottom, outer_right, outer_top),
        (left, outer_bottom, right, bottom),
        (left, top, right, outer_top),
    )
    return [tile for tile in tiles if tile[0] < tile[2] and tile[1] < tile[3]]


def _return_rectangle(geometry: Geometry) -> _ReturnBox | None:
    if isinstance(geometry, Circle):
        return None
    if not geometry.closed or len(geometry.segments) != 4:
        return None
    if any(not isinstance(segment, Line) for segment in geometry.segments):
        return None
    segments = cast(tuple[Line, ...], geometry.segments)
    points = tuple(segment.start for segment in segments)
    left, right = min(point.x for point in points), max(point.x for point in points)
    bottom, top = min(point.y for point in points), max(point.y for point in points)
    corners = {(left, bottom), (left, top), (right, bottom), (right, top)}
    if left == right or bottom == top or {(point.x, point.y) for point in points} != corners:
        return None
    if any(
        segment.start.x != segment.end.x and segment.start.y != segment.end.y
        for segment in segments
    ):
        return None
    if any(
        segment.end != segments[(index + 1) % 4].start for index, segment in enumerate(segments)
    ):
        return None
    return left, bottom, right, top


def _return_centered(
    anchor: tuple[Decimal, Decimal], width: Decimal, height: Decimal
) -> _ReturnBox:
    x, y = anchor
    return x - width / 2, y - height / 2, x + width / 2, y + height / 2


def _return_metal_pieces(metal: _ReturnMetal, *, definite: bool) -> tuple[_ReturnBox, ...]:
    if definite and metal.coverage:
        return ()
    pieces = [metal.box if definite or metal.possible_box is None else metal.possible_box]
    holes = metal.holes if definite or metal.possible_holes is None else metal.possible_holes
    for hole in holes:
        pieces = [piece for current in pieces for piece in _return_subtract(current, hole)]
    # A void can split a single owner into edge-connected tiles. Those tiles
    # remain one conductor, so the graph links them independently below.
    return tuple(pieces)


def _coverage_contact(metal: _ReturnMetal, box: _ReturnBox) -> bool:
    if metal.stroke_radius is not None:
        # Distance from the finite centerline to the rectangle includes round
        # caps exactly, without admitting the bounding box's square corners.
        radius = metal.stroke_radius
        left, bottom, right, top = metal.box
        if metal.stroke_axis == 0:
            bottom = top = (bottom + top) / 2
        else:
            left = right = (left + right) / 2
        dx = max(left - box[2], box[0] - right, Decimal(0))
        dy = max(bottom - box[3], box[1] - top, Decimal(0))
        return dx * dx + dy * dy <= radius * radius
    return any(
        _return_box_contact(piece, box, boundary=True)
        for piece in _return_metal_pieces(metal, definite=False)
    )


def _stackup_coverage(
    board: board_model.Board, metals: tuple[_ReturnMetal, ...], via_owners: set[str]
) -> tuple[_ReturnMetal, ...]:
    stacks = {stack.name: stack.layers for stack in board.technology.effective_stackups}
    if "PRIMARY" not in stacks:
        raise _ReturnContinuityUnavailable("unsupported-stackup", ("technology.stackups",))
    decisions: list[tuple[str, ...]] = []
    for metal in metals:
        fields: list[str] = []
        remaining = [metal.possible_box or metal.box]
        for index, zone in enumerate(board.technology.zones):
            field = f"technology.zones[index={index}]"
            bounds = _return_rectangle(zone.boundary)
            if bounds is not None:
                remaining = [tile for box in remaining for tile in _return_subtract(box, bounds)]
            if metal.layer in stacks.get(zone.stackup, ()):
                continue
            if bounds is None or _coverage_contact(metal, bounds):
                fields.extend(
                    (
                        metal.owner,
                        field + ".boundary",
                        field + ".stackup",
                        f"technology.stackups[name={canonical_json(zone.stackup)}].layers",
                    )
                )
        if metal.layer not in stacks["PRIMARY"] and any(
            _coverage_contact(metal, box) for box in remaining
        ):
            fields.extend((metal.owner, 'technology.stackups[name="PRIMARY"].layers'))
        decisions.append(tuple(dict.fromkeys(fields)))
    # A barrel cannot establish a definite cross-layer connection if any of
    # its required lands lacks coverage, even when the other land is intact.
    via_fields = {
        owner: tuple(
            dict.fromkeys(
                field
                for metal, fields in zip(metals, decisions, strict=True)
                if metal.owner == owner
                for field in fields
            )
        )
        for owner in via_owners
    }
    return tuple(
        replace(metal, coverage=via_fields.get(metal.owner, fields))
        for metal, fields in zip(metals, decisions, strict=True)
    )


def _return_link(graph: dict[int, set[int]], first: int, second: int) -> None:
    graph[first].add(second)
    graph[second].add(first)


def _return_reachable(graph: dict[int, set[int]], starts: tuple[int, ...]) -> set[int]:
    seen = set(starts)
    queue = deque(starts)
    while queue:
        current = queue.popleft()
        for neighbor in sorted(graph[current]):
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(neighbor)
    return seen


def _return_path(
    graph: dict[int, set[int]], starts: tuple[int, ...], ends: tuple[int, ...]
) -> tuple[int, ...] | None:
    parents: dict[int, int | None] = dict.fromkeys(starts)
    queue = deque(starts)
    while queue:
        current = queue.popleft()
        if current in ends:
            result: list[int] = []
            item: int | None = current
            while item is not None:
                result.append(item)
                item = parents[item]
            return tuple(reversed(result))
        for neighbor in sorted(graph[current]):
            if neighbor not in parents:
                parents[neighbor] = current
                queue.append(neighbor)
    return None


def _return_graph(
    metals: tuple[_ReturnMetal, ...],
    via_owners: frozenset[str],
    plated_vias: frozenset[str],
    *,
    definite: bool,
) -> tuple[
    dict[int, set[int]],
    tuple[_ReturnPiece, ...],
    dict[tuple[str, str], tuple[int, ...]],
    tuple[tuple[int, int], ...],
]:
    pieces: list[_ReturnPiece] = []
    by_owner_layer: dict[tuple[str, str], list[int]] = defaultdict(list)
    for metal in metals:
        for index, box in enumerate(_return_metal_pieces(metal, definite=definite)):
            piece_index = len(pieces)
            pieces.append(_ReturnPiece(metal, box, index))
            by_owner_layer[(metal.owner, metal.layer)].append(piece_index)
    graph: dict[int, set[int]] = defaultdict(set)
    collisions: list[tuple[int, int]] = []
    for first_index, first in enumerate(pieces):
        for second_index in range(first_index + 1, len(pieces)):
            second = pieces[second_index]
            if first.metal.layer != second.metal.layer:
                continue
            touching = _return_box_contact(first.box, second.box, boundary=not definite)
            if first.metal.owner == second.metal.owner:
                left, bottom, right, top = _return_intersection(first.box, second.box)
                if left <= right and bottom <= top and (left < right or bottom < top):
                    _return_link(graph, first_index, second_index)
            elif touching:
                if first.metal.net == second.metal.net:
                    _return_link(graph, first_index, second_index)
                else:
                    collisions.append((first_index, second_index))
    for owner in sorted(via_owners & plated_vias):
        layers = [key for key in by_owner_layer if key[0] == owner]
        if len(layers) != 2:
            continue
        first, second = (by_owner_layer[key] for key in sorted(layers))
        for first_index in first:
            for second_index in second:
                _return_link(graph, first_index, second_index)
    return (
        graph,
        tuple(pieces),
        {key: tuple(value) for key, value in by_owner_layer.items()},
        tuple(sorted(set(collisions))),
    )


def _return_pin_metals(
    board: board_model.Board,
    *,
    only: frozenset[str] | None = None,
) -> tuple[_ReturnMetal, ...]:
    definitions = {definition.id.value: definition.footprint for definition in board.footprints}
    membership = {pin: net.name for net in board.logical.nets for pin in net.pins}
    metals: list[_ReturnMetal] = []
    for component in board.placement.components:
        footprint = definitions.get(component.footprint)
        if footprint is None:
            raise _ReturnContinuityUnavailable(
                "unsupported-contact", (f"placement.components[{component.refdes}]",)
            )
        if component.pin_overrides:
            raise _ReturnContinuityUnavailable(
                "unsupported-contact", (f"placement.components[{component.refdes}].pin_overrides",)
            )
        sources = Sources.resolved(footprint)
        if sources.vias or sources.artworks:
            raise _ReturnContinuityUnavailable(
                "unsupported-conductors", (f"placement.components[{component.refdes}]",)
            )
        recipes = {recipe.name: recipe for recipe in sources.padstacks}
        for pin in sources.pins:
            owner = f"{component.refdes}.{pin.number}"
            if pin.kind != "NUMBERED" or owner not in membership:
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            if only is not None and owner not in only:
                continue
            recipe = recipes.get(pin.padstack.value)
            if not isinstance(recipe, Padstack):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            if (
                pin.mirrored
                or pin.rotation
                or component.rotation % Decimal(90)
                or recipe.usage != "SMD"
                or recipe.drill.kind != "NONE"
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            pads = tuple(pad for pad in recipe.pads if pad.category == "REGULAR")
            if len(pads) != 1:
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            pad = pads[0]
            if (
                pad.shape != "RECTANGLE"
                or pad.offset.x
                or pad.offset.y
                or pad.selector.upper() not in {"TOP", "BOTTOM"}
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            anchor = component_pin_position(board, component, footprint, pin)
            if anchor is None:
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            width = footprint.units.convert(pad.width, board.units)
            height = footprint.units.convert(pad.height, board.units)
            if int(component.rotation / 90) % 2:
                width, height = height, width
            layer = pad.selector.upper()
            if component.side is board_model.Side.BOTTOM:
                layer = "BOTTOM" if layer == "TOP" else "TOP"
            metals.append(
                _ReturnMetal(
                    owner,
                    layer,
                    membership[owner],
                    _return_centered((anchor.x, anchor.y), width, height),
                )
            )
    return tuple(metals)


def network_return_path(board: board_model.Board, contacts: tuple[BoardContact, ...]) -> Table:
    return _exact_contact_path(board, contacts, scalar_dc=False)


def scalar_path(board: board_model.Board, contacts: tuple[BoardContact, BoardContact]) -> Table:
    return _exact_contact_path(board, contacts, scalar_dc=True)


def provenance(
    board: board_model.Board,
    board_path: Path,
    graph: SourceGraph,
    result: Table,
    contacts: tuple[BoardContact, ...],
) -> tuple[Provenance, ...]:
    """Bind shared path decisions to the same Board source used by inspection."""
    from plaineda.application import Loaded
    from plaineda.board import application, source

    projected = Loaded(
        "board",
        source.data(board, semantic_routing=False),
        source.data(board),
        graph.snapshot(),
        path=board_path,
        graph=graph,
    )
    origins = [origin for contact in contacts for origin in contact.origins]
    fields = [str(item) for key in ("fields", "path") for item in sequence(result.get(key, ()))]
    for pair in sequence(result.get("pairs", ())):
        fields.extend(str(item) for item in sequence(pair))
    fields.extend(("technology.stackups", "technology.zones"))
    fields.extend(contact.authored for contact in contacts)
    for field in dict.fromkeys(fields):
        if field.startswith("copper.shapes["):
            query = field_path(field)
            _, selector = field_part(query[1])
            _, _, position = selector_parts(selector)
            source_index = next(
                index
                for index, visible in copper_indexes(board).items()
                if str(visible) == position
            )
            origins.extend(
                explain(
                    graph,
                    graph.document(board_path),
                    ("copper", f"shapes[index={source_index}]", *query[2:]),
                    board_path,
                )
            )
        elif field.startswith("technology.zones["):
            origins.extend(
                explain(graph, graph.document(board_path), field_path(field), board_path)
            )
        elif field.startswith(("copper.", "routing.", "technology.")):
            origins.extend(application.provenance(projected, field_path(field)))
        else:
            component = next(
                (
                    item
                    for item in board.placement.components
                    if field.startswith(item.refdes + ".")
                ),
                None,
            )
            if component is not None:
                origins.extend(
                    application.provenance(
                        projected,
                        (
                            "placement",
                            f"components[refdes={canonical_json(component.refdes)}]",
                        ),
                    )
                )
                origins.extend(
                    application.provenance(
                        projected, (f"footprints[id={canonical_json(component.footprint)}]",)
                    )
                )
    return tuple(dict.fromkeys(origins))


def _exact_contact_path(
    board: board_model.Board,
    contacts: tuple[BoardContact, ...],
    *,
    scalar_dc: bool,
) -> Table:
    try:
        context = Context(prec=200, Emin=MIN_EMIN, Emax=MAX_EMAX)
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        with localcontext(context):
            return _contact_path_document(board, contacts, scalar_dc=scalar_dc)
    except DecimalException:
        return table(
            freeze(
                {
                    "net": contacts[0].net,
                    "contacts": tuple(contact.authored for contact in contacts),
                    "basis": "declared-copper",
                    "status": "unverified",
                    "reason": "exact-arithmetic-unavailable",
                    "fields": ("board",),
                }
            )
        )


def _contact_path_document(
    board: board_model.Board,
    contacts: tuple[BoardContact, ...],
    *,
    scalar_dc: bool = False,
) -> Table:
    result: dict[str, object] = {
        "net": contacts[0].net,
        "contacts": tuple(contact.authored for contact in contacts),
        "basis": "declared-copper",
    }

    def unavailable(reason: str, *fields: str) -> Table:
        return table(freeze({**result, "status": "unverified", "reason": reason, "fields": fields}))

    if len(contacts) != 2 or len({contact.net for contact in contacts}) != 1:
        return unavailable(
            "incompatible-contacts" if scalar_dc else "incompatible-ports",
            "sink" if scalar_dc else "ports",
        )
    try:
        for field, values in (
            ("placement.modules", board.placement.modules),
            ("placement.via_structures", board.placement.via_structures),
            ("routing.via_arrays", board.routing.via_arrays),
        ):
            if values:
                raise _ReturnContinuityUnavailable("unsupported-conductors", (field,))
        canonical_indexes = copper_indexes(board)
        inspected_routes, inspected_vias = inspected_routing(board)

        def shape_field(index: int) -> str:
            return f"copper.shapes[index={canonical_indexes[index]}]"

        stack_layers = tuple(
            layer.name
            for layer in board.technology.effective_layers
            if layer.function is not board_model.LayerFunction.DIELECTRIC
        )
        if set(stack_layers) != {"TOP", "BOTTOM"}:
            raise _ReturnContinuityUnavailable("unsupported-stackup", ("technology.stackups",))
        for via, field in inspected_vias:
            if not via.from_layer or not via.to_layer:
                raise _ReturnContinuityUnavailable("unresolved-span", (field,))
            if via.from_layer not in stack_layers or via.to_layer not in stack_layers:
                raise _ReturnContinuityUnavailable("unsupported-span", (field,))
            if {via.from_layer, via.to_layer} != {"TOP", "BOTTOM"}:
                raise _ReturnContinuityUnavailable("unsupported-span", (field,))
        pin_metals = _return_pin_metals(board)
        terminal_layers = {metal.owner: metal.layer for metal in pin_metals}
        metals = list(pin_metals)
        via_owners: set[str] = set()
        plated_vias: set[str] = set()
        via_nets: dict[str, str] = {}
        for via, owner in inspected_vias:
            via_nets[owner] = via.net
            recipe = next((item for item in board.padstacks if item.name == via.padstack), None)
            if not isinstance(recipe, Padstack):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            if (
                recipe.usage != "THROUGH_VIA"
                or recipe.drill.kind != "CIRCLE_DRILL"
                or recipe.drill.offset.x
                or recipe.drill.offset.y
                or recipe.plural_via
                or recipe.drill.manufacturing.actual
                or recipe.drill.manufacturing.counter
                or recipe.drill.manufacturing.backdrill
                or recipe.drill.manufacturing.multidrill
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            pads: dict[str, Pad] = {}
            for pad in recipe.pads:
                if pad.category == "REGULAR" and pad.selector.upper() in {"TOP", "BOTTOM"}:
                    pads[pad.selector.upper()] = pad
            if (
                len(recipe.pads) != 2
                or set(pads) != {"TOP", "BOTTOM"}
                or any(
                    pad.shape != "RECTANGLE" or pad.offset.x or pad.offset.y
                    for pad in pads.values()
                )
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            via_owners.add(owner)
            if recipe.drill.plating == "PLATED":
                plated_vias.add(owner)
            elif recipe.drill.plating != "NON_PLATED":
                raise _ReturnContinuityUnavailable("unsupported-plating", (owner,))
            for layer, pad in pads.items():
                width = pad.width
                height = pad.height
                hole_side = recipe.drill.width
                if min(width, height) <= hole_side:
                    raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
                box = _return_centered((via.at.x, via.at.y), width, height)
                bore = _return_centered((via.at.x, via.at.y), hole_side, hole_side)
                possible_bore = _return_centered(
                    (via.at.x, via.at.y),
                    hole_side * Decimal("0.7"),
                    hole_side * Decimal("0.7"),
                )
                metal = _ReturnMetal(owner, layer, via.net, box, (bore,), (possible_bore,))
                metals.append(metal)
        for index, shape in enumerate(board.copper.shapes):
            field = shape_field(index)
            if shape.kind is not board_model.ShapeKind.STATIC or shape.parameters is not None:
                raise _ReturnContinuityUnavailable("unresolved-fill", (field,))
            box = _return_rectangle(shape.boundary)
            if box is None:
                raise _ReturnContinuityUnavailable("unsupported-geometry", (field,))
            holes: list[_ReturnBox] = []
            for void_index, void in enumerate(shape.voids):
                hole = _return_rectangle(void)
                if hole is None:
                    raise _ReturnContinuityUnavailable(
                        "unsupported-geometry", (f"{field}.voids[index={void_index}]",)
                    )
                holes.append(hole)
            metals.append(_ReturnMetal(field, shape.layer, shape.net, box, tuple(holes)))
        for route, owner in inspected_routes:
            for segment in route.segments:
                if (
                    not isinstance(segment.geometry, Line)
                    or route.dynamic_fillet
                    or segment.taper
                    or segment.static_fillet
                    or segment.route_tab
                ):
                    raise _ReturnContinuityUnavailable("unsupported-route", (owner,))
                width = segment.width if segment.width is not None else route.width
                start, end = segment.geometry.start, segment.geometry.end
                if start.x != end.x and start.y != end.y:
                    raise _ReturnContinuityUnavailable("unsupported-route", (owner,))
                radius = width / 2
                inner = (
                    (min(start.x, end.x), start.y - radius, max(start.x, end.x), start.y + radius)
                    if start.y == end.y
                    else (
                        start.x - radius,
                        min(start.y, end.y),
                        start.x + radius,
                        max(start.y, end.y),
                    )
                )
                metals.append(
                    _ReturnMetal(
                        owner,
                        route.layer,
                        route.net,
                        inner,
                        stroke_radius=radius,
                        stroke_axis=0 if start.y == end.y else 1,
                        possible_box=(
                            min(start.x, end.x) - radius,
                            min(start.y, end.y) - radius,
                            max(start.x, end.x) + radius,
                            max(start.y, end.y) + radius,
                        ),
                    )
                )
        bores = tuple(metal for metal in metals if metal.owner in via_owners)
        for index, first in enumerate(bores):
            for second in bores[index + 1 :]:
                if (
                    first.layer == second.layer
                    and first.owner != second.owner
                    and _return_box_contact(first.holes[0], second.holes[0], boundary=True)
                ):
                    raise _ReturnContinuityUnavailable(
                        "unsupported-drill-overlap", (first.owner, second.owner)
                    )
        all_metals = tuple(
            replace(
                metal,
                holes=metal.holes
                + tuple(hole for bore in bores if bore.layer == metal.layer for hole in bore.holes),
                possible_holes=(
                    metal.possible_holes if metal.possible_holes is not None else metal.holes
                )
                + tuple(
                    hole
                    for bore in bores
                    if bore.layer == metal.layer
                    for hole in (bore.possible_holes or ())
                ),
            )
            for metal in metals
        )
        if any(metal.layer not in stack_layers for metal in all_metals):
            raise _ReturnContinuityUnavailable("unsupported-layer", ("copper.shapes", "routing"))
        all_metals = _stackup_coverage(board, all_metals, via_owners)
        lower, lower_pieces, lower_by_owner, lower_collisions = _return_graph(
            all_metals, frozenset(via_owners), frozenset(plated_vias), definite=True
        )
        upper, upper_pieces, upper_by_owner, upper_collisions = _return_graph(
            all_metals, frozenset(via_owners), frozenset(plated_vias), definite=False
        )
        start_layer = terminal_layers.get(contacts[0].authored)
        end_layer = terminal_layers.get(contacts[1].authored)
        if start_layer is None or end_layer is None:
            return unavailable(
                "unsupported-terminal-layer",
                *(
                    contact.authored
                    for contact, layer in zip(contacts, (start_layer, end_layer), strict=True)
                    if layer is None
                ),
            )
        start_key = (contacts[0].authored, start_layer)
        end_key = (contacts[1].authored, end_layer)
        start_pieces = lower_by_owner.get(start_key, ())
        end_pieces = lower_by_owner.get(end_key, ())
        if not start_pieces or not end_pieces:
            coverage = tuple(
                dict.fromkeys(
                    field
                    for metal in all_metals
                    if metal.owner in {contacts[0].authored, contacts[1].authored}
                    for field in metal.coverage
                )
            )
            if not coverage:
                return unavailable(
                    "unsupported-terminal-layer",
                    *(
                        contact.authored
                        for contact, pieces in zip(
                            contacts, (start_pieces, end_pieces), strict=True
                        )
                        if not pieces
                    ),
                )

        def terminal(
            contact: BoardContact,
            pieces: tuple[_ReturnPiece, ...],
        ) -> dict[str, object]:
            layer = terminal_layers[contact.authored]
            opposite_layer = "BOTTOM" if layer == "TOP" else "TOP"
            direct_vias: set[str] = set()
            landings: list[dict[str, str]] = []
            for via_owner in sorted(via_owners):
                if via_nets[via_owner] != contact.net:
                    continue
                via_on_layer = lower_by_owner.get((via_owner, layer), ())
                if any(
                    _return_box_contact(piece.box, lower_pieces[v].box, boundary=False)
                    for piece in pieces
                    for v in via_on_layer
                ):
                    direct_vias.add(via_owner)
                    if via_owner not in plated_vias:
                        continue
                    for shape_index in range(len(board.copper.shapes)):
                        owner = shape_field(shape_index)
                        shape = board.copper.shapes[shape_index]
                        if shape.layer != opposite_layer or shape.net != contact.net:
                            continue
                        shape_opposite = lower_by_owner.get((owner, opposite_layer), ())
                        if any(
                            _return_box_contact(
                                lower_pieces[v].box, lower_pieces[s].box, boundary=False
                            )
                            for v in lower_by_owner.get((via_owner, opposite_layer), ())
                            for s in shape_opposite
                        ):
                            landings.append(
                                {"via": via_owner, "layer": opposite_layer, "shape": owner}
                            )
            vias = sorted(direct_vias)
            return {
                "contact": contact.authored,
                "layer": layer,
                "vias": vias,
                "top_vias": vias if layer == "TOP" else [],
                "landings": sorted(landings, key=lambda item: (item["via"], item["shape"])),
            }

        terminals = [
            terminal(
                contacts[0],
                tuple(lower_pieces[i] for i in start_pieces),
            ),
            terminal(
                contacts[1],
                tuple(lower_pieces[i] for i in end_pieces),
            ),
        ]
        upper_starts = upper_by_owner.get(start_key, ())
        upper_ends = upper_by_owner.get(end_key, ())
        lower_route = _return_path(lower, start_pieces, end_pieces)
        upper_route = _return_path(upper, upper_starts, upper_ends)
        lower_component = _return_reachable(lower, start_pieces + end_pieces)
        upper_component = _return_reachable(upper, upper_starts + upper_ends)

        def relevant(
            collisions: tuple[tuple[int, int], ...],
            component: set[int],
            pieces: tuple[_ReturnPiece, ...],
        ) -> tuple[tuple[str, str], ...]:
            return tuple(
                sorted(
                    {
                        (
                            min(pieces[first].metal.owner, pieces[second].metal.owner),
                            max(pieces[first].metal.owner, pieces[second].metal.owner),
                        )
                        for first, second in collisions
                        if first in component or second in component
                    }
                )
            )

        definite_conflicts = relevant(lower_collisions, lower_component, lower_pieces)
        if definite_conflicts:
            return table(
                freeze(
                    {
                        **result,
                        "status": "conflict",
                        "reason": "distinct-net-contact",
                        "pairs": definite_conflicts,
                    }
                )
            )
        possible_conflicts = relevant(upper_collisions, upper_component, upper_pieces)
        coverage_pieces = upper_component | {
            index
            for pair in upper_collisions
            if any(index in upper_component for index in pair)
            for index in pair
        }
        coverage = tuple(
            dict.fromkeys(
                field
                for index in sorted(coverage_pieces)
                for field in upper_pieces[index].metal.coverage
            )
        )
        if possible_conflicts:
            return table(
                freeze(
                    {
                        **result,
                        "status": "unverified",
                        "reason": "possible-distinct-net-contact",
                        "pairs": possible_conflicts,
                        **({"fields": coverage} if coverage else {}),
                    }
                )
            )
        if lower_route is not None:
            owners: list[str] = []
            for index in lower_route:
                owner = lower_pieces[index].metal.owner
                if not owners or owners[-1] != owner:
                    owners.append(owner)
            return table(
                freeze(
                    {**result, "terminals": terminals, "status": "connected", "path": tuple(owners)}
                )
            )
        if upper_route is not None:
            if coverage:
                return table(
                    freeze(
                        {
                            **result,
                            "terminals": terminals,
                            "status": "unverified",
                            "reason": "stackup-coverage-unverified",
                            "fields": coverage,
                        }
                    )
                )
            lower_edges = {
                frozenset((lower_pieces[first].metal.owner, lower_pieces[second].metal.owner))
                for first, neighbors in lower.items()
                for second in neighbors
            }
            uncertain = {
                upper_pieces[index].metal.owner
                for first, second in zip(upper_route, upper_route[1:], strict=False)
                if frozenset((upper_pieces[first].metal.owner, upper_pieces[second].metal.owner))
                not in lower_edges
                and upper_pieces[first].metal.owner != upper_pieces[second].metal.owner
                for index in (first, second)
            }
            if not uncertain:
                uncertain = {upper_pieces[index].metal.owner for index in upper_route}
            return table(
                freeze(
                    {
                        **result,
                        "terminals": terminals,
                        "status": "unverified",
                        "reason": "contact-unresolved",
                        "fields": tuple(sorted(uncertain)),
                    }
                )
            )
        if scalar_dc and not board.routing.vias and not board.routing.routes:
            rail_shapes = tuple(
                metal
                for metal in metals
                if metal.net == contacts[0].net and metal.owner.startswith("copper.shapes[")
            )
            if len(rail_shapes) == 2 and not any(metal.holes for metal in rail_shapes):
                first, second = rail_shapes
                terminal_metals = tuple(
                    next(metal for metal in metals if metal.owner == contact.authored)
                    for contact in contacts
                )
                first_matches_start = _return_box_contact(
                    terminal_metals[0].box, first.box, boundary=False
                ) and _return_box_contact(terminal_metals[1].box, second.box, boundary=False)
                second_matches_start = _return_box_contact(
                    terminal_metals[0].box, second.box, boundary=False
                ) and _return_box_contact(terminal_metals[1].box, first.box, boundary=False)
                aligned = first_matches_start or second_matches_start
                if aligned:
                    terminal_shapes = (
                        ((first, start_layer), (second, end_layer))
                        if first_matches_start
                        else ((second, start_layer), (first, end_layer))
                    )
                    fields = tuple(sorted(metal.owner for metal in rail_shapes))
                    if first.layer == second.layer == start_layer == end_layer:
                        return table(
                            freeze(
                                {
                                    **result,
                                    "status": "separated",
                                    "reason": "coplanar-gap",
                                    "fields": fields,
                                }
                            )
                        )
                    if _return_box_contact(first.box, second.box, boundary=False):
                        displaced = tuple(
                            sorted(
                                metal.owner
                                for metal, terminal_layer in terminal_shapes
                                if metal.layer != terminal_layer
                            )
                        )
                        if not displaced and start_layer != end_layer:
                            displaced = tuple(sorted(metal.owner for metal in rail_shapes))
                        return table(
                            freeze(
                                {
                                    **result,
                                    "status": "separated",
                                    "reason": "layer-discontinuity",
                                    "fields": displaced,
                                }
                            )
                        )
        if any(not item["vias"] for item in terminals):
            reason = "no-pad-via-contact"
        elif any(not plated_vias.intersection(cast(list[str], item["vias"])) for item in terminals):
            reason = "no-conducting-barrel"
        elif any(not item["landings"] for item in terminals):
            reason = "no-via-shape-contact"
        else:
            reason = "separate-islands"
        return table(
            freeze({**result, "terminals": terminals, "status": "separated", "reason": reason})
        )
    except _ReturnContinuityUnavailable as refusal:
        return unavailable(refusal.reason, *refusal.fields)
