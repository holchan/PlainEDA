"""Acquisition, refusal, and offset-drift regressions for embedded TOP REGULAR SHAPE masters."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import STANDARD_MASKS, NamedFigure, Pad
from plaineda.native.allegro.board import components, flash
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    NativeValue,
    Observation,
)
from tests.unit.test_board_flash_debug import (
    thermal_board,  # type: ignore[reportUnknownVariableType]
    thermal_sources,
)


def obj(
    key: str,
    kind: str,
    properties: tuple[tuple[str, NativeValue], ...] | None = None,
    **fields: NativeValue,
) -> NativeObject:
    entries = tuple(sorted({"objType": kind, **fields}.items()))
    return NativeObject(key, Fields(entries), properties)


def edited(value: Observation, key: str, **changes: NativeValue) -> Observation:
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


def shape_observation(
    *,
    include_void: bool = False,
    pad_layer: str = "ETCH/TOP",
    pad_category: str = "REGULAR",
    bound_to_shape: bool = True,
    shape_y_off: str = "28.500000 MILS",
    pad_y_offset: D = D("28.5"),
) -> Observation:
    zero = (D(0), D(0))
    references = {
        (pad_layer.removeprefix("ETCH/"), pad_category): Foreign("shape-pad"),
    }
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
    pts = [
        (D("-72.5"), D("-58.5")),
        (D("72.5"), D("-58.5")),
        (D("72.5"), D("58.5")),
        (D("-72.5"), D("58.5")),
    ]
    seg_ids = [Foreign(f"seg-{i}") for i in range(4)]
    segs = tuple(
        obj(
            f"seg-{i}",
            "line",
            layer="ETCH/TOP",
            parent=Foreign("shape-geom"),
            net=None,
            isEtch=None,
            width=D(0),
            startEnd=(pts[i], pts[(i + 1) % 4]),
        )
        for i in range(4)
    )
    shape_children = [
        obj(
            "shape-geom",
            "shape",
            layer="ETCH/TOP",
            parent=Foreign("shape-master"),
            net=None,
            fill=True,
            isRect=None,
            segments=tuple(seg_ids),
            nSegs=4,
            voids=(Foreign("shape-void"),) if include_void else None,
        ),
        *segs,
    ]
    if include_void:
        shape_children.extend(
            (
                obj(
                    "shape-void",
                    "polygon",
                    layer="ETCH/TOP",
                    parent=Foreign("shape-geom"),
                    net=None,
                    segments=(Foreign("void-arc"),),
                    nSegs=1,
                    isRect=None,
                ),
                obj(
                    "void-arc",
                    "arc",
                    layer="ETCH/TOP",
                    parent=Foreign("shape-void"),
                    net=None,
                    isEtch=None,
                    width=D(0),
                    isCircle=True,
                    xy=zero,
                    radius=D(10),
                    startEnd=((D(10), D(0)), (D(10), D(0))),
                    isClockwise=True,
                ),
            )
        )
    objects = (
        obj(
            "design",
            "design",
            symdefs=(Foreign("package"), Foreign("shape-master")),
            padstacks=(Foreign("recipe"),),
        ),
        obj(
            "package",
            "symdef",
            type="PACKAGE",
            name="PKG_SHAPE",
            parent=Foreign("design"),
            children=None,
            pins=(Foreign("pin"),),
        ),
        obj(
            "pin",
            "pin",
            name="PAD_SHAPE",
            number="1",
            parent=Foreign("package"),
            definition=Foreign("recipe"),
        ),
        obj(
            "shape-master",
            "symdef",
            properties=(
                ("SHAPE_X_OFF", "0.000000 MILS"),
                ("SHAPE_Y_OFF", shape_y_off),
            ),
            type="SHAPE",
            name="SHAPE_TOP_REG",
            parent=Foreign("design"),
            readOnly=True,
            bBox=((D("-72.5"), D("-58.5")), (D("72.5"), D("58.5"))),
            prop=Foreign("registration"),
            children=(Foreign("shape-geom"),),
            pins=None,
            instances=None,
        ),
        *shape_children,
        obj(
            "recipe",
            "padstack",
            name="PAD_SHAPE",
            parent=Foreign("design"),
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
            pads=(Foreign("shape-pad"),),
        ),
        obj(
            "shape-pad",
            "pad",
            parent=Foreign("recipe"),
            layer=pad_layer,
            type=pad_category,
            figureName="SHAPE" if bound_to_shape else "RECTANGLE",
            name="SHAPE_TOP_REG" if bound_to_shape else None,
            flash="",
            offset=(D(0), pad_y_offset),
            bBox=((D("-72.5"), D("-58.5")), (D("72.5"), D("58.5"))),
            figure=(
                (
                    (D("-72.5"), D("-58.5")),
                    (D("72.5"), D("-58.5")),
                    (D("72.5"), D("58.5")),
                    (D("-72.5"), D("58.5")),
                ),
            ),
            radius=D(0),
            corners=None,
            inside=D(0),
            sides=0,
        ),
    )
    pad_outline = (
        D(0),
        (
            ((D("-72.5"), D("-58.5") + pad_y_offset), None, None, D(0)),
            ((D("72.5"), D("-58.5") + pad_y_offset), None, None, D(0)),
            ((D("72.5"), D("58.5") + pad_y_offset), None, None, D(0)),
            ((D("-72.5"), D("58.5") + pad_y_offset), None, None, D(0)),
            ((D("-72.5"), D("-58.5") + pad_y_offset), None, None, D(0)),
        ),
    )
    return Observation(
        root="design",
        design_type=("LAYOUT", "BOARD"),
        objects=objects,
        parameters=(("paramDesign", Fields((("accuracy", 2), ("units", "mils")))),),
        selected=(),
        inventory=(
            ("layers", (("ETCH", ("TOP", "BOTTOM"), ()),)),
            ("user_masks", ()),
            (
                "property_definitions",
                (
                    (
                        "dataType",
                        "STRING",
                        "name",
                        "SHAPE_X_OFF",
                        "objType",
                        "PropDict",
                        "objects",
                        ("symdefs",),
                        "range",
                        None,
                        "readOnly",
                        True,
                        "units",
                        None,
                        "useCount",
                        1,
                        "write",
                        None,
                    ),
                    (
                        "dataType",
                        "STRING",
                        "name",
                        "SHAPE_Y_OFF",
                        "objType",
                        "PropDict",
                        "objects",
                        ("symdefs",),
                        "range",
                        None,
                        "readOnly",
                        True,
                        "units",
                        None,
                        "useCount",
                        1,
                        "write",
                        None,
                    ),
                ),
            ),
            ("property_visibility", ()),
            ("property_user", ()),
            ("pad_queries", ((Foreign("recipe"), queries),)),
            ("pad-outline:shape-pad", (pad_outline,)),
        ),
    )


class BoardShapeAcquisitionTests(unittest.TestCase):
    def test_reciprocal_regular_top_shape_acquires_master_and_offset(self):
        obs = shape_observation()
        masters, recipes = flash.resources(obs)
        self.assertEqual(len(masters.values), 1)
        self.assertEqual(masters.values[0].kind, "SHAPE")
        self.assertEqual(masters.values[0].name, "SHAPE_TOP_REG")
        self.assertEqual(
            masters.frames,
            ((EntityId("master:shape:shape_top_reg"), Point(D(0), D("28.5"))),),
        )
        self.assertEqual(recipes.padstacks[0].pads[0].offset, Point(D(0), D("28.5")))

    def test_shape_void_refuses_explicitly(self):
        obs = shape_observation(include_void=True)
        with self.assertRaises(PlainEDAError) as caught:
            flash.resources(obs)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_FLASH_UNCLASSIFIED")
        self.assertIn("void", caught.exception.diagnostic.message.lower())

    def test_unbound_or_orphan_or_wrong_parent_shape_refuses(self):
        unbound = shape_observation(bound_to_shape=False)
        wrong_parent = edited(shape_observation(), "shape-geom", parent=Foreign("package"))
        base = shape_observation()
        orphan = replace(
            base,
            objects=(
                *base.objects,
                obj(
                    "orphan-seg",
                    "line",
                    layer="ETCH/TOP",
                    parent=Foreign("shape-geom"),
                    net=None,
                    isEtch=None,
                    width=D(0),
                    startEnd=((D(0), D(0)), (D(1), D(0))),
                ),
            ),
        )
        unlisted_symdef = replace(
            base,
            objects=(
                *base.objects,
                obj(
                    "unlisted-shape",
                    "symdef",
                    type="SHAPE",
                    name="UNLISTED_SHAPE",
                    parent=Foreign("design"),
                    children=None,
                    pins=None,
                    instances=None,
                ),
            ),
        )
        for case in (unbound, wrong_parent, orphan, unlisted_symdef):
            with self.subTest(case=case), self.assertRaises(PlainEDAError) as caught:
                flash.resources(case)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_FLASH_UNCLASSIFIED")

    def test_unsupported_selector_or_category_refuses(self):
        wrong_layer = shape_observation(pad_layer="ETCH/BOTTOM")
        wrong_category = shape_observation(pad_category="THERMAL")
        for case in (wrong_layer, wrong_category):
            with self.subTest(case=case), self.assertRaises(PlainEDAError) as caught:
                flash.resources(case)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_FLASH_UNCLASSIFIED")

    def test_registration_and_recipe_offset_drift_refuse_before_publication(self):
        baseline = shape_observation()
        reg_drift = shape_observation(shape_y_off="29.000000 MILS")
        pad_drift = shape_observation(pad_y_offset=D("29.0"))
        for drifted in (reg_drift, pad_drift):
            with self.subTest(drifted=drifted), self.assertRaises(PlainEDAError) as caught:
                flash.compare(baseline, drifted)
            self.assertIn(
                caught.exception.diagnostic.code,
                {"BOARD_FLASH_UNCLASSIFIED", "NATIVE_PAD_OUTLINE_MISMATCH"},
            )

    def test_components_validate_still_isolates_flash_and_admits_regular_top_shape(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = thermal_sources()
            flash_board = thermal_board(root, sources)  # type: ignore[no-untyped-call]
            components.validate(flash_board)
            # Switching TOP/REGULAR pad to SHAPE without matching SHAPE master must refuse.
            bad_shape_pad = replace(
                sources,
                padstacks=(
                    replace(
                        sources.padstacks[0],
                        pads=tuple(
                            Pad(
                                "TOP",
                                "REGULAR",
                                "SHAPE",
                                D(0),
                                D(0),
                                Point(D(0), D(0)),
                                NamedFigure(sources.masters[0].name),
                            )
                            if (p.selector, p.category) == ("TOP", "REGULAR")
                            else p
                            for p in sources.padstacks[0].pads
                        ),
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                components.validate(thermal_board(root / "bad", bad_shape_pad))  # type: ignore[no-untyped-call]
            self.assertEqual(caught.exception.diagnostic.code, "PAD_MASTER_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
