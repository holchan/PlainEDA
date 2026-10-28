"""Generated geometry is excluded only after ownership and full-boundary verification."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.automatic_keepouts import verify
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def fixture():
    def obj(locator, **fields):
        return NativeObject(locator, Fields(tuple(fields.items())), None)

    root = obj("root", objType="design", pins=(Foreign("pin"),))
    pin = obj("pin", objType="pin", definition=Foreign("stack"))
    pad = obj("pad", objType="pad", type="KEEPOUT", figureName="CIRCLE")
    arc = obj(
        "arc",
        objType="arc",
        layer="ROUTE KEEPOUT/TOP",
        parent=Foreign("shape"),
        width=D(0),
        isCircle=True,
        xy=(D(3), D(4)),
        radius=D(2),
    )
    group = obj(
        "group",
        objType="group",
        type="ADJACENT_RKO",
        readOnly=True,
        name="UNNAMED",
        prop=None,
        parentGroups=None,
        groupMembers=(Foreign("shape"),),
    )
    fields = dict.fromkeys(
        (
            "autoKeepoutType",
            "autoObject",
            "bBox",
            "branch",
            "cavity",
            "connect",
            "dynamicGroup",
            "fill",
            "fillOOD",
            "fillPatterns",
            "fillet",
            "isHole",
            "isRect",
            "layer",
            "nSegs",
            "net",
            "objType",
            "parent",
            "parentGroups",
            "priority",
            "prop",
            "readOnly",
            "region",
            "segments",
            "shapeAuto",
            "symbolEtch",
            "taper",
            "voids",
        )
    )
    fields.update(
        autoKeepoutType="same_layer_rko",
        autoObject=Foreign("pin"),
        objType="shape",
        readOnly=True,
        fill=True,
        layer="ROUTE KEEPOUT/TOP",
        parentGroups=(Foreign("group"),),
        nSegs=1,
        segments=(Foreign("arc"),),
    )
    shape = NativeObject("shape", Fields(tuple(fields.items())), (("FIXED_PRIVATE", True),))
    path = (D(0), (((D(5), D(4)), None, None, D(0)), ((D(5), D(4)), (D(3), D(4)), None, D(0))))
    return Observation(
        "root",
        ("SYMBOL", "PACKAGE"),
        (root, pin, pad, arc, group, shape),
        (),
        (),
        (
            ("pin_keepouts", ((Foreign("pin"), "TOP", Foreign("pad")),)),
            ("pad-outline:pad", (path,)),
            ("pad_queries", ((Foreign("stack"), (("ETCH/TOP", "KEEPOUT", Foreign("pad")),)),)),
        ),
    )


def changed(observed, locator, **fields):
    item = observed.object(locator)
    values = dict(item.attributes.entries)
    values.update(fields)
    updated = replace(item, attributes=Fields(tuple(values.items())))
    return replace(
        observed, objects=tuple(updated if row == item else row for row in observed.objects)
    )


class AutomaticKeepoutTests(unittest.TestCase):
    def test_complete_boundary_and_owner_are_required_before_classification(self):
        result = verify(fixture(), Units("mm", 4))
        self.assertEqual(result.members, {"shape", "arc", "group"})
        self.assertEqual(result.property_owners, {"shape"})
        self.assertEqual(result.normalizations, ())

    def test_changed_geometry_owner_layer_and_added_state_are_refused(self):
        baseline = fixture()
        for location, fields in (
            ("arc", {"radius": D("2.0001")}),
            ("shape", {"autoObject": Foreign("root")}),
            ("shape", {"layer": "ROUTE KEEPOUT/BOTTOM"}),
            ("shape", {"autoKeepoutType": "backdrill_rko"}),
            ("shape", {"futureState": True}),
            ("arc", {"parent": Foreign("pin")}),
            ("arc", {"width": D("0.1")}),
        ):
            with self.subTest(location=location, fields=fields), self.assertRaises(PlainEDAError):
                verify(changed(baseline, location, **fields), Units("mm", 4))

    def test_group_membership_and_unexpected_properties_are_refused(self):
        baseline = fixture()
        for members in ((), (Foreign("shape"), Foreign("shape")), (Foreign("pin"),)):
            with self.subTest(members=members), self.assertRaises(PlainEDAError):
                verify(changed(baseline, "group", groupMembers=members), Units("mm", 4))
        item = baseline.object("shape")
        altered = replace(item, properties=((*item.properties, ("AUTHORED", "keep this"))))
        with self.assertRaises(PlainEDAError):
            verify(
                replace(
                    baseline,
                    objects=tuple(altered if row == item else row for row in baseline.objects),
                ),
                Units("mm", 4),
            )

    def test_missing_boundary_and_missing_shape_cannot_be_classified(self):
        baseline = fixture()
        with self.assertRaises(PlainEDAError):
            verify(replace(baseline, inventory=baseline.inventory[:1]), Units("mm", 4))
        with self.assertRaises(PlainEDAError):
            verify(
                replace(
                    baseline,
                    objects=tuple(item for item in baseline.objects if item.locator != "shape"),
                ),
                Units("mm", 4),
            )

    def test_omitting_both_pin_query_and_shape_cannot_hide_a_declared_keepout(self):
        baseline = fixture()
        inventory = tuple(
            (name, () if name == "pin_keepouts" else value) for name, value in baseline.inventory
        )
        with self.assertRaises(PlainEDAError):
            verify(
                replace(
                    baseline,
                    inventory=inventory,
                    objects=tuple(item for item in baseline.objects if item.locator != "shape"),
                ),
                Units("mm", 4),
            )
