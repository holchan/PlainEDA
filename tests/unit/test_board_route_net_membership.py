"""Native etch paths require explicit named-net membership before acquisition."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board.routing import read
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def route_observation():
    def obj(key, kind, **attributes):
        return NativeObject(
            key, Fields(tuple(sorted({"objType": kind, **attributes}.items()))), None
        )

    return Observation(
        "design",
        ("LAYOUT", "BOARD"),
        (
            obj("design", "design", nets=(Foreign("net"),)),
            obj("net", "net", name="SIGNAL"),
            obj(
                "healthy",
                "path",
                layer="ETCH/TOP",
                isEtch=True,
                net=Foreign("net"),
                segments=(Foreign("line-1"),),
            ),
            obj(
                "candidate",
                "path",
                layer="ETCH/TOP",
                isEtch=True,
                net=Foreign("net"),
                segments=(Foreign("line-2"),),
            ),
            obj("line-1", "line", startEnd=((D(0), D(0)), (D(1), D(0))), width=D("0.2")),
            obj("line-2", "line", startEnd=((D(0), D(2)), (D(1), D(2))), width=D("0.3")),
            obj("top", "xsection", name="TOP", layerType="CONDUCTOR"),
            obj("bottom", "xsection", name="BOTTOM", layerType="CONDUCTOR"),
        ),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (
            ("board_stackups", (("PRIMARY", (Foreign("top"), Foreign("bottom"))),)),
            ("board_zone_index", ()),
        ),
    )


class BoardRouteNetMembershipTests(unittest.TestCase):
    def test_named_net_routes_preserve_both_disjoint_conductors(self):
        board = read(route_observation())
        self.assertEqual(len(board.routing.routes), 2)
        self.assertEqual({route.net for route in board.routing.routes}, {"SIGNAL"})
        self.assertEqual({route.width for route in board.routing.routes}, {D("0.2"), D("0.3")})

    def test_etch_with_missing_or_invalid_net_relation_refuses_instead_of_disappearing(self):
        baseline = route_observation()
        for relation in (None, "missing", "SIGNAL", False, Foreign("top")):
            with self.subTest(relation=relation):
                objects = tuple(
                    replace(
                        obj,
                        attributes=Fields(
                            tuple(
                                (key, relation if key == "net" else value)
                                for key, value in obj.attributes.entries
                                if key != "net" or relation != "missing"
                            )
                        ),
                    )
                    if obj.locator == "candidate"
                    else obj
                    for obj in baseline.objects
                )
                with self.assertRaises(PlainEDAError) as caught:
                    read(replace(baseline, objects=objects))
                if relation == "missing":
                    self.assertEqual(caught.exception.diagnostic.code, "NATIVE_ATTRIBUTE_MISSING")
                    self.assertIn("'net'", caught.exception.diagnostic.message)
                else:
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE"
                    )
                    self.assertEqual(caught.exception.diagnostic.location, "candidate")
