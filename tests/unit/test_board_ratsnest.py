"""Acquired ratsnest nodes retain every field, property and endpoint obligation."""

import unittest
from dataclasses import replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board.audit import differences, records
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject
from tests.unit.test_board_connections import edited, graph


def ratsnest_graph():
    value = edited(graph(), "a", ratsnest=(Foreign("rat"),))
    node = NativeObject(
        "rat",
        Fields(
            tuple(
                sorted(
                    {
                        "objType": "ratsnest",
                        "net": Foreign("a"),
                        "pins": (Foreign("p"), Foreign("q")),
                        "pinsConnected": True,
                        "ratsPlaced": True,
                        "userDefined": None,
                        "pinpair": None,
                        "bus": None,
                        "pwrAndGnd": None,
                        "ratsnest": (None, None),
                    }.items()
                )
            )
        ),
        None,
    )
    return replace(value, objects=(*value.objects, node))


class BoardRatsnestTests(unittest.TestCase):
    def test_endpoint_enumeration_is_undirected_without_erasing_multiplicity(self):
        value = ratsnest_graph()
        self.assertEqual(
            differences(value, edited(value, "rat", pins=(Foreign("q"), Foreign("p")))), ()
        )
        for pins in ((Foreign("p"),), (Foreign("p"), Foreign("p")), ()):
            with self.subTest(pins=pins):
                self.assertTrue(differences(value, edited(value, "rat", pins=pins)))

    def test_flags_membership_relations_and_properties_remain_audited(self):
        value = ratsnest_graph()
        self.assertEqual(differences(value, value), ())
        for fields in (
            {"pinsConnected": None},
            {"ratsPlaced": None},
            {"userDefined": True},
            {"pinpair": Foreign("p")},
            {"net": Foreign("b")},
            {"pins": (Foreign("p"), Foreign("p"))},
            {"ratsnest": (True, None)},
        ):
            with self.subTest(fields=fields):
                self.assertTrue(differences(value, edited(value, "rat", **fields)))
        assigned = replace(
            value,
            objects=tuple(
                replace(item, properties=(("AUTHOR", "keep"),)) if item.locator == "rat" else item
                for item in value.objects
            ),
        )
        self.assertTrue(differences(value, assigned))

    def test_missing_ratsnest_object_is_not_silently_treated_as_empty(self):
        value = ratsnest_graph()
        with self.assertRaises(PlainEDAError) as caught:
            records(replace(value, objects=value.objects[:-1]))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_REFERENCE_UNCLASSIFIED")
        extra = replace(
            value, objects=(*value.objects, replace(value.objects[-1], locator="extra"))
        )
        extra = edited(extra, "a", ratsnest=(Foreign("rat"), Foreign("extra")))
        self.assertTrue(differences(value, extra))
        self.assertTrue(differences(value, edited(value, "a", ratsnest=None)))
