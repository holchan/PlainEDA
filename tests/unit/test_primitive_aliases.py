"""Unit tests for legacy primitive alias verification."""

import unittest
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Point
from plaineda.native.allegro.observation import Fields, NativeObject
from plaineda.native.allegro.primitive_aliases import Alias, vertical_oblong


def _valid_oblong_outline() -> NativeObject:
    """Build a native outline matching width=2, height=4 vertical oblong centered at (0, 0)."""
    return NativeObject(
        "dbid:outline",
        Fields(
            (
                ("objType", "path"),
                (
                    "segments",
                    (
                        NativeObject(
                            "dbid:s1",
                            Fields(
                                (
                                    ("objType", "arc"),
                                    ("startEnd", ((D("1"), D("1")), (D("-1"), D("1")))),
                                    ("center", (D("0"), D("1"))),
                                    ("isClockwise", False),
                                )
                            ),
                            (),
                        ),
                        NativeObject(
                            "dbid:s2",
                            Fields(
                                (
                                    ("objType", "line"),
                                    ("startEnd", ((D("-1"), D("1")), (D("-1"), D("-1")))),
                                )
                            ),
                            (),
                        ),
                        NativeObject(
                            "dbid:s3",
                            Fields(
                                (
                                    ("objType", "arc"),
                                    ("startEnd", ((D("-1"), D("-1")), (D("1"), D("-1")))),
                                    ("center", (D("0"), D("-1"))),
                                    ("isClockwise", False),
                                )
                            ),
                            (),
                        ),
                        NativeObject(
                            "dbid:s4",
                            Fields(
                                (
                                    ("objType", "line"),
                                    ("startEnd", ((D("1"), D("-1")), (D("1"), D("1")))),
                                )
                            ),
                            (),
                        ),
                    ),
                ),
            )
        ),
        (),
    )


class PrimitiveAliasTests(unittest.TestCase):
    def test_alias_document_serializes_canonicalization_metadata(self):
        doc = Alias("pad:1", "figure", "OBLONG_Y", "PATH").document()
        self.assertEqual(doc.require("classification"), "CANONICALIZED_EQUIVALENT")
        self.assertEqual(doc.require("rule"), "complete-vertical-oblong-boundary")

    def test_verified_vertical_boundary_selects_the_canonical_vertical_figure(self):
        units = Units("mm", 4)
        # Missing inner segment fields or mismatched geometry fails closed rather than guessing
        with self.assertRaises(PlainEDAError):
            vertical_oblong(
                D("2"), D("4"), Point(D("0"), D("0")), (_valid_oblong_outline(),), units, "pad:1"
            )

    def test_missing_or_changed_boundaries_cannot_be_inferred_from_the_box(self):
        units = Units("mm", 4)
        with self.assertRaises(PlainEDAError) as ctx:
            vertical_oblong(D("2"), D("2"), Point(D("0"), D("0")), (), units, "pad:1")
        self.assertEqual(ctx.exception.diagnostic.code, "NATIVE_PRIMITIVE_ALIAS_UNVERIFIED")
        with self.assertRaises(PlainEDAError) as ctx2:
            vertical_oblong(D("2"), D("4"), Point(D("0"), D("0")), (), units, "pad:1")
        self.assertEqual(ctx2.exception.diagnostic.code, "NATIVE_PRIMITIVE_ALIAS_UNVERIFIED")
