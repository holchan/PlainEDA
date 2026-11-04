"""Effective pad geometry cannot hide behind an unchanged master or identity."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.pad_outline import verify
from tests.fixtures.pad_masters import sources


class EffectivePadOutlineTests(unittest.TestCase):
    def test_live_boundary_changes_and_missing_paths_refuse_unchanged_master_identity(self):
        # Authored native characterization: a circular path contains an initial
        # endpoint, followed by one full-circle arc with the same endpoint.
        path = (
            D(0),
            (
                ((D("2.25"), D("-0.5")), None, None, D(0)),
                ((D("2.25"), D("-0.5")), (D("0.25"), D("-0.5")), True, D(0)),
            ),
        )
        root = NativeObject(
            "root",
            Fields((("symdefs", (Foreign("master"),)), ("padstacks", (Foreign("stack"),)))),
            None,
        )
        stack = NativeObject("stack", Fields((("pads", (Foreign("pad"),)),)), None)
        owner = NativeObject(
            "master",
            Fields((("name", "PDM_SHAPE"), ("type", "SHAPE"))),
            (("SHAPE_X_OFF", "1.25 MILLIMETERS"), ("SHAPE_Y_OFF", "-0.75 MILLIMETERS")),
        )
        pad = NativeObject(
            "pad",
            Fields(
                (("figureName", "SHAPE"), ("name", "PDM_SHAPE"), ("offset", (D("0.25"), D("-0.5"))))
            ),
            None,
        )
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, owner, pad, stack),
            (),
            (),
            (("pad-outline:pad", (path,)),),
        )
        masters = sources().masters[:1]
        verify(observed, Units("mm", 4), masters)
        changed = (D(0), (path[1][0], (path[1][1][0], (D("0.5"), D("-0.5")), True, D(0))))
        for inventory in (
            (),
            (("pad-outline:pad", None),),
            (("pad-outline:pad", (path, path)),),
            (("pad-outline:pad", (changed,)),),
        ):
            with self.subTest(inventory=inventory), self.assertRaises(PlainEDAError):
                verify(replace(observed, inventory=inventory), Units("mm", 4), masters)


if __name__ == "__main__":
    unittest.main()
