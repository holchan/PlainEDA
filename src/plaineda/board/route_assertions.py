"""Reconcile authored assertions only with independently measured route contacts."""

from dataclasses import replace

from plaineda.board.model import Board, Route
from plaineda.board.ports import BoardObservation
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line


def physical(route: Route) -> Route:
    """Retain all route facts except the optional source endpoint assertions."""
    return replace(route, start_pin="", end_pin="", start_via=None, end_via=None)


def reversed_line(route: Route) -> Route | None:
    """Reverse only the bounded direct straight route, retaining its other facts."""
    if len(route.segments) != 1 or not isinstance(route.segments[0].geometry, Line):
        return None
    segment = route.segments[0]
    return replace(
        route,
        segments=(replace(segment, geometry=Line(segment.geometry.end, segment.geometry.start)),),
    )


def verified_board(expected: Board, observation: BoardObservation) -> Board:
    """Carry each assertion into comparison after unique route and contact proof."""
    actual = observation.board
    routes = list(actual.routing.routes)
    used: set[int] = set()
    for index, requested in enumerate(expected.routing.routes):
        assertions = (
            ("start_pin", requested.start_pin, requested.segments[0].geometry.start),
            ("end_pin", requested.end_pin, requested.segments[-1].geometry.end),
            ("start_via", requested.start_via, requested.segments[0].geometry.start),
            ("end_via", requested.end_via, requested.segments[-1].geometry.end),
        )
        ordinal: int | None = None
        for field, value, at in assertions:
            if not value:
                continue
            location = f"routing.routes[index={index}].{field}"
            matches = [
                (ordinal, route)
                for ordinal, route in enumerate(actual.routing.routes)
                if physical(requested) in (physical(route), reversed_line(physical(route)))
            ]
            if len(matches) != 1 or matches[0][0] in used:
                raise PlainEDAError(
                    "BOARD_NATIVE_ROUTE_ASSERTION_UNPROVED",
                    "The asserted route has no unique independently reopened correspondence.",
                    location,
                )
            ordinal, observed_route = matches[0]
            contacts = [
                contact
                for contact in observation.route_contacts
                if contact.route == observed_route
                and contact.at == at
                and (contact.pin == value if field.endswith("pin") else contact.via == value)
            ]
            if len(contacts) != 1:
                raise PlainEDAError(
                    "BOARD_NATIVE_ROUTE_ASSERTION_UNPROVED",
                    "The asserted endpoint is absent or ambiguous in the reopened route branch.",
                    location,
                )
            # Orient the measured geometry to the authored direction before adding
            # the proven assertion. Widths, policies and all other facts survive.
            oriented = routes[ordinal]
            if physical(oriented) != physical(requested):
                reverse = reversed_line(oriented)
                if reverse is None:
                    raise PlainEDAError(
                        "BOARD_NATIVE_ROUTE_ASSERTION_UNPROVED",
                        "Route direction is unproved.",
                        location,
                    )
                oriented = reverse
            routes[ordinal] = replace(oriented, **{field: value})
        if ordinal is not None:
            used.add(ordinal)
    return replace(actual, routing=replace(actual.routing, routes=tuple(routes)))
