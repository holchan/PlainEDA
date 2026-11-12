"""Closed-ring topology guards for the optional Max editor."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Circle, Cubic, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.native.max.edit_session import open_session, save, write_session
from plaineda.native.max.topology import validate_edit
from tests.support import temporary_directory

LAYER = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
UNITS = Units("mm", 4)


def ring(identity, vertices, kind=Kind.SHAPE, owner=None):
    points = tuple(Point(D(str(x)), D(str(y))) for x, y in vertices)
    segments = tuple(
        Line(points[index], points[(index + 1) % len(points)]) for index in range(len(points))
    )
    return Entity(
        EntityId(identity),
        kind,
        LAYER,
        GeometryPath(segments, True),
        filled=kind is Kind.SHAPE,
        owner=owner,
    )


def artwork(*entities):
    return Artwork("artwork:topology", UNITS, tuple(entities))


def rotate_ring(entity):
    geometry = entity.geometry
    assert isinstance(geometry, GeometryPath)
    return replace(
        entity, geometry=GeometryPath(geometry.segments[1:] + geometry.segments[:1], True)
    )


def reverse_ring(entity):
    geometry = entity.geometry
    assert isinstance(geometry, GeometryPath)
    segments = tuple(Line(segment.end, segment.start) for segment in reversed(geometry.segments))
    return replace(entity, geometry=GeometryPath(segments, True))


class MaxTopologyGuardTests(unittest.TestCase):
    def setUp(self):
        self.square = ring("shape", ((0, 0), (10, 0), (10, 10), (0, 10)))
        self.baseline = artwork(self.square)

    def error_code(self, operation, code):
        with self.assertRaises(PlainEDAError) as caught:
            operation()
        self.assertEqual(caught.exception.diagnostic.code, code)

    def test_unchanged_and_cyclic_start_projection_are_accepted(self):
        candidate = artwork(rotate_ring(self.square))
        actual = validate_edit(self.baseline, candidate)
        self.assertEqual(actual.entities[0].geometry, self.square.geometry)

    def test_reversed_ring_is_refused_until_orientation_equivalence_is_proven(self):
        candidate = artwork(reverse_ring(self.square))
        self.error_code(lambda: validate_edit(self.baseline, candidate), "MAX_TOPOLOGY_CHANGED")

    def test_self_crossing_ring_is_rejected(self):
        crossed = ring("shape", ((0, 0), (10, 10), (0, 10), (10, 0)))
        self.error_code(
            lambda: validate_edit(self.baseline, artwork(crossed)),
            "MAX_TOPOLOGY_CHANGED",
        )

    def test_large_offset_ring_keeps_exact_decimal_orientation(self):
        origin = "1" + "0" * 30
        offset = "1" + "0" * 28 + "10"
        far_square = ring(
            "shape",
            (
                (origin, origin),
                (offset, origin),
                (offset, offset),
                (origin, offset),
            ),
        )
        accepted = validate_edit(self.baseline, artwork(far_square))
        self.assertEqual(accepted.entities[0].geometry, far_square.geometry)

    def test_near_contact_ring_is_unknown_within_two_grid_quanta(self):
        narrow_u = ring(
            "shape",
            (
                (0, 0),
                (10, 0),
                (10, 10),
                ("2.0001", 10),
                ("2.0001", "0.0001"),
                ("1.9999", "0.0001"),
                ("1.9999", 10),
                (0, 10),
            ),
        )
        self.error_code(
            lambda: validate_edit(self.baseline, artwork(narrow_u)),
            "MAX_TOPOLOGY_UNPROVEN",
        )

    def test_curved_edit_is_unknown_but_unchanged_curved_projection_is_preserved(self):
        base_points = (
            Point(D(0), D(0)),
            Point(D(10), D(0)),
            Point(D(10), D(10)),
            Point(D(0), D(10)),
        )
        curved_segments = (
            Cubic(base_points[0], Point(D(2), D(0)), Point(D(8), D(0)), base_points[1]),
            Line(base_points[1], base_points[2]),
            Line(base_points[2], base_points[3]),
            Line(base_points[3], base_points[0]),
        )
        curved = replace(self.square, geometry=GeometryPath(curved_segments, True))
        edited = replace(
            curved,
            geometry=GeometryPath(
                (
                    Cubic(base_points[0], Point(D(2), D(1)), Point(D(8), D(1)), base_points[1]),
                    *curved_segments[1:],
                ),
                True,
            ),
        )
        self.error_code(
            lambda: validate_edit(artwork(curved), artwork(edited)),
            "MAX_TOPOLOGY_UNPROVEN",
        )
        unchanged = validate_edit(artwork(curved), artwork(curved))
        self.assertEqual(unchanged.entities[0].geometry, curved.geometry)

    def test_circle_geometry_edit_is_unknown(self):
        circle = Entity(
            EntityId("circle"),
            Kind.CIRCLE,
            LAYER,
            Circle(Point(D(0), D(0)), D(5)),
        )
        edited = replace(circle, geometry=Circle(Point(D(1), D(0)), D(5)))
        self.error_code(
            lambda: validate_edit(artwork(circle), artwork(edited)),
            "MAX_TOPOLOGY_UNPROVEN",
        )

    def test_one_circle_can_be_added_when_no_area_topology_exists(self):
        circle = Entity(
            EntityId("new-circle"),
            Kind.CIRCLE,
            LAYER,
            Circle(Point(D(0), D(0)), D(5)),
        )
        self.assertEqual(validate_edit(artwork(), artwork(circle)).entities, (circle,))

    def test_circle_addition_with_existing_or_multiple_area_items_fails_closed(self):
        circle = Entity(
            EntityId("new-circle"),
            Kind.CIRCLE,
            LAYER,
            Circle(Point(D(30), D(0)), D(5)),
        )
        self.error_code(
            lambda: validate_edit(self.baseline, artwork(self.square, circle)),
            "MAX_TOPOLOGY_UNPROVEN",
        )
        first = replace(circle, id=EntityId("first-circle"))
        second = replace(circle, id=EntityId("second-circle"))
        self.error_code(
            lambda: validate_edit(artwork(), artwork(first, second)),
            "MAX_TOPOLOGY_UNPROVEN",
        )

    def test_void_requires_unchanged_owner_and_strict_containment(self):
        outer = ring("outer", ((0, 0), (20, 0), (20, 20), (0, 20)))
        other = ring("other", ((30, 0), (50, 0), (50, 20), (30, 20)))
        void = ring("void", ((4, 4), (8, 4), (8, 8), (4, 8)), Kind.VOID, outer)
        baseline = artwork(outer, other, void)

        moved = ring("void", ((5, 5), (9, 5), (9, 9), (5, 9)), Kind.VOID, outer)
        self.assertEqual(
            validate_edit(baseline, artwork(outer, other, moved)).entities[2].geometry,
            moved.geometry,
        )

        outside = ring("void", ((21, 5), (24, 5), (24, 8), (21, 8)), Kind.VOID, outer)
        self.error_code(
            lambda: validate_edit(baseline, artwork(outer, other, outside)),
            "MAX_TOPOLOGY_CHANGED",
        )

        reassigned = ring("void", ((4, 4), (8, 4), (8, 8), (4, 8)), Kind.VOID, other)
        self.error_code(
            lambda: validate_edit(baseline, artwork(outer, other, reassigned)),
            "MAX_TOPOLOGY_CHANGED",
        )

    def test_curved_void_owner_relation_fails_closed_when_void_changes(self):
        outer = replace(self.square, geometry=self.square.geometry)
        void = ring("void", ((2, 2), (3, 2), (3, 3), (2, 3)), Kind.VOID, outer)
        curved_owner = replace(
            outer,
            geometry=GeometryPath(
                (
                    Cubic(
                        Point(D(0), D(0)),
                        Point(D(2), D(-1)),
                        Point(D(8), D(-1)),
                        Point(D(10), D(0)),
                    ),
                    Line(Point(D(10), D(0)), Point(D(10), D(10))),
                    Line(Point(D(10), D(10)), Point(D(0), D(10))),
                    Line(Point(D(0), D(10)), Point(D(0), D(0))),
                ),
                True,
            ),
        )
        curved_void = replace(
            void,
            owner=curved_owner,
            geometry=ring(
                "void", ((3, 3), (4, 3), (4, 4), (3, 4)), Kind.VOID, curved_owner
            ).geometry,
        )
        baseline = artwork(curved_owner, curved_void)
        changed = replace(
            curved_void,
            geometry=ring(
                "void", ((4, 4), (5, 4), (5, 5), (4, 5)), Kind.VOID, curved_owner
            ).geometry,
        )
        self.error_code(
            lambda: validate_edit(baseline, artwork(curved_owner, changed)),
            "MAX_TOPOLOGY_UNPROVEN",
        )

    def test_save_rejects_crossing_before_source_publication(self):
        temporary = temporary_directory()
        root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        source = root / "artwork.toml"
        state = root / "state"
        session_file = root / "session.json"
        artwork_io.write(source, self.baseline)
        session = open_session(source)
        write_session(session_file, session)
        original = source.read_bytes()
        original_shape = session.baseline.entities[0]
        crossed = replace(
            original_shape,
            geometry=ring(
                "shape",
                ((0, 0), (10, 10), (0, 10), (10, 0)),
            ).geometry,
        )
        candidate = replace(session.baseline, entities=(crossed,))
        with self.assertRaises(PlainEDAError) as caught:
            save(session_file, candidate, state)
        self.assertEqual(caught.exception.diagnostic.code, "MAX_TOPOLOGY_CHANGED")
        self.assertEqual(source.read_bytes(), original)

    def test_save_commits_a_valid_linear_ring_edit_without_source_occurrence_ids(self):
        temporary = temporary_directory()
        root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        source = root / "artwork.toml"
        state = root / "state"
        session_file = root / "session.json"
        artwork_io.write(source, self.baseline)
        session = open_session(source)
        write_session(session_file, session)
        original_shape = session.baseline.entities[0]
        self.assertIsNone(original_shape.id)
        edited_geometry = ring(
            "runtime-witness",
            ((0, 0), (11, 0), (11, 10), (0, 10)),
        ).geometry
        candidate = replace(
            session.baseline,
            entities=(replace(original_shape, geometry=edited_geometry),),
        )

        saved = save(session_file, candidate, state)

        self.assertEqual(saved.baseline.entities[0].geometry, edited_geometry)
        self.assertEqual(artwork_io.read(source).entities[0].geometry, edited_geometry)


if __name__ == "__main__":
    unittest.main()
