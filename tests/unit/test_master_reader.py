"""Unit tests for native SHAPE/FLASH master registration and field validation."""

import unittest
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.native.allegro.master_reader import read, registration
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


class MasterReaderTests(unittest.TestCase):
    def test_parses_master_registration_and_refuses_malformed_properties(self):
        units = Units("mm", 4)
        item = NativeObject(
            "dbid:m1",
            Fields(()),
            (("SHAPE_X_OFF", "1.5 MILLIMETERS"), ("SHAPE_Y_OFF", "-2.0 MILLIMETERS")),
        )
        self.assertEqual(registration(item, units), Point(D("1.5"), D("-2.0")))

        missing = NativeObject("dbid:m2", Fields(()), None)
        with self.assertRaises(PlainEDAError) as ctx:
            registration(missing, units)
        self.assertEqual(ctx.exception.diagnostic.code, "NATIVE_MASTER_REGISTRATION_MISSING")

        bad_unit = NativeObject(
            "dbid:m3",
            Fields(()),
            (("SHAPE_X_OFF", "1.0 FURLONGS"), ("SHAPE_Y_OFF", "0 MILLIMETERS")),
        )
        with self.assertRaises(PlainEDAError) as ctx2:
            registration(bad_unit, units)
        self.assertEqual(ctx2.exception.diagnostic.code, "NATIVE_MASTER_REGISTRATION_INVALID")

    def test_read_empty_symdefs_and_refuses_unclassified_master_fields(self):
        units = Units("mm", 4)
        obs = Observation(
            root="dbid:design",
            design_type=("PACKAGE", "SYMBOL"),
            objects=(
                NativeObject(
                    "dbid:design",
                    Fields((("objType", "design"), ("symdefs", None))),
                    (),
                ),
            ),
            parameters=(("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
            selected=(),
        )
        result = read(obs, units, EntityId("fp:empty"))
        self.assertEqual(result.values, ())

        bad_master = NativeObject("dbid:m1", Fields((("objType", "symdef"),)), ())
        obs_bad = Observation(
            root="dbid:design",
            design_type=("PACKAGE", "SYMBOL"),
            objects=(
                NativeObject(
                    "dbid:design",
                    Fields((("objType", "design"), ("symdefs", (Foreign("dbid:m1"),)))),
                    (),
                ),
                bad_master,
            ),
            parameters=(("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
            selected=(),
        )
        with self.assertRaises(PlainEDAError) as ctx:
            read(obs_bad, units, EntityId("fp:bad"))
        self.assertEqual(ctx.exception.diagnostic.code, "NATIVE_MASTER_FIELD_UNCLASSIFIED")
