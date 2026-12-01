"""Bounded SMD and through-via admission and independent branch contact evidence."""

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.board.ports import RouteContact
from plaineda.board.validation import pin_selector_map
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Path
from plaineda.footprint.contacts import PadstackRef
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import Foreign, Observation


def validate(board: m.Board) -> None:
    """Admit only exact SMD origins and uniquely selected plated through vias."""
    selectors = pin_selector_map(board)
    definitions = {item.id.value: item.footprint for item in board.footprints}
    membership = {pin: net.name for net in board.logical.nets for pin in net.pins}
    recipes = {item.name: item for item in board.padstacks}
    for index, route in enumerate(board.routing.routes):
        for end, at in (
            ("start", route.segments[0].geometry.start),
            ("end", route.segments[-1].geometry.end),
        ):
            for kind in ("pin", "via"):
                field = f"{end}_{kind}"
                value = getattr(route, field)
                if not value:
                    continue
                location = f"routing.routes[index={index}].{field}"
                admitted = False
                if len(route.segments) == 1 and isinstance(route.segments[0].geometry, Line):
                    if kind == "pin":
                        selected = selectors.get(value)
                        for component in board.placement.components:
                            if selected is None or component.refdes != selected[0]:
                                continue
                            footprint = definitions[component.footprint]
                            sources = Sources.resolved(footprint)
                            pads = {item.name: item for item in sources.padstacks}
                            for pin in sources.pins:
                                if pin.number != selected[1]:
                                    continue
                                recipe = (
                                    pads[pin.padstack.value]
                                    if isinstance(pin.padstack, PadstackRef)
                                    else next(
                                        pad for pad in sources.padstacks if pad.id == pin.padstack
                                    )
                                )
                                admitted = (
                                    recipe.usage == "SMD"
                                    and recipe.drill.kind == "NONE"
                                    and route.layer == component.side.value.upper()
                                    and membership.get(value) == route.net
                                    and component_pin_position(board, component, footprint, pin)
                                    == at
                                )
                    else:
                        matches = [
                            via
                            for via in board.routing.vias
                            if m.ViaLocator(via.at, via.padstack, via.from_layer, via.to_layer)
                            == value
                            and via.net == route.net
                            and via.at == at
                        ]
                        if len(matches) == 1:
                            via = matches[0]
                            recipe = recipes[via.padstack]
                            admitted = (
                                (via.from_layer, via.to_layer) == ("TOP", "BOTTOM")
                                and recipe.drill.plating == "PLATED"
                                and route.layer in {"TOP", "BOTTOM"}
                            )
                if not admitted:
                    raise PlainEDAError(
                        "BOARD_UNSUPPORTED_NATIVE_SLICE",
                        "Endpoint assertions require a direct straight route at a same-net SMD "
                        "origin on its conductor or one uniquely selected plated through via.",
                        location,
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
