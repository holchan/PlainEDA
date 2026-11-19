"""Unit tests for zero-error terminal line retrace projection."""

import unittest
from decimal import Decimal as D

from plaineda.core.geometry import Arc, Line, Path, Point
from plaineda.native.allegro.line_projection import terminal_retrace


class LineProjectionTests(unittest.TestCase):
    def test_removes_final_line_wholly_contained_in_previous_segment(self):
        path = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),
                Line(Point(D("10"), D("0")), Point(D("4"), D("0"))),
            )
        )
        projected = terminal_retrace(path)
        self.assertEqual(projected, Path((Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),)))

    def test_preserves_closed_single_arc_or_non_collinear_paths(self):
        closed = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),
                Line(Point(D("10"), D("0")), Point(D("0"), D("0"))),
            ),
            closed=True,
        )
        self.assertEqual(terminal_retrace(closed), closed)

        single = Path((Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),))
        self.assertEqual(terminal_retrace(single), single)

        non_collinear = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),
                Line(Point(D("10"), D("0")), Point(D("5"), D("1"))),
            )
        )
        self.assertEqual(terminal_retrace(non_collinear), non_collinear)

        with_arc = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),
                Arc(Point(D("10"), D("0")), Point(D("0"), D("0")), Point(D("5"), D("0")), False),
            )
        )
        self.assertEqual(terminal_retrace(with_arc), with_arc)

        overshoot = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),
                Line(Point(D("10"), D("0")), Point(D("-1"), D("0"))),
            )
        )
        self.assertEqual(terminal_retrace(overshoot), overshoot)
