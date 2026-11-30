"""Unit conversion copper topology preservation contracts.

Validates that board unit conversion preserves electrical topology across
all conductor geometry pairs (Line, Arc, Circle, Path) and layer spaces,
rejecting quantization-induced inter-net collisions while admitting pre-existing
contacts and safe same-net quantizations with bounded broad-phase comparison work
on separated routes.
"""

from __future__ import annotations

import json
import random
import time
import unittest
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import conversion_contacts, conversion_topology
from plaineda.board import model as m
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Point
from plaineda.core.values import EntityId, Units


class _ComparisonWork:
    """Observe real bound comparisons, independently of the candidate iterator."""

    def __init__(self, limit: int | None = None) -> None:
        self.count = 0
        self.limit = limit

    def observe(self) -> None:
        self.count += 1
        if self.limit is not None and self.count > self.limit:
            raise AssertionError(
                f"broad-phase bound-comparison work exceeded budget ({self.count} > {self.limit})"
            )


def _instrument_bounds(bucket, work):
    # Decimal subclasses preserve exact comparisons and also observe comparisons
    # performed inside sorted(), selection, expiry and rejected bbox screenings.
    class Bound(D):
        def __lt__(self, other):
            work.observe()
            return super().__lt__(other)

        def __le__(self, other):
            work.observe()
            return super().__le__(other)

        def __gt__(self, other):
            work.observe()
            return super().__gt__(other)

        def __ge__(self, other):
            work.observe()
            return super().__ge__(other)

        def __eq__(self, other):
            work.observe()
            return super().__eq__(other)

        def __ne__(self, other):
            work.observe()
            return super().__ne__(other)

    return [tuple(Bound(value) for value in item[:4]) + item[4:] for item in bucket]


def _bbox_reference(bucket):
    """Deliberately enumerate all pairs, retaining both closed bbox filters."""
    for first in range(len(bucket)):
        for second in range(first + 1, len(bucket)):
            a, b = bucket[first], bucket[second]
            if a[1] >= b[0] and b[1] >= a[0] and a[3] >= b[2] and b[3] >= a[2]:
                yield first, second


def _point(x: str, y: str) -> Point:
    return Point(D(x), D(y))


def _route(net: str, y: str, curved: bool) -> m.Route:
    geometry = (
        Arc(_point("1", y), _point("-1", y), _point("0", y))
        if curved
        else Line(_point("-1", y), _point("1", y))
    )
    return m.Route(net, "TOP", D("0.006"), (m.RouteSegment(geometry),))


def _board(
    a: m.Route,
    b: m.Route | None = None,
    shape: m.CopperShape | None = None,
) -> m.Board:
    return m.Board(
        EntityId("topology-probe"),
        "topology-probe",
        Units("mm", 4),
        logical=m.BoardLogical((m.Net("A"), m.Net("B"))),
        routing=m.BoardRouting(routes=(a,) + ((b,) if b else ())),
        copper=m.BoardCopper(shapes=(shape,) if shape else ()),
    )


class BoardUnitConversionTopologyContracts(unittest.TestCase):
    def assert_conversion_rejects_new_inter_net_contact(self, original: m.Board) -> None:
        with self.assertRaises(PlainEDAError) as context:
            convert_board_units(original, Units("mm", 2))
        self.assertIn("COLLISION", context.exception.diagnostic.code)

    def test_control_separate_lines_stay_separate(self) -> None:
        original = _board(_route("A", "0.0101", False), _route("B", "0.0299", False))
        result = convert_board_units(original, Units("mm", 2))
        self.assertEqual(len(result.board.routing.routes), 2)

    def test_control_colliding_lines_are_refused(self) -> None:
        original = _board(_route("A", "-0.0049", False), _route("B", "0.0049", False))
        self.assert_conversion_rejects_new_inter_net_contact(original)
        with self.assertRaises(PlainEDAError) as context:
            convert_board_units(original, Units("mm", 2))
        self.assertEqual(context.exception.diagnostic.code, "BOARD_UNIT_CONVERSION_ROUTE_COLLISION")
        self.assertEqual(context.exception.diagnostic.location, "routing.routes[index=0,net=A]")
        self.assertEqual(
            context.exception.diagnostic.message,
            "Unit quantization caused distinct-net tracks 'A' and 'B' to collide on layer 'TOP'.",
        )

    def test_two_distinct_net_arcs_must_not_collapse_to_same_arc(self) -> None:
        original = _board(_route("A", "-0.0049", True), _route("B", "0.0049", True))
        self.assert_conversion_rejects_new_inter_net_contact(original)

    def test_arc_must_not_collapse_onto_other_net_line(self) -> None:
        original = _board(_route("A", "-0.0049", False), _route("B", "0.0049", True))
        self.assert_conversion_rejects_new_inter_net_contact(original)

    def test_static_circle_must_not_collapse_onto_other_net_line(self) -> None:
        a = _route("A", "-0.0049", False)
        shape = m.CopperShape("B", "TOP", Circle(_point("0", "0.0049"), D("0.006")))
        original = _board(a, shape=shape)
        self.assert_conversion_rejects_new_inter_net_contact(original)

    def test_new_short_concentric_arcs_of_different_radii(self) -> None:
        a = m.Route(
            "A",
            "TOP",
            D("0.006"),
            (m.RouteSegment(Arc(_point("0.9951", "0"), _point("-0.9951", "0"), _point("0", "0"))),),
        )
        b = m.Route(
            "B",
            "TOP",
            D("0.006"),
            (m.RouteSegment(Arc(_point("1.0049", "0"), _point("-1.0049", "0"), _point("0", "0"))),),
        )
        original = _board(a, b)
        self.assert_conversion_rejects_new_inter_net_contact(original)

    def test_new_short_on_curved_path_boundary_outside_endpoints_bbox(self) -> None:
        from plaineda.core.geometry import Path as GeomPath

        boundary = GeomPath(
            (
                Arc(_point("-0.9951", "0"), _point("0.9951", "0"), _point("0", "0")),
                Arc(_point("0.9951", "0"), _point("-0.9951", "0"), _point("0", "0")),
            ),
            closed=True,
        )
        shape = m.CopperShape("B", "TOP", boundary)
        route = m.Route(
            "A",
            "TOP",
            D("0.01"),
            (m.RouteSegment(Line(_point("-0.5", "1.0049"), _point("0.5", "1.0049"))),),
        )
        original = _board(route, shape=shape)
        self.assert_conversion_rejects_new_inter_net_contact(original)

    def test_new_short_as_track_leaves_void_after_quantization(self) -> None:
        route = m.Route(
            "A",
            "TOP",
            D("0.01"),
            (m.RouteSegment(Line(_point("-0.05", "0.9951"), _point("0.05", "0.9951"))),),
        )
        hole = Circle(_point("0", "0.0049"), D("1"))
        shape = m.CopperShape("B", "TOP", Circle(_point("0", "0"), D("2")), voids=(hole,))
        original = _board(route, shape=shape)
        self.assert_conversion_rejects_new_inter_net_contact(original)

    def test_oracle_line_arc_secant_intersection(self) -> None:
        from plaineda.board.conversion_contacts import _line_touches_arc

        chord = Line(_point("-2", "0.6"), _point("2", "0.6"))
        upper = Arc(_point("1", "0"), _point("-1", "0"), _point("0", "0"))
        self.assertTrue(_line_touches_arc(chord, D("0.01"), upper, D("0.01")))

    def test_oracle_arc_arc_secant_intersection(self) -> None:
        from plaineda.board.conversion_contacts import _arc_touches_arc

        a = Arc(_point("1", "0"), _point("-1", "0"), _point("0", "0"))
        b = Arc(_point("2", "0"), _point("0", "0"), _point("1", "0"))
        self.assertTrue(_arc_touches_arc(a, D("0.01"), b, D("0.01")))

    def test_decimal_inexact_trap_must_not_escape_topology_check(self) -> None:
        import decimal
        from decimal import localcontext

        a = m.Route(
            "A",
            "TOP",
            D("0.01"),
            (m.RouteSegment(Arc(_point("1", "1"), _point("-1", "1"), _point("0", "0"))),),
        )
        b = m.Route(
            "B",
            "TOP",
            D("0.01"),
            (m.RouteSegment(Arc(_point("11", "1"), _point("9", "1"), _point("10", "0"))),),
        )
        original = _board(a, b)
        with localcontext() as ctx:
            ctx.traps[decimal.Inexact] = True
            ctx.traps[decimal.Rounded] = True
            converted = convert_board_units(original, Units("mm", 2))
        self.assertEqual(len(converted.board.routing.routes), 2)

    def test_preexisting_contact_remains_admitted(self) -> None:
        # Two tracks of different nets touching at origin before conversion
        r1 = m.Route(
            "A", "TOP", D("0.01"), (m.RouteSegment(Line(_point("0", "0"), _point("1", "0"))),)
        )
        r2 = m.Route(
            "B", "TOP", D("0.01"), (m.RouteSegment(Line(_point("1", "0"), _point("2", "0"))),)
        )
        original = m.Board(
            EntityId("preexisting"),
            "preexisting",
            Units("mm", 4),
            logical=m.BoardLogical((m.Net("A"), m.Net("B"))),
            routing=m.BoardRouting(routes=(r1, r2)),
        )
        candidate_count = 0
        contact_results: list[bool] = []
        candidate_pairs = conversion_topology._short_candidate_pairs
        item_touches = conversion_contacts.item_touches

        def observe_candidates(bucket):
            nonlocal candidate_count
            for pair in candidate_pairs(bucket):
                candidate_count += 1
                yield pair

        def observe_contact(*args, **kwargs):
            result = item_touches(*args, **kwargs)
            contact_results.append(result)
            return result

        with (
            patch.object(conversion_topology, "_short_candidate_pairs", observe_candidates),
            patch.object(conversion_contacts, "item_touches", side_effect=observe_contact),
        ):
            converted = convert_board_units(original, Units("mm", 2))
        self.assertEqual(len(converted.board.routing.routes), 2)
        self.assertEqual(candidate_count, 1)
        self.assertIn(True, contact_results)

    def test_same_net_coincident_tracks_admitted(self) -> None:
        original = m.Board(
            EntityId("same-net"),
            "same-net",
            Units("mm", 4),
            logical=m.BoardLogical((m.Net("A"),)),
            routing=m.BoardRouting(
                routes=(
                    _route("A", "-0.0049", False),
                    _route("A", "0.0049", False),
                )
            ),
        )
        converted = convert_board_units(original, Units("mm", 2))
        self.assertEqual(len(converted.board.routing.routes), 2)

    def test_topology_verification_scalability_broad_phase(self) -> None:
        self._assert_scalability_work(x_separated=False)

    def test_topology_verification_scalability_x_separated(self) -> None:
        self._assert_scalability_work(x_separated=True)

    def test_filtered_all_pairs_mutant_exceeds_work_budget(self) -> None:
        # This mutant emits zero pairs for the ORIGINAL 1,000 horizontal routes.
        # It must fail on work before producing any output, not on yield count.
        with (
            patch.object(conversion_topology, "_short_candidate_pairs", _bbox_reference),
            self.assertRaisesRegex(AssertionError, "bound-comparison work exceeded budget"),
        ):
            self._assert_scalability_work(x_separated=False)

    def test_filtered_reference_measures_discarded_pair_work(self) -> None:
        geometry = Line(_point("0", "0"), _point("100", "0"))
        bucket = [
            (D(0), D(100), D(i * 10), D(i * 10 + 1), "A", geometry, D(0), str(i))
            for i in range(1000)
        ]
        work = _ComparisonWork()
        self.assertEqual(list(_bbox_reference(_instrument_bounds(bucket, work))), [])
        # All 499,500 pairs pass the two x comparisons and fail the first y
        # comparison. This calibrates the observer against independently known work.
        self.assertEqual(work.count, 3 * 1000 * 999 // 2)
        print(json.dumps({"filtered_pair_screenings": 499500, "bound_comparisons": work.count}))

    def _assert_scalability_work(self, *, x_separated: bool) -> None:
        routes = tuple(
            m.Route(
                f"NET_{i}",
                "TOP",
                D("0.010"),
                (
                    m.RouteSegment(
                        Line(_point(str(i * 10), "0"), _point(str(i * 10), "100"))
                        if x_separated
                        else Line(_point("0", str(i * 10)), _point("100", str(i * 10)))
                    ),
                ),
            )
            for i in range(1000)
        )
        nets = tuple(m.Net(f"NET_{i}") for i in range(1000))
        board = m.Board(
            EntityId("large-scale"),
            "large-scale",
            Units("mm", 4),
            logical=m.BoardLogical(nets=nets),
            routing=m.BoardRouting(routes=routes),
        )
        candidate_count = 0
        # O(n log n) allowance for BOTH axis selections, sorting and sweep work
        # on these separated fixtures. Dense overlaps may need quadratic output.
        work = _ComparisonWork(8 * len(routes) * len(routes).bit_length())
        candidate_pairs = conversion_topology._short_candidate_pairs

        def observe_candidates(bucket):
            nonlocal candidate_count
            for pair in candidate_pairs(_instrument_bounds(bucket, work)):
                candidate_count += 1
                yield pair

        start = time.perf_counter()
        try:
            with patch.object(conversion_topology, "_short_candidate_pairs", observe_candidates):
                converted = convert_board_units(board, Units("mm", 2))
        finally:
            print(
                json.dumps(
                    {
                        "axis": "x" if x_separated else "y",
                        "iterator": candidate_pairs.__name__,
                        "bound_comparisons": work.count,
                        "work_limit": work.limit,
                        "emitted_pairs": candidate_count,
                        "elapsed_seconds": time.perf_counter() - start,
                    }
                )
            )
        self.assertEqual(len(converted.board.routing.routes), 1000)
        self.assertEqual(converted.board.routing.routes, routes)
        self.assertEqual(converted.board.units, Units("mm", 2))
        self.assertEqual(candidate_count, 0)

    def test_candidate_pairs_match_seeded_brute_force_bboxes(self) -> None:
        rng = random.Random(20261130)
        geometry = Line(_point("0", "0"), _point("1", "0"))
        # Inclusive edges, zero extents, ties, negative coordinates, nested and
        # dense boxes, and both anisotropic orientations in shuffled owner order.
        for trial in range(320):
            bucket = []
            for index in range(trial % 41):
                x, y = (D(rng.randrange(-20, 21)) for _ in range(2))
                dx, dy = (D(rng.randrange(0, 21)) for _ in range(2))
                if trial % 4 == 0:
                    x, dx = D(0), D(100)
                elif trial % 4 == 1:
                    y, dy = D(0), D(100)
                bucket.append((x, x + dx, y, y + dy, "A", geometry, D(0), str(index)))
            rng.shuffle(bucket)
            with self.subTest(trial=trial):
                expected = set(_bbox_reference(bucket))
                actual = list(conversion_topology._short_candidate_pairs(bucket))
                self.assertEqual(set(actual), expected)
                self.assertEqual(len(actual), len(expected))
                self.assertTrue(all(a < b for a, b in actual))
                self.assertEqual(actual, list(conversion_topology._short_candidate_pairs(bucket)))
                work = _ComparisonWork()
                self.assertEqual(
                    actual,
                    list(
                        conversion_topology._short_candidate_pairs(_instrument_bounds(bucket, work))
                    ),
                )

    def test_closed_bbox_edges_and_dense_outputs_are_retained(self) -> None:
        geometry = Line(_point("0", "0"), _point("1", "0"))
        for bounds in (
            [(0, 1, 0, 1), (1, 2, 1, 2), (1, 1, 1, 1)],
            [(0, 100, 0, 100)] * 24,
        ):
            bucket = [
                tuple(D(value) for value in box) + ("A", geometry, D(0), str(index))
                for index, box in enumerate(bounds)
            ]
            with self.subTest(size=len(bucket)):
                actual = list(conversion_topology._short_candidate_pairs(bucket))
                self.assertEqual(set(actual), set(_bbox_reference(bucket)))
                self.assertEqual(len(actual), len(bucket) * (len(bucket) - 1) // 2)

    def test_seeded_public_conversion_matches_bbox_reference(self) -> None:
        rng = random.Random(20261130)
        outcomes: set[str] = set()

        def outcome(board):
            try:
                return convert_board_units(board, Units("mm", 2))
            except PlainEDAError as exc:
                # Multiple new shorts may have different first witnesses under
                # the chosen sweep. Their stable diagnostic category must agree.
                return exc.diagnostic.code

        for trial in range(64):
            routes = tuple(
                m.Route(
                    "A" if index % 2 == 0 else "B",
                    "BOTTOM" if index % 3 == 0 else "TOP",
                    D("0.006"),
                    (
                        m.RouteSegment(
                            Line(
                                Point(D(-1), D(rng.randrange(-200, 201)) / 10000),
                                Point(D(1), D(rng.randrange(-200, 201)) / 10000),
                            )
                        ),
                    ),
                )
                for index in range(2 + trial % 7)
            )
            board = m.Board(
                EntityId("seeded-topology"),
                "seeded-topology",
                Units("mm", 4),
                logical=m.BoardLogical((m.Net("A"), m.Net("B"))),
                routing=m.BoardRouting(routes=routes),
            )
            with self.subTest(trial=trial):
                actual = outcome(board)
                with patch.object(conversion_topology, "_short_candidate_pairs", _bbox_reference):
                    expected = outcome(board)
                self.assertEqual(actual, expected)
                outcomes.add(actual if isinstance(actual, str) else "converted")
        self.assertIn("converted", outcomes)
        self.assertIn("BOARD_UNIT_CONVERSION_ROUTE_COLLISION", outcomes)


if __name__ == "__main__":
    unittest.main()
