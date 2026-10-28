"""A legacy name is canonicalized only with an exact complete-boundary witness."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Point
from plaineda.native.allegro.contacts import decode_pad
from plaineda.native.allegro.observation import Fields, NativeObject, Observation


def fixture():
    pad = NativeObject(
        "pad",
        Fields(
            (
                ("layer", "ETCH/TOP"),
                ("type", "REGULAR"),
                ("figureName", "OBLONG_X"),
                ("bBox", ((D(0), D(0)), (D(2), D(4)))),
                ("offset", (D(1), D(2))),
                ("radius", D(0)),
                ("corners", None),
                ("inside", D(0)),
                ("sides", 0),
            )
        ),
        None,
    )
    path = (
        D(0),
        (
            ((D(2), D(3)), None, None, D(0)),
            ((D(0), D(3)), (D(1), D(3)), None, D(0)),
            ((D(0), D(1)), None, None, D(0)),
            ((D(2), D(1)), (D(1), D(1)), None, D(0)),
            ((D(2), D(3)), None, None, D(0)),
        ),
    )
    observed = Observation(
        "root", ("SYMBOL", "PACKAGE"), (pad,), (), (), (("pad-outline:pad", (path,)),)
    )
    return pad, observed, path


class PrimitiveAliasTests(unittest.TestCase):
    def test_verified_vertical_boundary_selects_the_canonical_vertical_figure(self):
        pad, observed, _path = fixture()
        value = decode_pad(pad, Units("mm", 4), observed=observed)
        self.assertEqual((value.shape, value.width, value.height), ("OBLONG_Y", D(2), D(4)))
        self.assertEqual(value.offset, Point(D(1), D(2)))

    def test_missing_or_changed_boundaries_cannot_be_inferred_from_the_box(self):
        pad, observed, path = fixture()
        with self.assertRaises(PlainEDAError):
            decode_pad(pad, Units("mm", 4))
        for changed in (
            (),
            (path, path),
            ((D(0), (path[1][0], ((D(0), D(3)), (D("1.0001"), D(3)), None, D(0)), *path[1][2:])),),
        ):
            bad = Observation(
                "root",
                observed.design_type,
                observed.objects,
                (),
                (),
                (("pad-outline:pad", changed),),
            )
            with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                decode_pad(pad, Units("mm", 4), observed=bad)
