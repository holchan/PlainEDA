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
from plaineda.board.conductor_coverage import (
    Box,
    CoverageUnavailable,
    Metal,
    box_contact,
    centered,
    intersection,
    metal_pieces,
    rectangle,
    stackup_coverage,
    via_metals,
)
from plaineda.board.placement import component_pin_position
from plaineda.board.source_selectors import copper_positions, inspected_routing
from plaineda.core.composition import field_part, field_path, selector_parts
from plaineda.core.document import Table, canonical_json, freeze, sequence, table
from plaineda.core.geometry import Line
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.footprint.contacts import Padstack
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


@dataclass(frozen=True)
class _ReturnPiece:
    metal: Metal
    box: Box
    index: int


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
    metals: tuple[Metal, ...],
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
        for index, box in enumerate(metal_pieces(metal, definite=definite)):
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
            touching = box_contact(first.box, second.box, boundary=not definite)
            if first.metal.owner == second.metal.owner:
                left, bottom, right, top = intersection(first.box, second.box)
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
) -> tuple[Metal, ...]:
    definitions = {definition.id.value: definition.footprint for definition in board.footprints}
    membership = {pin: net.name for net in board.logical.nets for pin in net.pins}
    metals: list[Metal] = []
    for component in board.placement.components:
        footprint = definitions.get(component.footprint)
        if footprint is None:
            raise CoverageUnavailable(
                "unsupported-contact", (f"placement.components[{component.refdes}]",)
            )
        if component.pin_overrides:
            raise CoverageUnavailable(
                "unsupported-contact", (f"placement.components[{component.refdes}].pin_overrides",)
            )
        sources = Sources.resolved(footprint)
        if sources.vias or sources.artworks:
            raise CoverageUnavailable(
                "unsupported-conductors", (f"placement.components[{component.refdes}]",)
            )
        recipes = {recipe.name: recipe for recipe in sources.padstacks}
        for pin in sources.pins:
            owner = f"{component.refdes}.{pin.number}"
            if pin.kind != "NUMBERED" or owner not in membership:
                raise CoverageUnavailable("unsupported-contact", (owner,))
            if only is not None and owner not in only:
                continue
            recipe = recipes.get(pin.padstack.value)
            if not isinstance(recipe, Padstack):
                raise CoverageUnavailable("unsupported-contact", (owner,))
            if (
                pin.mirrored
                or pin.rotation
                or component.rotation % Decimal(90)
                or recipe.usage != "SMD"
                or recipe.drill.kind != "NONE"
            ):
                raise CoverageUnavailable("unsupported-contact", (owner,))
            pads = tuple(pad for pad in recipe.pads if pad.category == "REGULAR")
            if len(pads) != 1:
                raise CoverageUnavailable("unsupported-contact", (owner,))
            pad = pads[0]
            if (
                pad.shape != "RECTANGLE"
                or pad.offset.x
                or pad.offset.y
                or pad.selector.upper() not in {"TOP", "BOTTOM"}
            ):
                raise CoverageUnavailable("unsupported-contact", (owner,))
            anchor = component_pin_position(board, component, footprint, pin)
            if anchor is None:
                raise CoverageUnavailable("unsupported-contact", (owner,))
            width = footprint.units.convert(pad.width, board.units)
            height = footprint.units.convert(pad.height, board.units)
            if int(component.rotation / 90) % 2:
                width, height = height, width
            layer = pad.selector.upper()
            if component.side is board_model.Side.BOTTOM:
                layer = "BOTTOM" if layer == "TOP" else "TOP"
            metals.append(
                Metal(
                    owner,
                    layer,
                    membership[owner],
                    centered((anchor.x, anchor.y), width, height),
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
            if field.startswith("routing.vias["):
                reading = application.read(projected, (*field_path(field)[:2], "span_coverage"))
                if reading is not None:
                    origins.extend(reading.origins)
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
                raise CoverageUnavailable("unsupported-conductors", (field,))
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
            raise CoverageUnavailable("unsupported-stackup", ("technology.stackups",))
        pin_metals = _return_pin_metals(board)
        terminal_layers = {metal.owner: metal.layer for metal in pin_metals}
        metals = list(pin_metals)
        via_owners: set[str] = set()
        plated_vias: set[str] = set()
        via_nets: dict[str, str] = {}
        for via, owner in inspected_vias:
            via_nets[owner] = via.net
            unresolved_span = not via.from_layer or not via.to_layer
            if unresolved_span and via.net == contacts[0].net:
                raise CoverageUnavailable("unresolved-span", (owner,))
            # Foreign unknown spans still participate in possible short detection;
            # they cannot invalidate an independently clear supply elsewhere.
            lands = via_metals(board, via, owner, possible_span=unresolved_span)
            via_owners.add(owner)
            recipe = next(item for item in board.padstacks if item.name == via.padstack)
            if recipe.drill.plating == "PLATED":
                plated_vias.add(owner)
            metals.extend(lands)
        for index, shape in enumerate(board.copper.shapes):
            field = shape_field(index)
            if shape.kind is not board_model.ShapeKind.STATIC or shape.parameters is not None:
                raise CoverageUnavailable("unresolved-fill", (field,))
            box = rectangle(shape.boundary)
            if box is None:
                raise CoverageUnavailable("unsupported-geometry", (field,))
            holes: list[Box] = []
            for void_index, void in enumerate(shape.voids):
                hole = rectangle(void)
                if hole is None:
                    raise CoverageUnavailable(
                        "unsupported-geometry", (f"{field}.voids[index={void_index}]",)
                    )
                holes.append(hole)
            metals.append(Metal(field, shape.layer, shape.net, box, tuple(holes)))
        for route, owner in inspected_routes:
            for segment in route.segments:
                if (
                    not isinstance(segment.geometry, Line)
                    or route.dynamic_fillet
                    or segment.taper
                    or segment.static_fillet
                    or segment.route_tab
                ):
                    raise CoverageUnavailable("unsupported-route", (owner,))
                width = segment.width if segment.width is not None else route.width
                start, end = segment.geometry.start, segment.geometry.end
                if start.x != end.x and start.y != end.y:
                    raise CoverageUnavailable("unsupported-route", (owner,))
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
                    Metal(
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
                    and box_contact(first.holes[0], second.holes[0], boundary=True)
                ):
                    raise CoverageUnavailable(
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
            raise CoverageUnavailable("unsupported-layer", ("copper.shapes", "routing"))
        all_metals = stackup_coverage(board, all_metals, via_owners)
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
                    box_contact(piece.box, lower_pieces[v].box, boundary=False)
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
                            box_contact(lower_pieces[v].box, lower_pieces[s].box, boundary=False)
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
                first_matches_start = box_contact(
                    terminal_metals[0].box, first.box, boundary=False
                ) and box_contact(terminal_metals[1].box, second.box, boundary=False)
                second_matches_start = box_contact(
                    terminal_metals[0].box, second.box, boundary=False
                ) and box_contact(terminal_metals[1].box, first.box, boundary=False)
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
                    if box_contact(first.box, second.box, boundary=False):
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
    except CoverageUnavailable as refusal:
        return unavailable(refusal.reason, *refusal.fields)
