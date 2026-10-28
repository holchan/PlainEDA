"""Unnamed native connectivity cannot conceal named intent or inconsistent ownership."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.unassigned_connections import verify_pin


def fixture():
    pin = NativeObject(
        "pin",
        Fields(
            (
                ("branch", Foreign("branch")),
                ("net", Foreign("net")),
                ("objType", "pin"),
            )
        ),
        None,
    )
    path = NativeObject(
        "path",
        Fields(
            (
                ("branch", Foreign("branch")),
                ("isEtch", True),
                ("net", Foreign("net")),
                ("objType", "path"),
            )
        ),
        None,
    )
    branch = NativeObject(
        "branch",
        Fields(
            (
                ("children", (Foreign("pin"), Foreign("path"))),
                ("net", Foreign("net")),
                ("objType", "branch"),
                ("parent", None),
                ("prop", None),
            )
        ),
        None,
    )
    fields = dict.fromkeys(
        (
            "branches",
            "isBundled",
            "nBranches",
            "name",
            "objType",
            "parentGroups",
            "pinpair",
            "prop",
            "ratT",
            "ratsnest",
            "ratsnestOn",
            "readOnly",
            "rpd",
            "scheduleLocked",
            "unconnected",
            "unplaced",
            "xnet",
        )
    )
    fields.update(
        branches=(Foreign("branch"),),
        nBranches=1,
        name="",
        objType="net",
        ratsnestOn=True,
        readOnly=True,
        unconnected=0,
        unplaced=0,
        xnet=Foreign("net"),
    )
    net = NativeObject("net", Fields(tuple(fields.items())), None)
    return Observation("root", ("SYMBOL", "PACKAGE"), (pin, path, branch, net), (), ())


class UnassignedConnectionTests(unittest.TestCase):
    def test_isolated_pin_branch_is_an_unassigned_singleton(self):
        pin = NativeObject(
            "pin",
            Fields(
                (
                    ("branch", Foreign("branch")),
                    ("net", None),
                    ("objType", "pin"),
                )
            ),
            None,
        )
        branch = NativeObject(
            "branch",
            Fields(
                (
                    ("children", (Foreign("pin"),)),
                    ("net", None),
                    ("objType", "branch"),
                    ("parent", None),
                    ("prop", None),
                )
            ),
            None,
        )
        observed = Observation("root", ("SYMBOL", "PACKAGE"), (pin, branch), (), ())
        verify_pin(pin, observed)
        bad = replace(
            branch,
            attributes=Fields(
                (
                    ("children", (Foreign("pin"), Foreign("pin"))),
                    ("net", None),
                    ("objType", "branch"),
                    ("parent", None),
                    ("prop", None),
                )
            ),
        )
        with self.assertRaises(PlainEDAError):
            verify_pin(pin, replace(observed, objects=(pin, bad)))

    def test_complete_unnamed_membership_is_accepted(self):
        observed = fixture()
        verify_pin(observed.object("pin"), observed)

    def test_named_net_changed_members_and_additional_state_are_refused(self):
        baseline = fixture()
        for locator, changed in (
            ("net", {"name": "VCC"}),
            ("net", {"futureState": True}),
            ("net", {"nBranches": 2}),
            ("net", {"xnet": Foreign("path")}),
            ("branch", {"children": (Foreign("path"),)}),
            ("branch", {"children": (Foreign("pin"), Foreign("pin"))}),
            ("path", {"isEtch": None}),
            ("path", {"net": None}),
        ):
            item = baseline.object(locator)
            fields = dict(item.attributes.entries)
            fields.update(changed)
            updated = replace(item, attributes=Fields(tuple(fields.items())))
            observed = replace(
                baseline, objects=tuple(updated if old == item else old for old in baseline.objects)
            )
            with self.subTest(locator=locator, changed=changed), self.assertRaises(PlainEDAError):
                verify_pin(observed.object("pin"), observed)
