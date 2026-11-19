"""Unit tests for canonical void-subtree normalization in Board copper observations."""

import unittest
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board.void_order import normalize
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def _obs(objects: tuple[NativeObject, ...]) -> Observation:
    return Observation(
        root="dbid:design",
        design_type=("BOARD", "BOARD"),
        objects=objects,
        parameters=(("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        selected=(),
    )


def _polygon(locator: str, parent: str, segs: tuple[str, ...]) -> NativeObject:
    return NativeObject(
        locator,
        Fields(
            (
                ("objType", "polygon"),
                ("parent", Foreign(parent)),
                ("segments", tuple(Foreign(s) for s in segs)),
            )
        ),
        (),
    )


def _line(locator: str, parent: str, start: tuple[D, D], end: tuple[D, D]) -> NativeObject:
    return NativeObject(
        locator,
        Fields(
            (
                ("objType", "line"),
                ("parent", Foreign(parent)),
                ("startEnd", (start, end)),
            )
        ),
        (),
    )


class BoardVoidOrderTests(unittest.TestCase):
    def test_orders_void_subtrees_deterministically_by_canonical_geometry(self):
        shape = NativeObject(
            "dbid:shape",
            Fields(
                (
                    ("objType", "shape"),
                    ("voids", (Foreign("dbid:void_b"), Foreign("dbid:void_a"))),
                )
            ),
            (),
        )
        void_b = _polygon("dbid:void_b", "dbid:shape", ("dbid:b1", "dbid:b2", "dbid:b3"))
        b1 = _line("dbid:b1", "dbid:void_b", (D("20"), D("20")), (D("22"), D("20")))
        b2 = _line("dbid:b2", "dbid:void_b", (D("22"), D("20")), (D("22"), D("22")))
        b3 = _line("dbid:b3", "dbid:void_b", (D("22"), D("22")), (D("20"), D("20")))

        void_a = _polygon("dbid:void_a", "dbid:shape", ("dbid:a1", "dbid:a2", "dbid:a3"))
        a1 = _line("dbid:a1", "dbid:void_a", (D("2"), D("2")), (D("4"), D("2")))
        a2 = _line("dbid:a2", "dbid:void_a", (D("4"), D("2")), (D("4"), D("4")))
        a3 = _line("dbid:a3", "dbid:void_a", (D("4"), D("4")), (D("2"), D("2")))

        normalized = normalize(_obs((shape, void_b, b1, b2, b3, void_a, a1, a2, a3)))
        reordered_shape = normalized.objects[0]
        self.assertEqual(
            reordered_shape.attributes.get("voids"),
            (Foreign("dbid:void_a"), Foreign("dbid:void_b")),
        )
        self.assertEqual(normalized.objects[1].locator, "dbid:void_a")
        self.assertEqual(normalized.objects[5].locator, "dbid:void_b")

    def test_refuses_duplicate_void_membership(self):
        shape = NativeObject(
            "dbid:shape",
            Fields(
                (
                    ("objType", "shape"),
                    ("voids", (Foreign("dbid:void_a"), Foreign("dbid:void_a"))),
                )
            ),
            (),
        )
        void_a = _polygon("dbid:void_a", "dbid:shape", ())
        with self.assertRaises(PlainEDAError) as ctx:
            normalize(_obs((shape, void_a)))
        self.assertEqual(ctx.exception.diagnostic.code, "BOARD_VOID_MEMBERSHIP_UNCLASSIFIED")

    def test_geometry_extra_fields_properties_parent_and_multiplicity_remain_exact(self):
        shape = NativeObject(
            "dbid:shape",
            Fields(
                (
                    ("objType", "shape"),
                    ("voids", (Foreign("dbid:void_b"), Foreign("dbid:void_a"))),
                )
            ),
            (),
        )
        void_b = NativeObject(
            "dbid:void_b",
            Fields(
                (
                    ("extra", "keep-me"),
                    ("objType", "polygon"),
                    ("parent", Foreign("dbid:shape")),
                    ("segments", (Foreign("dbid:b1"), Foreign("dbid:b2"), Foreign("dbid:b3"))),
                )
            ),
            (("PROP_B", "val_b"),),
        )
        b1 = _line("dbid:b1", "dbid:void_b", (D("20"), D("20")), (D("22"), D("20")))
        b2 = _line("dbid:b2", "dbid:void_b", (D("22"), D("20")), (D("22"), D("22")))
        b3 = _line("dbid:b3", "dbid:void_b", (D("22"), D("22")), (D("20"), D("20")))

        void_a = _polygon("dbid:void_a", "dbid:shape", ("dbid:a1", "dbid:a2", "dbid:a3"))
        a1 = _line("dbid:a1", "dbid:void_a", (D("2"), D("2")), (D("4"), D("2")))
        a2 = _line("dbid:a2", "dbid:void_a", (D("4"), D("2")), (D("4"), D("4")))
        a3 = _line("dbid:a3", "dbid:void_a", (D("4"), D("4")), (D("2"), D("2")))

        normalized = normalize(_obs((shape, void_b, b1, b2, b3, void_a, a1, a2, a3)))
        self.assertEqual(len(normalized.objects), 9)
        preserved_b = normalized.object("dbid:void_b")
        self.assertEqual(preserved_b.attributes.get("extra"), "keep-me")
        self.assertEqual(preserved_b.attributes.get("parent"), Foreign("dbid:shape"))
        self.assertEqual(preserved_b.properties, (("PROP_B", "val_b"),))

        wrong_parent = NativeObject(
            "dbid:void_bad",
            Fields((("objType", "polygon"), ("parent", Foreign("dbid:other")))),
            (),
        )
        bad_shape = NativeObject(
            "dbid:shape_bad",
            Fields((("objType", "shape"), ("voids", (Foreign("dbid:void_bad"),)))),
            (),
        )
        with self.assertRaises(PlainEDAError) as ctx:
            normalize(_obs((bad_shape, wrong_parent)))
        self.assertEqual(ctx.exception.diagnostic.code, "BOARD_VOID_MEMBERSHIP_UNCLASSIFIED")
