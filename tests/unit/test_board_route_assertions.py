"""Discriminate optional source assertions from independently observed contacts."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.ports import BoardObservation, RouteContact
from plaineda.board.route_assertions import physical, reversed_line, verified_board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board import route_assertions
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.board.port import PROFILE, preflight
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject
from tests.fixtures.board_route_assertions import asserted_board
from tests.support import temporary_directory
from tests.unit.test_board_application import invoke
from tests.unit.test_board_native import observation


def measured(board, reverse=False):
    route = physical(board.routing.routes[0])
    if reverse:
        route = reversed_line(route)
    actual = replace(board, routing=replace(board.routing, routes=(route,)))
    asserted = asserted_board().routing.routes[0]
    contacts = (
        RouteContact(route, asserted.segments[0].geometry.start, pin="R1.1"),
        RouteContact(route, asserted.segments[-1].geometry.end, via=asserted.end_via),
    )
    return BoardObservation(actual, PROFILE.name, route_contacts=contacts)


class RouteAssertionTests(unittest.TestCase):
    def test_observed_line_direction_preserves_authored_contact_endpoints(self):
        board = asserted_board()
        line = board.routing.routes[0].segments[0].geometry
        pin_at = (line.start.x, line.start.y)
        via_at = (line.end.x, line.end.y)

        def obj(locator, **fields):
            return NativeObject(locator, Fields(tuple(fields.items())), None)

        pin = obj("pin", objType="pin", branch=Foreign("branch"), net=Foreign("net"), xy=pin_at)
        via = obj(
            "via",
            objType="via",
            branch=Foreign("branch"),
            net=Foreign("net"),
            xy=via_at,
            isThrough=True,
            name="BOARD_THROUGH",
            startEnd=("ETCH/TOP", "ETCH/BOTTOM"),
        )
        branch = obj("branch", children=tuple(Foreign(name) for name in ("path", "pin", "via")))
        path = obj(
            "path",
            objType="path",
            isEtch=True,
            branch=Foreign("branch"),
            net=Foreign("net"),
            layer="ETCH/BOTTOM",
            segments=(Foreign("line"),),
        )

        def raw(endpoints, participant=pin, owner=branch):
            return replace(
                observation(),
                objects=(
                    path,
                    participant,
                    via,
                    owner,
                    obj("net", name="NET_A"),
                    obj("line", objType="line", startEnd=endpoints),
                ),
            )

        with patch.object(route_assertions.connections, "pins", return_value={"R1.1": pin}):
            for reverse in (False, True):
                requested = asserted_board(reverse=reverse)
                decoded = measured(requested).board
                for endpoints in ((pin_at, via_at), (via_at, pin_at)):
                    with self.subTest(reverse=reverse, endpoints=endpoints):
                        contacts = route_assertions.read(decoded, raw(endpoints))
                        self.assertEqual(len(contacts), 2)
                        self.assertEqual(
                            compare(
                                requested,
                                verified_board(
                                    requested,
                                    BoardObservation(
                                        decoded, PROFILE.name, route_contacts=contacts
                                    ),
                                ),
                            ),
                            (),
                        )
                for participant, owner in (
                    (
                        replace(
                            pin,
                            attributes=obj(
                                "pin",
                                objType="pin",
                                branch=Foreign("branch"),
                                net=Foreign("other"),
                                xy=pin_at,
                            ).attributes,
                        ),
                        branch,
                    ),
                    (pin, obj("branch", children=(Foreign("path"), Foreign("via")))),
                    (
                        obj(
                            "pin",
                            objType="pin",
                            branch=Foreign("branch"),
                            net=Foreign("net"),
                            xy=via_at,
                        ),
                        branch,
                    ),
                ):
                    contacts = route_assertions.read(
                        decoded, raw((via_at, pin_at), participant, owner)
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        verified_board(
                            requested,
                            BoardObservation(decoded, PROFILE.name, route_contacts=contacts),
                        )
                    self.assertEqual(
                        caught.exception.diagnostic.location,
                        "routing.routes[index=0].end_pin"
                        if reverse
                        else "routing.routes[index=0].start_pin",
                    )

    def test_native_single_uniform_etch_line_endpoint_pair_is_undirected(self):
        base = observation()
        path = NativeObject(
            "path",
            Fields(
                (
                    ("objType", "path"),
                    ("isEtch", True),
                    ("segments", (Foreign("line"),)),
                )
            ),
            None,
        )
        line = NativeObject(
            "line",
            Fields(
                (
                    ("objType", "line"),
                    ("isEtch", True),
                    ("parent", Foreign("path")),
                    ("startEnd", ((D(0), D(0)), (D(5), D(0)))),
                    ("width", D(".2")),
                    ("net", None),
                    ("layer", "ETCH/TOP"),
                )
            ),
            None,
        )

        def sample(segment=line, owner=path):
            return replace(base, objects=(*base.objects, owner, segment))

        def changed(item, **fields):
            return replace(
                item, attributes=Fields(tuple({**dict(item.attributes.entries), **fields}.items()))
            )

        reverse = changed(line, startEnd=((D(5), D(0)), (D(0), D(0))))
        self.assertEqual(differences(sample(), sample(reverse)), ())
        for field, value in (
            ("width", D(".3")),
            ("layer", "ETCH/BOTTOM"),
            ("net", Foreign(base.root)),
            ("startEnd", ((D(6), D(0)), (D(0), D(0)))),
        ):
            with self.subTest(field=field):
                self.assertNotEqual(
                    differences(sample(), sample(changed(reverse, **{field: value}))), ()
                )
        for segment, owner in (
            (changed(line, isEtch=False), path),
            (changed(line, taperEndWidth=D(".4")), path),
            (line, changed(path, segments=(Foreign("line"), Foreign("line")))),
        ):
            reversed_segment = changed(segment, startEnd=((D(5), D(0)), (D(0), D(0))))
            with self.subTest(segment=segment, owner=owner):
                self.assertNotEqual(
                    differences(sample(segment, owner), sample(reversed_segment, owner)), ()
                )

    def test_offline_four_variants_and_source_roundtrip(self):
        for pin, via in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(pin=pin, via=via), temporary_directory() as root:
                board = asserted_board(pin, via)
                manifest = source.write_source(board, root / "board.toml")
                reloaded = source.load(manifest).value
                preflight(reloaded)
                self.assertEqual(compare(board, reloaded), ())
                self.assertEqual(compare(board, verified_board(board, measured(board))), ())

    def test_public_native_admission_requires_physical_pin_to_via_pair(self):
        board = asserted_board()
        route = board.routing.routes[0]
        component = board.placement.components[0]
        line = route.segments[0].geometry
        other = replace(component, refdes="R2", at=replace(component.at, x=component.at.x + D(5)))
        logical = replace(
            board.logical,
            nets=tuple(
                replace(net, pins=(*net.pins, "R2.1")) if net.name == route.net else net
                for net in board.logical.nets
            ),
        )
        pin_pair = replace(
            board,
            logical=logical,
            placement=replace(board.placement, components=(component, other)),
            routing=replace(board.routing, routes=(replace(route, end_pin="R2.1", end_via=None),)),
        )
        via = board.routing.vias[0]
        start_via = replace(via, at=line.start)
        locator = m.ViaLocator(start_via.at, via.padstack, via.from_layer, via.to_layer)
        via_pair = replace(
            board,
            placement=replace(
                board.placement,
                components=(replace(component, at=replace(component.at, y=component.at.y + D(5))),),
            ),
            routing=replace(
                board.routing,
                vias=(start_via, via),
                routes=(replace(route, start_pin="", start_via=locator),),
            ),
        )
        pin_only_without_via = replace(
            board,
            routing=replace(
                board.routing,
                vias=(replace(via, at=replace(via.at, y=via.at.y + D(1))),),
                routes=(replace(route, end_via=None),),
            ),
        )
        via_only_without_pin = replace(
            via_pair,
            routing=replace(via_pair.routing, routes=(replace(route, start_pin=""),)),
        )
        cases = [
            ("pin-to-pin", pin_pair, "end_pin"),
            ("via-to-via", via_pair, "start_via"),
            ("pin-to-copper", pin_only_without_via, "start_pin"),
            ("via-without-pin", via_only_without_pin, "end_via"),
            (
                "pin-only-at-via-end",
                replace(
                    pin_pair,
                    routing=replace(
                        pin_pair.routing,
                        routes=(replace(pin_pair.routing.routes[0], start_pin=""),),
                    ),
                ),
                "end_pin",
            ),
        ]
        cases += [
            (
                f"{name}-reversed",
                replace(
                    candidate,
                    routing=replace(
                        candidate.routing,
                        routes=(
                            replace(
                                reversed_line(candidate.routing.routes[0]),
                                start_pin=candidate.routing.routes[0].end_pin,
                                end_pin=candidate.routing.routes[0].start_pin,
                                start_via=candidate.routing.routes[0].end_via,
                                end_via=candidate.routing.routes[0].start_via,
                            ),
                        ),
                    ),
                ),
                "start_via"
                if name == "via-to-via"
                else field.replace("start", "END").replace("end", "start").replace("END", "end"),
            )
            for name, candidate, field in cases
        ]
        cases += [
            (f"supported-{pin}-{via}-{reverse}", asserted_board(pin, via, reverse), None)
            for pin, via in ((False, False), (True, False), (False, True), (True, True))
            for reverse in (False, True)
        ]
        for name, candidate, field in cases:
            with self.subTest(case=name), temporary_directory() as root:
                manifest = source.write_source(candidate, root / "board.toml")
                before = {p: p.read_bytes() for p in root.rglob("*.toml")}
                code, validation = invoke(["validate", str(manifest), "--portable"])
                self.assertEqual(code, 0)
                self.assertTrue(validation["valid"])
                code, inspected = invoke(["inspect", str(manifest)])
                self.assertEqual(code, 0)
                result = inspected["native_capabilities"]["preflight"]
                self.assertEqual(result["status"], "unsupported" if field else "supported")
                if field:
                    self.assertEqual(result["code"], "BOARD_UNSUPPORTED_NATIVE_SLICE")
                    self.assertEqual(result["location"], f"routing.routes[index=0].{field}")
                self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_source_diff_retains_assertions_and_direction(self):
        both = asserted_board()
        self.assertNotEqual(compare(both, asserted_board(False, False)), ())
        self.assertNotEqual(compare(both, asserted_board(reverse=True)), ())
        for reverse in (False, True):
            requested = asserted_board(reverse=reverse)
            self.assertEqual(
                compare(requested, verified_board(requested, measured(requested, True))), ()
            )

    def test_wrong_net_and_mismatched_via_locate_authored_field(self):
        board = asserted_board()
        route = board.routing.routes[0]
        for field, value, code in (
            ("start_pin", "R1.2", "BOARD_INVALID_ROUTE_ENDPOINT"),
            ("end_via", replace(route.end_via, padstack="MISSING"), "BOARD_INVALID_VIA_LOCATOR"),
        ):
            with self.subTest(field=field), self.assertRaises(PlainEDAError) as caught:
                replace(
                    board,
                    routing=replace(board.routing, routes=(replace(route, **{field: value}),)),
                )
            self.assertEqual(caught.exception.diagnostic.code, code)
            self.assertEqual(
                caught.exception.diagnostic.location, f"routing.routes[index=0].{field}"
            )

    def test_portable_pin_on_other_conductor_is_native_field_refusal(self):
        board = asserted_board(pin=True, via=False)
        route = replace(board.routing.routes[0], layer="TOP")
        invalid = replace(board, routing=replace(board.routing, routes=(route,)))
        source.from_data(source.data(invalid), footprints=invalid.footprints)
        with self.assertRaises(PlainEDAError) as caught:
            preflight(invalid)
        self.assertEqual(caught.exception.diagnostic.location, "routing.routes[index=0].start_pin")

    def test_missing_duplicate_wrong_endpoint_and_changed_route_fail_closed(self):
        board = asserted_board()
        observed = measured(board)
        contact = observed.route_contacts[0]
        for contacts in (
            (),
            observed.route_contacts[1:],
            (*observed.route_contacts, contact),
            (replace(contact, at=board.routing.vias[0].at), observed.route_contacts[1]),
        ):
            with self.subTest(contacts=contacts), self.assertRaises(PlainEDAError) as caught:
                verified_board(board, replace(observed, route_contacts=contacts))
            self.assertEqual(
                caught.exception.diagnostic.location, "routing.routes[index=0].start_pin"
            )
        changed = replace(observed.board.routing.routes[0], width=D("0.3"))
        with self.assertRaises(PlainEDAError):
            verified_board(
                board,
                replace(
                    observed,
                    board=replace(
                        observed.board, routing=replace(observed.board.routing, routes=(changed,))
                    ),
                ),
            )

    def test_unverified_assertion_cannot_publish_or_replace_destination(self):
        class MissingContactPort:
            profile = PROFILE

            def preflight(self, board):
                preflight(board)

            def materialize(self, plan, staging):
                native = staging / "candidate.brd"
                native.write_bytes(b"unpublished native candidate")
                return native

            def observe_reopened(self, native, staging):
                return replace(measured(asserted_board()), route_contacts=())

        with temporary_directory() as root:
            manifest = source.write_source(asserted_board(), root / "source/board.toml")
            destination = root / "result.brd"
            destination.write_bytes(b"existing destination")
            with self.assertRaises(PlainEDAError) as caught:
                engine.build(
                    manifest, destination, root / "state", MissingContactPort(), replace=True
                )
            self.assertEqual(
                caught.exception.diagnostic.code, "BOARD_NATIVE_ROUTE_ASSERTION_UNPROVED"
            )
            self.assertEqual(destination.read_bytes(), b"existing destination")
