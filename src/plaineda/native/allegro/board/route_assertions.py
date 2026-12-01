"""Bounded SMD and through-via admission and independent branch contact evidence."""

from dataclasses import replace

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.board.ports import RouteContact
from plaineda.board.validation import pin_selector_map
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Path, Point
from plaineda.footprint.contacts import PadstackRef
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import Foreign, Observation


def _participants(
    board: m.Board, route: m.Route, at: Point
) -> tuple[frozenset[str], tuple[m.ViaLocator, ...]]:
    """Resolve the characterized physical participants, including omitted assertions."""
    selectors = pin_selector_map(board)
    membership = {pin: net.name for net in board.logical.nets for pin in net.pins}
    definitions = {item.id.value: item.footprint for item in board.footprints}
    pins: set[str] = set()
    for component in board.placement.components:
        if route.layer != component.side.value.upper():
            continue
        footprint = definitions[component.footprint]
        sources = Sources.resolved(footprint)
        for pin in sources.pins:
            recipe = next(
                pad
                for pad in sources.padstacks
                if (
                    pad.name == pin.padstack.value
                    if isinstance(pin.padstack, PadstackRef)
                    else pad.id == pin.padstack
                )
            )
            if (
                recipe.usage == "SMD"
                and recipe.drill.kind == "NONE"
                and component_pin_position(board, component, footprint, pin) == at
            ):
                pins.update(
                    key
                    for key, selected in selectors.items()
                    if selected == (component.refdes, pin.number)
                    and membership.get(key) == route.net
                )
    recipes = {item.name: item for item in board.padstacks}
    vias = tuple(
        m.ViaLocator(via.at, via.padstack, via.from_layer, via.to_layer)
        for via in board.routing.vias
        if via.net == route.net
        and via.at == at
        and (via.from_layer, via.to_layer) == ("TOP", "BOTTOM")
        and recipes[via.padstack].drill.plating == "PLATED"
        and route.layer in {"TOP", "BOTTOM"}
    )
    return frozenset(pins), vias


def validate(board: m.Board) -> None:
    """Admit assertions only on the characterized direct SMD-to-through-via route."""
    for index, route in enumerate(board.routing.routes):
        assertions = tuple(
            (f"{end}_{kind}", getattr(route, f"{end}_{kind}"))
            for end in ("start", "end")
            for kind in ("pin", "via")
            if getattr(route, f"{end}_{kind}")
        )
        if not assertions:
            continue
        combinations: list[m.Route] = []
        if len(route.segments) == 1 and isinstance(route.segments[0].geometry, Line):
            start = _participants(board, route, route.segments[0].geometry.start)
            end = _participants(board, route, route.segments[0].geometry.end)
            for pin_end, pin_candidates, via_candidates in (
                ("start", start[0], end[1]),
                ("end", end[0], start[1]),
            ):
                if len(via_candidates) == 1:
                    combinations.extend(
                        replace(
                            route,
                            start_pin=pin if pin_end == "start" else "",
                            end_pin=pin if pin_end == "end" else "",
                            start_via=via_candidates[0] if pin_end == "end" else None,
                            end_via=via_candidates[0] if pin_end == "start" else None,
                        )
                        for pin in pin_candidates
                    )
        # Filter cumulatively so the first assertion outside the physical pair is located.
        for field, value in assertions:
            combinations = [pair for pair in combinations if getattr(pair, field) == value]
            if not combinations:
                raise PlainEDAError(
                    "BOARD_UNSUPPORTED_NATIVE_SLICE",
                    "Endpoint assertions require a direct straight SMD-origin-to-plated-"
                    "through-via route on the pin conductor and net, in either direction.",
                    f"routing.routes[index={index}].{field}",
                )


def read(board: m.Board, observed: Observation) -> tuple[RouteContact, ...]:
    """Prove contacts from reciprocal branch membership, net and endpoint position."""
    if not board.routing.routes:
        return ()
    pins = connections.pins(observed)
    contacts: list[RouteContact] = []
    for path in observed.objects:
        attrs = dict(path.attributes.entries)
        if attrs.get("objType") != "path" or attrs.get("isEtch") is not True:
            continue
        branch = attrs.get("branch")
        net = attrs.get("net")
        if not isinstance(branch, Foreign) or not isinstance(net, Foreign):
            continue
        net_name = observed.object(net.representation).attributes.get("name")
        decoded = geometry(path, observed, board.units)
        if not isinstance(decoded, Path):
            continue
        directions = (decoded.segments,)
        if len(decoded.segments) == 1 and isinstance(decoded.segments[0], Line):
            line = decoded.segments[0]
            directions += ((Line(line.end, line.start),),)
        matches = [
            route
            for route in board.routing.routes
            if route.net == net_name
            and "ETCH/" + route.layer == attrs.get("layer")
            and tuple(segment.geometry for segment in route.segments) in directions
        ]
        if len(matches) != 1:
            continue
        route = matches[0]
        children = related(
            observed.object(branch.representation).attributes.get("children"), observed
        )
        if path.locator not in {child.locator for child in children}:
            continue

        for child in children:
            fields = dict(child.attributes.entries)
            if fields.get("branch") != branch or fields.get("net") != net:
                continue
            if fields.get("objType") not in {"pin", "via"}:
                continue
            at = native_point(fields.get("xy"), board.units)
            if at not in (route.segments[0].geometry.start, route.segments[-1].geometry.end):
                continue
            if fields.get("objType") == "pin":
                for selector, pin in pins.items():
                    if pin.locator == child.locator:
                        contacts.append(RouteContact(route, at, pin=selector))
            elif fields.get("isThrough") is True:
                for via in board.routing.vias:
                    if (
                        via.net == route.net
                        and via.at == at
                        and via.padstack == fields.get("name")
                        and fields.get("startEnd") == ("ETCH/TOP", "ETCH/BOTTOM")
                    ):
                        contacts.append(
                            RouteContact(
                                route,
                                at,
                                via=m.ViaLocator(at, via.padstack, via.from_layer, via.to_layer),
                            )
                        )
    return tuple(contacts)
