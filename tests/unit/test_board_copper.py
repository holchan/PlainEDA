"""Route anchors use actual static copper, respecting holes and concavity."""

import json
import shutil
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import ROUND_DOWN, ROUND_UP, Inexact, Rounded, localcontext
from decimal import Decimal as D
from io import StringIO
from pathlib import Path as FilePath

from plaineda.application import Context, registry
from plaineda.board import model as m
from plaineda.board import source
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps
from plaineda.core.geometry import Arc, Circle, Line, Path, Point
from plaineda.core.resolution import Resolver
from plaineda.native.allegro.board import copper
from plaineda.native.allegro.board.routing import plan
from tests.fixtures.board_copper import copper_board, polygon
from tests.support import temporary_directory


class BoardCopperTests(unittest.TestCase):
    @staticmethod
    def radius_boundary(shifted=False, reverse=False):
        start, end, origin = (
            Point(D("1.2345"), D(0)),
            Point(D(".7407"), D(".9876")),
            Point(D(0), D(0)),
        )
        center = Point(D("2e-28"), D("1e-28")) if shifted else origin
        boundary = Path((Arc(start, end, center), Line(end, origin), Line(origin, start)), True)
        if reverse:
            return Path(
                tuple(
                    Arc(s.end, s.start, s.center, not s.clockwise)
                    if isinstance(s, Arc)
                    else Line(s.end, s.start)
                    for s in reversed(boundary.segments)
                ),
                True,
            )
        return boundary

    @staticmethod
    def write_copper(root, boundary, hole, grouped=False):
        if grouped:
            fixture = FilePath(__file__).resolve().parents[1] / "fixtures/analysis/grouped-load"
            shutil.copytree(fixture, root, dirs_exist_ok=True)
        else:
            root.mkdir(parents=True, exist_ok=True)
            (root / "board.toml").write_text(
                dumps(source.blank())
                + '\n[logical]\nschema = "plaineda/board-logical/1"\n'
                + 'nets = [{name = "GND"}]\n',
                encoding="utf-8",
            )
        with (root / "board.toml").open("a", encoding="utf-8") as stream:
            stream.write('\n[copper]\nfile = "copper.toml"\n')
        (root / "copper.toml").write_text(
            dumps(
                source.section_data(
                    "copper", m.BoardCopper((m.CopperShape("GND", "TOP", boundary, voids=(hole,)),))
                )
            ),
            encoding="utf-8",
        )
        return root / "board.toml"

    def assert_portable_void(self, path, valid):
        if valid:
            registry().validate(path, Context(Resolver(())), portable=True)
        else:
            with self.assertRaises(PlainEDAError) as caught:
                registry().validate(path, Context(Resolver(())), portable=True)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")
            self.assertIn(
                "copper.shapes[index=0,net=GND].voids[0]", caught.exception.diagnostic.location
            )
        output = StringIO()
        with redirect_stdout(output):
            status = main(["--json", "validate", "--portable", str(path)])
        result = json.loads(output.getvalue())
        self.assertEqual(status, 0 if valid else 1)
        if valid:
            self.assertTrue(result["valid"])
        else:
            self.assertEqual(result["error"], "BOARD_INVALID_COPPER_VOID")
            self.assertIn("copper.shapes[index=0,net=GND].voids[0]", result["location"])

    def test_exact_radius_void_clearance_public_precision_and_traps(self):
        with temporary_directory() as root:
            for reverse in (False, True):
                boundary = self.radius_boundary(reverse=reverse)
                for radius in (".1944", ".1945", ".1946"):
                    hole = Circle(Point(D(".96"), D(".4")), D(radius))
                    path = self.write_copper(root / f"{reverse}-{radius}", boundary, hole)
                    shape = m.CopperShape("GND", "TOP", boundary, voids=(hole,))
                    for precision in (28, 4):
                        for rounding in (ROUND_DOWN, ROUND_UP):
                            for flagged in (False, True):
                                with (
                                    self.subTest(
                                        reverse=reverse,
                                        radius=radius,
                                        precision=precision,
                                        rounding=rounding,
                                        flagged=flagged,
                                    ),
                                    localcontext() as ctx,
                                ):
                                    ctx.prec, ctx.rounding = precision, rounding
                                    ctx.traps[Inexact] = ctx.traps[Rounded] = True
                                    ctx.clear_flags()
                                    ctx.flags[Inexact] = ctx.flags[Rounded] = flagged
                                    before = ctx.copy()
                                    self.assertTrue(copper.supported(boundary))
                                    if radius == ".1944":
                                        copper.validate(shape)
                                    else:
                                        with self.assertRaises(PlainEDAError) as caught:
                                            copper.validate(shape)
                                        self.assertEqual(
                                            caught.exception.diagnostic.code,
                                            "BOARD_INVALID_COPPER_VOID",
                                        )
                                    self.assert_portable_void(path, radius == ".1944")
                                    self.assertEqual(ctx.flags, before.flags)
                                    self.assertEqual(ctx.traps, before.traps)
                                    self.assertEqual(ctx.prec, before.prec)
                                    self.assertEqual(ctx.rounding, before.rounding)

    def test_shifted_arc_grouped_board_and_study_portable_validation(self):
        with temporary_directory() as root:
            boundary = self.radius_boundary(shifted=True)
            for y in (".2", ".05", "-.2"):
                hole = Circle(Point(D(".6"), D(y)), D(".05"))
                board = self.write_copper(root / y, boundary, hole, grouped=True)
                for precision in (28, 60):
                    for name in ("board.toml", "study.toml"):
                        with (
                            self.subTest(y=y, precision=precision, name=name),
                            localcontext() as ctx,
                        ):
                            ctx.prec = precision
                            ctx.traps[Inexact] = ctx.traps[Rounded] = True
                            ctx.clear_flags()
                            ctx.flags[Rounded] = True
                            before = ctx.copy()
                            self.assertTrue(copper.supported(boundary))
                            self.assert_portable_void(board.with_name(name), y == ".2")
                            self.assertEqual(ctx.flags, before.flags)
                            self.assertEqual(ctx.traps, before.traps)
                            self.assertEqual(ctx.prec, before.prec)

    @staticmethod
    def rounded_boundary():
        def p(x, y):
            return Point(D(x), D(y))

        return Path(
            (
                Line(p(-6, 8), p(6, 8)),
                Arc(p(6, 8), p(8, 6), p(6, 6), clockwise=True),
                Line(p(8, 6), p(8, -6)),
                Arc(p(8, -6), p(6, -8), p(6, -6), clockwise=True),
                Line(p(6, -8), p(-6, -8)),
                Arc(p(-6, -8), p(-8, -6), p(-6, -6), clockwise=True),
                Line(p(-8, -6), p(-8, 6)),
                Arc(p(-8, 6), p(-6, 8), p(-6, 6), clockwise=True),
            ),
            True,
        )

    @staticmethod
    def arced_void():
        left, right = Point(D(-2), D(0)), Point(D(2), D(0))
        return Path(
            (
                Arc(left, right, Point(D(0), D(0)), clockwise=True),
                Line(right, left),
            ),
            True,
        )

    def test_exact_arc_winding_and_curved_void_membership(self):
        outer, void = self.rounded_boundary(), self.arced_void()
        self.assertTrue(copper.supported(outer))
        self.assertTrue(copper.supported(void))
        for x, y, expected in (
            (0, 0, True),
            (8, 7, False),
            (8, 0, True),
            (9, 0, False),
        ):
            with self.subTest(point=(x, y)):
                self.assertEqual(copper.contains(Point(D(x), D(y)), outer), expected)
        self.assertTrue(copper.contains(Point(D(0), D(".5")), void))
        self.assertTrue(copper.contains(Point(D(0), D(1)), void))
        self.assertFalse(copper.contains(Point(D(0), D(-1)), void))
        shape = m.CopperShape("INNER_NET", "INNER1", outer, voids=(void,))
        self.assertFalse(copper.connects(Point(D(0), D(".5")), shape))
        self.assertTrue(copper.connects(Point(D(0), D(-1)), shape))

    def test_multilayer_static_copper_and_route_require_a_declared_conductor(self):
        boundary, void = self.rounded_boundary(), self.arced_void()
        technology = m.BoardTechnology(
            layers=(m.Layer("INNER1"),),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        )
        shape = m.CopperShape("INNER_NET", "INNER1", boundary, voids=(void,))
        board = copper_board()
        board = replace(
            board,
            technology=technology,
            logical=m.BoardLogical((m.Net("INNER_NET"),)),
            copper=m.BoardCopper((shape,)),
            routing=m.BoardRouting(
                (
                    m.Route(
                        "INNER_NET",
                        "INNER1",
                        D(".2"),
                        (m.RouteSegment(Line(Point(D(0), D(-1)), Point(D(20), D(-1)))),),
                    ),
                )
            ),
        )
        program = "\n".join(plan(board))
        self.assertIn('"ETCH/INNER1"', program)
        self.assertIn("axlPathArcCenter", program)

        with self.assertRaises(PlainEDAError) as caught:
            copper.validate(replace(shape, layer="OUTER3"), copper.conductor_layers(technology))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE")

    def test_arc_with_nonmatching_endpoint_radius_remains_fail_closed(self):
        def p(x, y):
            return Point(D(x), D(y))

        malformed = Path(
            (
                Arc(p(2, 0), p(0, 3), p(0, 0)),
                Line(p(0, 3), p(2, 0)),
            ),
            True,
        )
        self.assertFalse(copper.supported(malformed))
        with self.assertRaises(PlainEDAError):
            copper.validate(m.CopperShape("N", "TOP", malformed))

    def test_exact_polygon_and_hole_membership_does_not_create_hidden_route_anchors(self):
        board = copper_board()
        shape = board.copper.shapes[0]
        for x, y, expected in (
            (0, 0, True),
            (1, 1, True),
            (3, 3, False),
            (7, 7, False),
            (20, 20, False),
        ):
            with self.subTest(point=(x, y)):
                self.assertEqual(copper.connects(Point(D(x), D(y)), shape), expected)
        notch = polygon(((0, 0), (4, 0), (4, 4), (3, 4), (3, 1), (1, 1), (1, 4), (0, 4)))
        self.assertFalse(copper.contains(Point(D(2), D(2)), notch))
        self.assertFalse(copper.contains(Point(D(2), D(4)), notch))
        self.assertFalse(copper.contains(Point(D(-1), D(4)), notch))
        self.assertTrue(copper.contains(Point(D(".5"), D(2)), notch))
        route = replace(
            board.routing.routes[0],
            segments=(
                replace(
                    board.routing.routes[0].segments[0],
                    geometry=replace(
                        board.routing.routes[0].segments[0].geometry, start=Point(D(3), D(3))
                    ),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            plan(replace(board, routing=replace(board.routing, routes=(route,))))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_FLOATING_ROUTE")

    def test_voids_are_explicit_and_dynamic_policy_is_still_refused(self):
        board = copper_board()
        program = "\n".join(plan(board))
        self.assertEqual(program.count("axlDBCreateVoid"), 3)
        with self.assertRaises(PlainEDAError):
            copper.validate(replace(board.copper.shapes[0], priority=2))

    def test_void_crossing_a_concave_notch_is_rejected_even_when_corners_are_inside(self):
        parent = polygon(
            ((0, 0), (8, 0), (8, 8), (6, 8), (6, 2), (2, 2), (2, 8), (0, 8))
        )
        crossing = polygon(((1, 4), (7, 4), (7, 5), (1, 5)))
        with self.assertRaises(PlainEDAError) as caught:
            copper.validate(m.CopperShape("N", "TOP", parent, voids=(crossing,)))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")

        board = copper_board()
        with self.assertRaises(PlainEDAError) as caught:
            replace(
                board,
                copper=m.BoardCopper(
                    (m.CopperShape("TOP_NET", "TOP", parent, voids=(crossing,)),)
                ),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")

        arm_hole = polygon(((".5", 4), ("1.5", 4), ("1.5", 5), (".5", 5)))
        copper.validate(m.CopperShape("N", "TOP", parent, voids=(arm_hole,)))

    def test_void_circle_tangency_and_between_sample_arc_penetration_are_rejected(self):
        parent = Circle(Point(D(0), D(0)), D(5))
        tangent = Circle(Point(D(3), D(0)), D(2))
        with self.assertRaises(PlainEDAError) as caught:
            copper.validate(m.CopperShape("N", "TOP", parent, voids=(tangent,)))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")

        penetrating_arc = Path(
            (
                Arc(Point(D(-3), D(3)), Point(D(3), D(3)), Point(D(0), D(3)), clockwise=True),
                Line(Point(D(3), D(3)), Point(D(-3), D(3))),
            ),
            True,
        )
        with self.assertRaises(PlainEDAError) as caught:
            copper.validate(m.CopperShape("N", "TOP", parent, voids=(penetrating_arc,)))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")

    def assert_void_validation(self, parent, hole, *, valid):
        shape = m.CopperShape("TOP_NET", "TOP", parent, voids=(hole,))
        board = copper_board()
        if valid:
            copper.validate(shape)
            constructed = replace(board, copper=m.BoardCopper((shape,)))
            self.assertEqual(constructed.copper.shapes, (shape,))
        else:
            with self.assertRaises(PlainEDAError) as caught:
                copper.validate(shape)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")
            with self.assertRaises(PlainEDAError) as caught:
                replace(board, copper=m.BoardCopper((shape,)))
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_COPPER_VOID")
            self.assertEqual(
                caught.exception.diagnostic.location,
                "copper.shapes[index=0,net=TOP_NET].voids[0]",
            )

    def test_circular_void_must_be_inside_rather_than_surround_its_parent(self):
        parent = polygon(((-2, -2), (2, -2), (2, 2), (-2, 2)))
        for radius in (1, 2, 3):
            with self.subTest(radius=radius):
                self.assert_void_validation(
                    parent, Circle(Point(D(0), D(0)), D(radius)), valid=radius == 1
                )

    def test_oblique_arc_void_tangency_and_crossing_in_both_windings(self):
        start, end, center = Point(D(9), D(8)), Point(D(6), D(11)), Point(D(6), D(8))
        for reverse in (False, True):
            hole = Path(
                (Arc(end, start, center, clockwise=True), Line(start, end))
                if reverse
                else (Arc(start, end, center), Line(end, start)),
                True,
            )
            for radius in ("12.99", "13", "13.01"):
                with self.subTest(reverse=reverse, radius=radius):
                    self.assert_void_validation(
                        Circle(Point(D(0), D(0)), D(radius)), hole, valid=radius == "13.01"
                    )

    def test_supporting_circle_tangency_outside_void_arc_sweep_is_allowed(self):
        start, end, center = Point(D(-3), D(8)), Point(D(-6), D(11)), Point(D(-6), D(8))
        for reverse in (False, True):
            hole = Path(
                (Arc(end, start, center, clockwise=True), Line(start, end))
                if reverse
                else (Arc(start, end, center), Line(end, start)),
                True,
            )
            with self.subTest(reverse=reverse):
                self.assert_void_validation(Circle(Point(D(0), D(0)), D(13)), hole, valid=True)

    def test_reversed_mixed_line_arc_void_is_strictly_contained(self):
        outer, hole = self.rounded_boundary(), self.arced_void()
        reversed_hole = Path(
            tuple(
                Arc(segment.end, segment.start, segment.center, not segment.clockwise)
                if isinstance(segment, Arc)
                else Line(segment.end, segment.start)
                for segment in reversed(hole.segments)
            ),
            True,
        )
        copper.validate(m.CopperShape("N", "TOP", outer, voids=(hole, reversed_hole)))
