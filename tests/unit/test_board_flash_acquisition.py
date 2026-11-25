"""Referenced thermal artwork needs a complete reciprocal native acquisition."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Point
from plaineda.footprint.contacts import STANDARD_MASKS
from plaineda.native.allegro.board import flash, routing, stackups
from plaineda.native.allegro.contacts import decode_pad
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def obj(key, kind, properties=None, **fields):
    return NativeObject(key, Fields(tuple(sorted({"objType": kind, **fields}.items()))), properties)


def edited(value, key, **changes):
    return replace(
        value,
        objects=tuple(
            replace(
                item,
                attributes=Fields(
                    tuple(sorted({**dict(item.attributes.entries), **changes}.items()))
                ),
            )
            if item.locator == key
            else item
            for item in value.objects
        ),
    )


OUTLINE_CENTER = Point(D(".25"), D("-.5"))


def circle_path(radius, center=OUTLINE_CENTER):
    endpoint = (center.x + D(radius), center.y)
    return (
        D(0),
        ((endpoint, None, None, D(0)), (endpoint, (center.x, center.y), True, D(0))),
    )


def observation():
    zero = (D(0), D(0))
    references = {("TOP", "REGULAR"): Foreign("regular"), ("TOP", "THERMAL"): Foreign("thermal")}
    selectors = (
        "TOP",
        "BOTTOM",
        *STANDARD_MASKS,
        "internal",
        "adjacent",
        "backdrillStart",
        "backdrillClearance",
        "backdrillSoldermask",
    )
    queries = tuple(
        (selector, category, references.get((selector, category)))
        for selector in selectors
        for category in ("REGULAR", "ANTI", "THERMAL", "KEEPOUT")
    )
    objects = (
        obj(
            "design",
            "design",
            symdefs=(Foreign("package"), Foreign("flash")),
            padstacks=(Foreign("recipe"),),
            nets=(Foreign("net-a"), Foreign("net-b")),
        ),
        obj("net-a", "net", name="NET_A"),
        obj("net-b", "net", name="NET_B"),
        obj(
            "package",
            "symdef",
            type="PACKAGE",
            name="R0402",
            parent=Foreign("design"),
            children=None,
            pins=(Foreign("pin"),),
        ),
        obj(
            "pin",
            "pin",
            name="R0402_PAD",
            number="1",
            parent=Foreign("package"),
            definition=Foreign("recipe"),
        ),
        obj(
            "flash",
            "symdef",
            properties=(
                ("SHAPE_X_OFF", "1.250000 MILLIMETERS"),
                ("SHAPE_Y_OFF", "-0.750000 MILLIMETERS"),
            ),
            type="FLASH",
            name="PDM_FLASH",
            parent=Foreign("design"),
            readOnly=True,
            bBox=((-3, -3), (3, 3)),
            prop=Foreign("registration"),
            children=(Foreign("outer"),),
            pins=None,
            instances=None,
        ),
        obj(
            "outer",
            "shape",
            layer="ETCH/TOP",
            parent=Foreign("flash"),
            net=None,
            fill=True,
            isRect=None,
            segments=(Foreign("outer-arc"),),
            nSegs=1,
            voids=(Foreign("void"),),
        ),
        obj(
            "outer-arc",
            "arc",
            layer="ETCH/TOP",
            parent=Foreign("outer"),
            net=None,
            isEtch=None,
            width=D(0),
            isCircle=True,
            xy=zero,
            radius=D(3),
            startEnd=((D(3), D(0)), (D(3), D(0))),
            isClockwise=True,
        ),
        obj(
            "void",
            "polygon",
            layer="ETCH/TOP",
            parent=Foreign("outer"),
            net=None,
            segments=(Foreign("void-arc"),),
            nSegs=1,
            isRect=None,
        ),
        obj(
            "void-arc",
            "arc",
            layer="ETCH/TOP",
            parent=Foreign("void"),
            net=None,
            isEtch=None,
            width=D(0),
            isCircle=True,
            xy=zero,
            radius=D(1),
            startEnd=((D(1), D(0)), (D(1), D(0))),
            isClockwise=True,
        ),
        obj(
            "recipe",
            "padstack",
            parent=Foreign("design"),
            name="R0402_PAD",
            pads=(Foreign("regular"), Foreign("thermal")),
            usage="Smd",
            type="smd",
            startEnd=("ETCH/TOP", "ETCH/TOP"),
            isPadRef=None,
            definition=None,
            derived=None,
            keepout=None,
            isThrough=None,
            padSuppresion=True,
            spanLockCount=0,
            pluralVia=None,
            uvia=None,
            prop=None,
            holeType="none",
            drillDiameter=D(0),
            drillFigureName="NULL",
            drillFigureWidth=D(0),
            drillFigureHeight=D(0),
            drillChar="",
            drillOffset=zero,
            drillToolSize="",
            holeTolerance=zero,
            holeToleranceY=zero,
            drillNonStandard=None,
            actualHoleDiameter=None,
            actualHoleTolerance=None,
            actualSlotWidth=None,
            actualSlotHeight=None,
            actualSlotHeightTolerance=None,
            holeCounterType=None,
            holeCounterDiameter=D(0),
            holeCounterDepth=D(0),
            holeCounterAngle=0,
            holeCounterTolerance=zero,
            holeCounterFromBottom=None,
            backdrillDiameter=None,
            backdrillFigureName=None,
            backdrillFigureChar=None,
            backdrillFigureWidth=None,
            backdrillFigureHeight=None,
            multiDrillData=None,
        ),
        obj(
            "regular",
            "pad",
            layer="ETCH/TOP",
            parent=Foreign("recipe"),
            type="REGULAR",
            figureName="RECTANGLE",
            name=None,
            flash="",
            offset=zero,
            bBox=((D("-.25"), D("-.3")), (D(".25"), D(".3"))),
            radius=D(0),
            corners=None,
            sides=0,
            inside=D(0),
        ),
        obj(
            "thermal",
            "pad",
            layer="ETCH/TOP",
            parent=Foreign("recipe"),
            type="THERMAL",
            figureName="FLASH",
            name="PDM_FLASH",
            flash="PDM_FLASH",
            offset=(D(".25"), D("-.5")),
            bBox=((-3, -3), (3, 3)),
            radius=D(0),
            corners=None,
            sides=0,
            inside=D(0),
        ),
    )
    return Observation(
        "design",
        ("LAYOUT", "BOARD"),
        objects,
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (
            ("layers", (("ETCH", ("TOP", "BOTTOM"), None),)),
            ("user_masks", ()),
            ("pad_queries", ((Foreign("recipe"), queries),)),
            ("pad-outline:thermal", (circle_path(3), circle_path(1))),
            ("drawing_paths", ()),
        ),
    )


class BoardFlashAcquisitionTests(unittest.TestCase):
    def test_acquires_geometry_registration_void_ownership_and_independent_pad_offset(self):
        value = observation()
        acquired = flash.read(value)
        self.assertEqual(
            acquired.members, frozenset({"flash", "outer", "outer-arc", "void", "void-arc"})
        )
        (master,) = acquired.values
        outer, hole = master.artwork.entities
        self.assertEqual(outer.geometry, Circle(Point(D("1.25"), D("-.75")), D(3)))
        self.assertIs(hole.owner, outer)
        self.assertEqual(hole.geometry, Circle(Point(D("1.25"), D("-.75")), D(1)))
        pad = decode_pad(
            value.object("thermal"), master.artwork.units, acquired.values, observed=value
        )
        self.assertEqual(pad.offset, Point(D(".25"), D("-.5")))
        self.assertNotEqual(pad.offset, acquired.frames[0][1])

    def test_routing_excludes_only_the_acquired_master_and_retains_named_nets(self):
        with patch.object(stackups, "read", return_value=m.BoardTechnology()):
            board = routing.read(observation())
        self.assertEqual(board.copper.shapes, ())
        self.assertEqual(board.routing.routes, ())
        self.assertEqual({net.name for net in board.logical.nets}, {"NET_A", "NET_B"})

    def test_missing_duplicate_or_nonreciprocal_geometry_never_reaches_exclusion(self):
        base = observation()
        orphan = replace(base.object("outer-arc"), locator="orphan")
        repeated_owner = replace(base.object("flash"), locator="second-flash")
        cases = (
            edited(
                base, "design", symdefs=(Foreign("package"), Foreign("flash"), Foreign("flash"))
            ),
            edited(base, "flash", children=None),
            edited(base, "flash", parent=Foreign("package")),
            edited(base, "flash", children=(Foreign("outer"), Foreign("outer"))),
            edited(base, "outer", parent=Foreign("package")),
            edited(base, "outer", segments=(Foreign("outer-arc"), Foreign("outer-arc")), nSegs=2),
            edited(base, "outer", nSegs=2),
            edited(base, "outer", voids=(Foreign("void"), Foreign("void"))),
            edited(base, "void", parent=Foreign("flash")),
            edited(base, "void-arc", parent=Foreign("outer")),
            edited(base, "outer", fill=False),
            edited(base, "outer-arc", width=D(".1")),
            edited(base, "package", children=(Foreign("outer"),)),
            replace(
                base, objects=tuple(item for item in base.objects if item.locator != "void-arc")
            ),
            replace(base, objects=(*base.objects, orphan)),
            edited(
                replace(base, objects=(*base.objects, repeated_owner)),
                "design",
                symdefs=(Foreign("package"), Foreign("flash"), Foreign("second-flash")),
            ),
        )
        for value in cases:
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                flash.read(value)

    def test_missing_unused_wrong_kind_or_mismatched_top_thermal_reference_refuses(self):
        base = observation()
        cases = (
            edited(base, "thermal", name="ABSENT", flash="ABSENT"),
            edited(base, "thermal", flash="OTHER"),
            edited(base, "thermal", figureName="SHAPE"),
            edited(base, "thermal", figureName="CIRCLE"),
            edited(base, "thermal", layer="ETCH/BOTTOM"),
            edited(base, "thermal", type="REGULAR"),
            edited(base, "thermal", parent=Foreign("package")),
            edited(base, "pin", definition=Foreign("flash")),
            edited(base, "package", pins=None),
        )
        for value in cases:
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                flash.read(value)
        wrong_kind = edited(base, "flash", type="SHAPE")
        with (
            patch.object(stackups, "read", return_value=m.BoardTechnology()),
            self.assertRaises(PlainEDAError),
        ):
            routing.read(wrong_kind)

    def test_incomplete_outlines_and_independent_offset_drift_refuse(self):
        base = observation()
        missing = replace(
            base,
            inventory=tuple(
                (key, rows) for key, rows in base.inventory if key != "pad-outline:thermal"
            ),
        )
        fewer = replace(
            base,
            inventory=tuple(
                (key, (circle_path(3),) if key == "pad-outline:thermal" else rows)
                for key, rows in base.inventory
            ),
        )
        for value in (missing, fewer, edited(base, "thermal", offset=(D(0), D(0)))):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                flash.read(value)

    def test_unregistered_or_unreferenced_flash_and_unrelated_netless_etch_still_refuse(self):
        base = observation()
        malformed = obj("unregistered-flash", "symdef", type="FLASH")
        unregistered = edited(base, "design", symdefs=(Foreign("package"),))
        unregistered = replace(
            unregistered,
            objects=tuple(item for item in unregistered.objects if item.locator != "flash")
            + (malformed,),
        )
        unrelated = replace(
            base.object("outer"),
            locator="unrelated",
            attributes=Fields(
                tuple(
                    sorted(
                        {
                            **dict(base.object("outer").attributes.entries),
                            "parent": None,
                            "segments": (Foreign("unrelated-arc"),),
                            "voids": None,
                        }.items()
                    )
                )
            ),
        )
        unrelated_arc = replace(
            base.object("outer-arc"),
            locator="unrelated-arc",
            attributes=Fields(
                tuple(
                    sorted(
                        {
                            **dict(base.object("outer-arc").attributes.entries),
                            "parent": Foreign("unrelated"),
                        }.items()
                    )
                )
            ),
        )
        for value in (
            unregistered,
            replace(base, objects=(*base.objects, unrelated, unrelated_arc)),
        ):
            with (
                patch.object(stackups, "read", return_value=m.BoardTechnology()),
                self.assertRaises(PlainEDAError) as caught,
            ):
                routing.read(value)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE")
            self.assertIn(
                "no explicit native named-net membership", caught.exception.diagnostic.message
            )
