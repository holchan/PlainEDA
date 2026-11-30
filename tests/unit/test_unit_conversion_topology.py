"""Unit conversion copper topology preservation contracts.

Validates that board unit conversion preserves electrical topology across
all conductor geometry pairs (Line, Arc, Circle, Path) and layer spaces,
rejecting quantization-induced inter-net collisions while admitting pre-existing
contacts and safe same-net quantizations with bounded broad-phase candidates.
"""

from __future__ import annotations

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
        routes = tuple(
            m.Route(
                f"NET_{i}",
                "TOP",
                D("0.010"),
                (m.RouteSegment(Line(_point("0", str(i * 10)), _point("100", str(i * 10)))),),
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
        candidate_limit = 2 * len(routes)
        candidate_pairs = conversion_topology._short_candidate_pairs

        def observe_candidates(bucket):
            nonlocal candidate_count
            for pair in candidate_pairs(bucket):
                candidate_count += 1
                if candidate_count > candidate_limit:
                    raise AssertionError(
                        "1,000-route broad phase exceeded its linear candidate-pair budget "
                        f"({candidate_count} > {candidate_limit})"
                    )
                yield pair

        start = time.perf_counter()
        with patch.object(conversion_topology, "_short_candidate_pairs", observe_candidates):
            converted = convert_board_units(board, Units("mm", 2))
        elapsed = time.perf_counter() - start
        self.assertEqual(len(converted.board.routing.routes), 1000)
        self.assertLessEqual(
            candidate_count,
            candidate_limit,
            f"1,000 routes generated {candidate_count} broad-phase pairs in {elapsed:.3f}s",
        )


if __name__ == "__main__":
    unittest.main()
