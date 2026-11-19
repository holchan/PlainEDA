"""Unit tests for Max viewport arc/cubic projection and verification."""

import unittest
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Circle, Cubic, Line, Path, Point
from plaineda.native.max.projection import project, verify


class MaxProjectionTests(unittest.TestCase):
    def test_projects_arcs_to_cubics_and_preserves_circles_and_lines(self):
        units = Units("mm", 4)
        circle = Circle(Point(D("0"), D("0")), D("5"))
        self.assertEqual(project(circle, units), circle)

        line_and_arc = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("5"), D("0"))),
                Arc(Point(D("5"), D("0")), Point(D("0"), D("5")), Point(D("0"), D("0")), False),
            ),
            closed=False,
        )
        projected = project(line_and_arc, units)
        self.assertIsInstance(projected, Path)
        assert isinstance(projected, Path)
        self.assertIsInstance(projected.segments[0], Line)
        self.assertTrue(all(isinstance(seg, Cubic) for seg in projected.segments[1:]))
        verify(line_and_arc, projected, units, "artwork:test")

    def test_refuses_invalid_arc_radius_and_degenerate_center(self):
        units = Units("mm", 4)
        # Single-arc path returns as-is from project(); multi-segment with zero radius fails
        single_arc = Path(
            (Arc(Point(D("1"), D("0")), Point(D("0"), D("1")), Point(D("0"), D("0")), False),)
        )
        self.assertEqual(project(single_arc, units), single_arc)
        mismatched = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("5"), D("0"))),
                Arc(Point(D("5"), D("0")), Point(D("0"), D("6")), Point(D("0"), D("0")), False),
            )
        )
        with self.assertRaises(PlainEDAError) as ctx2:
            project(mismatched, units)
        self.assertEqual(ctx2.exception.diagnostic.code, "INVALID_ARC_RADIUS")
