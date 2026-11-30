"""Arc partitioning preserves exact Board route geometry and sweep multiplicity."""

import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import ROUND_DOWN, ROUND_UP, Inexact, Rounded, localcontext
from decimal import Decimal as D
from fractions import Fraction
from io import StringIO

from plaineda.application import Context, registry
from plaineda.board import model as m
from plaineda.board import source
from plaineda.board._codec import mergeable
from plaineda.board.comparison import compare
from plaineda.board.routing import normalize
from plaineda.cli import main
from plaineda.core.boundaries import supported
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps
from plaineda.core.geometry import Arc, Line, Path, Point
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory


class BoardArcNormalizationTests(unittest.TestCase):
    def _board(self, routes: tuple[m.Route, ...], extra_nets: tuple[str, ...] = ()) -> m.Board:
        board = source.from_data(source.blank())
        return replace(
            board,
            logical=m.BoardLogical((m.Net("N"), *(m.Net(name) for name in extra_nets))),
            routing=m.BoardRouting(routes),
        )

    def test_exact_squared_radius_reads_authored_coordinates_without_context_effects(self):
        start, end = Point(D("1.2345"), D(0)), Point(D(".7407"), D(".9876"))
        for offset in ("0", "1e-28", "1e-80"):
            # (2t,t) lies on this chord's perpendicular bisector.
            exponent = D(offset).as_tuple().exponent
            center = Point(D(f"2e{exponent}") if offset != "0" else D(0), D(offset))
            cx, cy = Fraction(center.x), Fraction(center.y)
            expected = (Fraction("1.2345") - cx) ** 2 + cy**2
            equal = Arc(start, end, center)
            unequal = replace(equal, center=Point(center.x, D(".00001")))
            for precision in (4, 28, 60):
                for rounding in (ROUND_DOWN, ROUND_UP):
                    for flagged in (False, True):
                        with (
                            self.subTest(
                                offset=offset,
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
                            self.assertIsInstance(equal.exact_radius_squared(), Fraction)
                            self.assertEqual(equal.exact_radius_squared(), expected)
                            self.assertEqual(
                                replace(
                                    equal, start=end, end=start, clockwise=True
                                ).exact_radius_squared(),
                                expected,
                            )
                            self.assertIsNone(unequal.exact_radius_squared())
                            self.assertEqual(ctx.flags, before.flags)
                            self.assertEqual(ctx.traps, before.traps)
                            self.assertEqual(ctx.prec, before.prec)
                            self.assertEqual(ctx.rounding, before.rounding)

    def test_low_precision_support_and_public_route_radius_validation(self):
        start, center = Point(D("1.2345"), D(0)), Point(D(0), D(0))
        with temporary_directory() as root:
            for ordinate in ("1.2344", "1.2345"):
                arc = Arc(start, Point(D(0), D(ordinate)), center)
                boundary = Path((arc, Line(arc.end, start)), True)
                route = m.Route("N", "TOP", D(".2"), (m.RouteSegment(arc),))
                document = source.blank().with_field(
                    "logical", source.section_data("logical", m.BoardLogical((m.Net("N"),)))
                )
                path = root / f"{ordinate}.toml"
                path.write_text(
                    dumps(document)
                    + '\n[routing]\nschema = "plaineda/board-routing/1"\n'
                    + '[[routing.routes]]\nnet = "N"\nlayer = "TOP"\nwidth = 0.2\n'
                    + 'start = [1.2345, 0]\n[[routing.routes.segments]]\nkind = "arc"\n'
                    + f"to = [0, {ordinate}]\ncenter = [0, 0]\nclockwise = false\n",
                    encoding="utf-8",
                )
                for rounding in (ROUND_DOWN, ROUND_UP):
                    for flagged in (False, True):
                        with (
                            self.subTest(ordinate=ordinate, rounding=rounding, flagged=flagged),
                            localcontext() as ctx,
                        ):
                            ctx.prec, ctx.rounding = 4, rounding
                            ctx.traps[Inexact] = ctx.traps[Rounded] = True
                            ctx.clear_flags()
                            ctx.flags[Inexact] = ctx.flags[Rounded] = flagged
                            before = ctx.copy()
                            valid = ordinate == "1.2345"
                            self.assertEqual(supported(boundary), valid)
                            if valid:
                                self._board((route,))
                                registry().validate(path, Context(Resolver(())), portable=True)
                            else:
                                for operation in (
                                    lambda route=route: self._board((route,)),
                                    lambda path=path: registry().validate(
                                        path, Context(Resolver(())), portable=True
                                    ),
                                ):
                                    with self.assertRaises(PlainEDAError) as caught:
                                        operation()
                                    self.assertEqual(
                                        caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ARC"
                                    )
                                    self.assertIn(
                                        "routing.routes[0].segments[0]",
                                        caught.exception.diagnostic.location,
                                    )
                            output = StringIO()
                            with redirect_stdout(output):
                                status = main(["--json", "validate", "--portable", str(path)])
                            result = json.loads(output.getvalue())
                            self.assertEqual(status, 0 if valid else 1)
                            if valid:
                                self.assertTrue(result["valid"])
                            else:
                                self.assertEqual(result["error"], "BOARD_INVALID_ROUTE_ARC")
                                self.assertIn("routing.routes[0].segments[0]", result["location"])
                            self.assertEqual(ctx.flags, before.flags)
                            self.assertEqual(ctx.traps, before.traps)
                            self.assertEqual(ctx.prec, before.prec)
                            self.assertEqual(ctx.rounding, before.rounding)

    def test_circular_projection_ignores_arc_seam_and_direction(self):
        center = Point(D("11"), D("13"))
        horizontal = (Point(D("6"), D("13")), Point(D("16"), D("13")))
        vertical = (Point(D("11"), D("8")), Point(D("11"), D("18")))

        def circle(
            center: Point, diameter: tuple[Point, Point], clockwise: bool, width: D = D("0.2")
        ) -> m.Board:
            first, second = diameter
            route = m.Route(
                "N",
                "TOP",
                width,
                (
                    m.RouteSegment(Arc(first, second, center, clockwise)),
                    m.RouteSegment(Arc(second, first, center, clockwise)),
                ),
            )
            return self._board((route,))

        expected = circle(center, horizontal, False)
        candidates = (
            circle(center, vertical, False),
            circle(center, horizontal, True),
            circle(center, vertical, True),
        )
        for candidate in candidates:
            with self.subTest(candidate=candidate.routing.routes[0].segments[0].geometry):
                self.assertEqual(source.data(expected), source.data(candidate))
                self.assertEqual(compare(expected, candidate), ())

        quarters = tuple(
            Point(D(x), D(y))
            for x, y in ((16, 13), (11, 18), (6, 13), (11, 8))
        )
        quarter_route = m.Route(
            "N",
            "TOP",
            D("0.2"),
            tuple(
                m.RouteSegment(Arc(quarters[index], quarters[(index + 1) % 4], center))
                for index in range(4)
            ),
        )
        quarter_board = self._board((quarter_route,))
        self.assertEqual(source.data(expected), source.data(quarter_board))
        self.assertEqual(compare(expected, quarter_board), ())
        quarter_paths = self._board(
            tuple(
                m.Route(
                    "N",
                    "TOP",
                    D("0.2"),
                    (m.RouteSegment(Arc(quarters[index], quarters[(index + 1) % 4], center)),),
                )
                for index in range(4)
            )
        )
        self.assertEqual(source.data(expected), source.data(quarter_paths))
        self.assertEqual(compare(expected, quarter_paths), ())

        for changed in (
            circle(
                Point(D("11.001"), D("13")),
                (Point(D("6.001"), D("13")), Point(D("16.001"), D("13"))),
                False,
            ),
            circle(center, (Point(D("5"), D("13")), Point(D("17"), D("13"))), False),
            circle(center, horizontal, False, D("0.3")),
        ):
            self.assertNotEqual(source.data(expected), source.data(changed))
        with temporary_directory() as root:
            horizontal_path = source.write_source(expected, root / "horizontal" / "board.toml")
            vertical_path = source.write_source(
                circle(center, vertical, False), root / "vertical" / "board.toml"
            )
            validation_digests = []
            for path in (horizontal_path, vertical_path):
                output = StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(["--json", "validate", str(path)]), 0)
                validation_digests.append(json.loads(output.getvalue())["semantic_digest"])
            self.assertEqual(validation_digests[0], validation_digests[1])
            self.assertEqual(
                source.load(horizontal_path).semantic_digest,
                source.load(vertical_path).semantic_digest,
            )
            self.assertEqual(source.load(horizontal_path).semantic_digest, validation_digests[0])
            loaded = source.load(horizontal_path).value
            loaded_route = loaded.routing.routes[0]
            self.assertTrue(
                all(isinstance(segment.geometry, Arc) for segment in loaded_route.segments)
            )
            self.assertTrue(
                all(segment.geometry.center == center for segment in loaded_route.segments)
            )
            self.assertEqual(loaded_route.width, D("0.2"))
            self.assertEqual(
                {point for segment in loaded_route.segments for point in (
                    segment.geometry.start, segment.geometry.end
                )},
                set(horizontal),
            )
            self.assertNotEqual(
                (horizontal_path.parent / "board.sources" / "routing.toml").read_bytes(),
                (vertical_path.parent / "board.sources" / "routing.toml").read_bytes(),
            )
            for arguments in (
                ["diff", str(horizontal_path), str(vertical_path)],
                ["--json", "diff", str(horizontal_path), str(vertical_path)],
            ):
                output = StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(arguments), 0)
                rendered = output.getvalue()
                if "--json" in arguments:
                    self.assertTrue(json.loads(rendered)["equivalent"])
                else:
                    self.assertEqual(rendered, "Semantically equivalent\n")

    def test_circular_projection_keeps_exact_radius_and_rejects_extra_turns(self):
        center = Point(D("11"), D("13"))
        diameter = (Point(D("10"), D("11")), Point(D("12"), D("15")))
        route = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (
                m.RouteSegment(Arc(diameter[0], diameter[1], center)),
                m.RouteSegment(Arc(diameter[1], diameter[0], center)),
            ),
        )
        board = self._board((route,))
        projected = source.data(board).require("routing")
        self.assertEqual(
            projected.require("routes")[0].entries,
            (
                ("center", (D("11"), D("13"))),
                ("layer", "TOP"),
                ("net", "N"),
                ("radius_squared", D("5")),
                ("width", D("0.2")),
            ),
        )
        doubled = self._board((route, route))
        self.assertNotEqual(source.data(board), source.data(doubled))

        single_semicircle = self._board(
            (m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Arc(*diameter, center)),)),)
        )
        out_and_back = self._board(
            (
                m.Route(
                    "N",
                    "TOP",
                    D("0.2"),
                    (
                        m.RouteSegment(Arc(diameter[0], diameter[1], center, False)),
                        m.RouteSegment(Arc(diameter[1], diameter[0], center, True)),
                    ),
                ),
            )
        )
        self.assertNotEqual(source.data(board), source.data(single_semicircle))
        self.assertNotEqual(source.data(board), source.data(out_and_back))
        twice_traced = replace(
            route,
            segments=route.segments + route.segments,
        )
        self.assertNotEqual(source.data(board), source.data(self._board((twice_traced,))))
        transition = replace(
            route,
            segments=(replace(route.segments[0], width=D("0.3")), route.segments[1]),
        )
        self.assertNotEqual(source.data(board), source.data(self._board((transition,))))

        large_radius = D("12345678901234567890123456789")
        large_circle = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (
                m.RouteSegment(
                    Arc(
                        Point(large_radius, D(0)),
                        Point(large_radius.copy_negate(), D(0)),
                        Point(D(0), D(0)),
                    )
                ),
                m.RouteSegment(
                    Arc(
                        Point(large_radius.copy_negate(), D(0)),
                        Point(large_radius, D(0)),
                        Point(D(0), D(0)),
                    )
                ),
            ),
        )
        with localcontext() as context:
            context.prec = 2
            large_data = source.data(self._board((large_circle,)))
        self.assertEqual(
            large_data.require("routing").require("routes")[0].require("radius_squared"),
            D("152415787532388367504953515625361987875019051998750190521"),
        )

    def test_branch_junction_at_circle_endpoint_stays_observable(self):
        center = Point(D("11"), D("13"))
        left, right = Point(D("6"), D("13")), Point(D("16"), D("13"))
        circle = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (
                m.RouteSegment(Arc(left, right, center)),
                m.RouteSegment(Arc(right, left, center)),
            ),
        )
        branch = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (m.RouteSegment(Line(left, Point(D("2"), D("13")))),),
        )
        board = self._board((circle, branch))
        routes = source.data(board).require("routing").require("routes")
        self.assertEqual(len(routes), 2)
        self.assertTrue(all(isinstance(item, Table) for item in routes))
        self.assertTrue(all(item.get("radius_squared") is None for item in routes))
        self.assertNotEqual(compare(self._board((circle,)), board), ())

        top = Point(D("11"), D("18"))
        mid_arc_branch = replace(
            branch,
            segments=(m.RouteSegment(Line(top, Point(D("11"), D("20")))),),
        )
        interior_junction = self._board((circle, mid_arc_branch))
        projected = source.data(interior_junction).require("routing").require("routes")
        self.assertTrue(all(isinstance(item, Table) for item in projected))
        self.assertTrue(all(item.get("radius_squared") is None for item in projected))
        self.assertTrue(compare(self._board((circle,)), interior_junction))

    def test_unrelated_route_junction_does_not_anchor_an_isolated_circle(self):
        center = Point(D("11"), D("13"))
        left, right = Point(D("6"), D("13")), Point(D("16"), D("13"))
        circle = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (
                m.RouteSegment(Arc(left, right, center)),
                m.RouteSegment(Arc(right, left, center)),
            ),
        )
        branches = tuple(
            m.Route(
                "OTHER",
                "BOTTOM",
                D("0.2"),
                (m.RouteSegment(Line(left, Point(D(x), D(y)))),),
            )
            for x, y in ((2, 13), (6, 18), (6, 8))
        )
        projected = source.data(
            self._board((circle, *branches), extra_nets=("OTHER",))
        ).require("routing").require("routes")
        self.assertTrue(
            any(
                isinstance(item, Table) and item.get("radius_squared") == D("25")
                for item in projected
            )
        )

    def test_translated_arc_partition_has_one_canonical_source(self):
        center = Point(D("100000000000000000000"), D("100000000000000000000"))
        start = Point(D("100000000000000000005"), center.y)
        joint = Point(D("100000000000000000003"), D("100000000000000000004"))
        end = Point(center.x, D("100000000000000000005"))
        whole = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Arc(start, end, center)),))
        split = replace(
            whole,
            segments=(
                m.RouteSegment(Arc(start, joint, center)),
                m.RouteSegment(Arc(joint, end, center)),
            ),
        )
        base = source.from_data(source.blank())
        base = replace(base, logical=m.BoardLogical((m.Net("N"),)))
        whole_board = replace(base, routing=m.BoardRouting((whole,)))
        split_board = replace(base, routing=m.BoardRouting((split,)))
        self.assertEqual(source.data(split_board), source.data(whole_board))
        with temporary_directory() as root:
            path = source.write_source(split_board, root / "board.toml")
            loaded = source.load(path).value
            self.assertEqual(source.data(loaded), source.data(whole_board))
            self.assertEqual(normalize(loaded.routing.routes), loaded.routing.routes)

    def test_exact_sweep_order_does_not_erase_full_or_extra_revolutions(self):
        ring = tuple(
            Point(D(x), D(y))
            for x, y in ((5, 0), (3, 4), (0, 5), (-3, 4), (-5, 0), (-3, -4), (0, -5), (3, -4))
        )
        center = Point(D(0), D(0))
        for clockwise in (False, True):
            step = -1 if clockwise else 1
            for start in range(8):
                for first_sweep in range(1, 8):
                    for second_sweep in range(1, 8):
                        a = ring[start]
                        b = ring[(start + step * first_sweep) % 8]
                        c = ring[(start + step * (first_sweep + second_sweep)) % 8]
                        with self.subTest(
                            clockwise=clockwise,
                            start=start,
                            sweeps=(first_sweep, second_sweep),
                        ):
                            first = m.RouteSegment(Arc(a, b, center, clockwise))
                            second = m.RouteSegment(Arc(b, c, center, clockwise))
                            self.assertEqual(
                                mergeable(first, second), first_sweep + second_sweep < 8
                            )

    def test_zero_sweep_arc_is_not_hidden_by_coalescing(self):
        center = Point(D(0), D(0))
        first = m.RouteSegment(Arc(Point(D(5), D(0)), Point(D(3), D(0)), center))
        second = m.RouteSegment(Arc(first.geometry.end, Point(D(0), D(5)), center))
        self.assertFalse(mergeable(first, second))
        route = m.Route("N", "TOP", D("0.2"), (first, second))
        with self.assertRaises(PlainEDAError) as caught:
            normalize((route,))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ARC")

    def test_near_full_revolution_keeps_its_exact_gap(self):
        center = Point(D(0), D(0))
        radius = D("1.0000000000000000000000000000000000000001")
        a = Point(radius, D(0))
        b = Point(radius.copy_negate(), D(0))
        c = Point(D("0.9999999999999999999999999999999999999999"), D("-2e-20"))
        route = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (m.RouteSegment(Arc(a, b, center)), m.RouteSegment(Arc(b, c, center))),
        )
        expected = replace(route, segments=(m.RouteSegment(Arc(a, c, center)),))
        self.assertEqual(normalize((route,)), normalize((expected,)))


if __name__ == "__main__":
    unittest.main()
