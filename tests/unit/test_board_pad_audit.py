"""Native path addresses cannot conceal a missing or changed effective pad outline."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def observed(path_handle="path:a", pad_handle="pad:a", width=1):
    geometry = (
        D(0),
        tuple(
            ((D(x), D(y)), None, None, D(0))
            for x, y in ((0, 0), (width, 0), (width, 1), (0, 1), (0, 0))
        ),
    )
    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        (
            NativeObject("root", Fields((("objType", "design"),)), None),
            NativeObject(
                pad_handle, Fields((("objType", "pad"), ("figure", (Foreign(path_handle),)))), None
            ),
        ),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (("board-pad-geometry:" + pad_handle, ((Foreign(path_handle), geometry),)),),
    )


class BoardPadAuditTests(unittest.TestCase):
    def test_transient_geometry_addresses_change_without_changing_the_full_outline(self):
        self.assertEqual(differences(observed(), observed("path:b", "pad:b")), ())
        self.assertTrue(differences(observed(), observed("path:b", "pad:b", width=2)))

    def test_missing_duplicate_mismatched_and_incomplete_geometry_refuse(self):
        value = observed()
        name, rows = value.inventory[0]
        cases = (
            replace(value, inventory=()),
            replace(value, inventory=(*value.inventory, *value.inventory)),
            replace(value, inventory=((name, ((Foreign("unobserved-path"), rows[0][1]),)),)),
            replace(value, inventory=((name, ((Foreign("path:a"), (D(0), ())),)),)),
            replace(value, inventory=((name + "-unobserved-owner", rows),)),
        )
        for candidate in cases:
            with self.subTest(observation=candidate):
                changes = differences(value, candidate)
                self.assertTrue(changes)
                self.assertEqual(changes[0].category, "unclassified-native-state")
