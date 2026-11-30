"""Exact curve carriers require a certified proxy and never supersede native edits."""

import sys
import unittest
from dataclasses import replace
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_UP, localcontext
from decimal import Decimal as D
from pathlib import Path as FilePath

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, sequence, table
from plaineda.core.geometry import minimum_rotation_index
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Cubic,
    Entity,
    Kind,
    Line,
    Path,
    Point,
    area_geometry_data,
    compile_curve,
    geometry_data,
)
from plaineda.native.allegro import curves
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.artwork_plan import plan as artwork_plan
from plaineda.native.allegro.observation import Observation


def legacy_curve_carrier(entities, units, tolerance=None):
    records = []
    retraces = False
    for entity in entities:
        lowered = curves.lower(entity, units, tolerance)
        if lowered is entity:
            continue
        cubic = isinstance(entity.geometry, Path) and any(
            isinstance(segment, Cubic) for segment in entity.geometry.segments
        )
        retraces = retraces or not cubic
        records.append(
            Table(
                tuple(
                    sorted(
                        {
                            "id": entity.id.value,
                            "source": geometry_data(entity.geometry),
                            "proxy": geometry_data(lowered.geometry),
                            "tolerance": (tolerance if tolerance is not None else units.quantum * 4)
                            if cubic
                            else D(0),
                        }.items()
                    )
                )
            )
        )
    return Table(
        tuple(
            sorted(
                {
                    "schema": f"plaineda/native-exact-curves/{2 if retraces else 1}",
                    "unit": units.name,
                    "accuracy": units.accuracy,
                    "records": tuple(records),
                }.items()
            )
        )
    )


class NativeCurveTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.source = Entity(
            EntityId("art:freeform"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Path(
                (
                    Cubic(
                        Point(D(0), D(0)), Point(D(1), D(3)), Point(D(2), D(-2)), Point(D(3), D(0))
                    ),
                )
            ),
        )
        self.data = legacy_curve_carrier((self.source,), self.units)

    def observation(self, data):
        return Observation(
            "root", ("SYMBOL", "PACKAGE"), (), (), (), (("exact_curves", canonical_json(data)),)
        )

    def test_minimum_rotation_index_handles_equal_prefixes_and_periodic_keys(self):
        cases = (
            (("z", "z", "a", "z", "z", "a"), 2),
            (("b", "a", "b", "a"), 1),
            (("x", "x", "x"), 0),
        )
        for keys, expected in cases:
            with self.subTest(keys=keys):
                self.assertEqual(minimum_rotation_index(keys), expected)

    def test_area_rotation_preserves_distinct_cubic_controls(self):
        a, b, c, d = Point(D(0), D(0)), Point(D(4), D(0)), Point(D(5), D(4)), Point(D(0), D(5))
        path = Path(
            (
                Cubic(a, Point(D(1), D(2)), Point(D(3), D(3)), b),
                Line(b, c),
                Line(c, d),
                Line(d, a),
            ),
            True,
        )
        rotated = Path(path.segments[2:] + path.segments[:2], True)
        backward = Path(
            tuple(
                Cubic(segment.end, segment.control2, segment.control1, segment.start)
                if isinstance(segment, Cubic)
                else Line(segment.end, segment.start)
                for segment in reversed(path.segments)
            ),
            True,
        )
        self.assertEqual(area_geometry_data(path), area_geometry_data(rotated))
        self.assertEqual(area_geometry_data(path), area_geometry_data(backward))

    def test_exact_source_survives_only_its_live_certified_proxy(self):
        data = curves.read(self.observation(self.data), self.units)
        proxy = curves.lower(self.source, self.units).geometry
        self.assertEqual(curves.restore(self.source.id.value, proxy, data), self.source.geometry)
        changed = Path((Line(Point(D(0), D(0)), Point(D(3), D(0))),))
        self.assertEqual(curves.restore(self.source.id.value, changed, data), changed)

    def test_single_arc_line_is_known_to_need_legacy_identity(self):
        arc = Entity(
            EntityId("source:arc-line"),
            Kind.LINE,
            self.source.layer,
            Path(
                (
                    # This authored path is one native arc and is otherwise
                    # indistinguishable from the Arc semantic kind.
                    Arc(Point(D(1), D(0)), Point(D(0), D(1)), Point(D(0), D(0))),
                )
            ),
        )
        self.assertTrue(curves.requires_carrier(arc, self.units))
        self.assertEqual(curves.lower(arc, self.units), arc)

    def test_variable_width_cubic_assigns_each_proxy_edge_its_authored_width(self):
        cubic = Cubic(
            Point(D(0), D(0)),
            Point(D(1), D(3)),
            Point(D(2), D(-2)),
            Point(D(3), D(0)),
        )
        authored = Path((cubic, Line(cubic.end, Point(D(4), D(0)))))
        source = Entity(
            EntityId("art:variable-cubic"),
            Kind.LINE,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            authored,
            D("0.2"),
            segment_widths=(D("0.2"), D("0.4")),
        )
        tolerance = D("0.01")
        lowered = curves.lower(source, self.units, tolerance)
        if not isinstance(lowered.geometry, Path):
            self.fail("Lowered cubic path did not remain a path.")
        proxy = compile_curve(cubic, tolerance, self.units.quantum)

        self.assertEqual(lowered.geometry.segments[: len(proxy)], proxy)
        self.assertEqual(lowered.segment_widths[: len(proxy)], (D("0.2"),) * len(proxy))
        self.assertEqual(lowered.geometry.segments[len(proxy)], authored.segments[1])
        self.assertEqual(lowered.segment_widths[len(proxy) :], (D("0.4"),))
        self.assertEqual(lowered.width, D("0.2"))

        calls = [
            line
            for line in path_program(
                lowered.geometry, lowered.width, self.units, lowered.segment_widths
            )
            if "axlPathLine" in line
        ]
        self.assertEqual(len(calls), len(lowered.segment_widths))
        self.assertTrue(all("axlPathLine pedaPath 0.2 " in call for call in calls[: len(proxy)]))
        self.assertIn("axlPathLine pedaPath 0.4 ", calls[-1])

    def test_artwork_builder_uses_the_certified_rounding_independent_curve_projection(self):
        units = Units("mm", 1)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        cubic = Cubic(
            Point(D("0.04"), D("0.04")),
            Point(D("0.14"), D("0.14")),
            Point(D("0.24"), D("0.24")),
            Point(D("0.34"), D("0.34")),
        )
        authored = Artwork(
            layer,
            units,
            (Entity(EntityId("art:rounding"), Kind.LINE, layer, Path((cubic,))),),
            layer,
        )
        plans = []
        for rounding in (ROUND_HALF_EVEN, ROUND_UP, ROUND_DOWN):
            with localcontext() as context:
                context.rounding = rounding
                plans.append(
                    artwork_plan(
                        ((FilePath("artwork.toml"), authored),),
                        units,
                        D("0.08"),
                    )
                )

        native_lines = [[line for line in plan if "axlPathLine" in line] for plan in plans]
        self.assertEqual(native_lines[0], native_lines[1])
        self.assertEqual(native_lines[0], native_lines[2])
        native_lines = native_lines[0]
        self.assertEqual(len(native_lines), 1)
        self.assertIn("axlPathLine pedaPath", native_lines[0])

    def test_unproven_proxy_invalid_budget_duplicate_and_wrong_grid_fail(self):
        row = table(sequence(self.data.require("records"))[0])
        straight = geometry_data(Path((Line(Point(D(0), D(0)), Point(D(3), D(0))),)))
        for invalid in (
            self.data.with_field("accuracy", 3),
            self.data.with_field("records", (row.with_field("proxy", straight),)),
            self.data.with_field("records", (row.with_field("tolerance", D(0)),)),
            self.data.with_field("records", (row.with_field("id", "native handle"),)),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                curves.read(self.observation(invalid), self.units)
        with self.assertRaises(PlainEDAError):
            curves.read(self.observation(self.data.with_field("records", (row, row))), self.units)

    def test_area_witness_accepts_ring_serialization_without_accepting_edits(self):
        source = replace(
            self.source,
            kind=Kind.SHAPE,
            geometry=Path(
                self.source.geometry.segments + (Line(Point(D(3), D(0)), Point(D(0), D(0))),), True
            ),
        )
        data = legacy_curve_carrier((source,), self.units)
        proxy = curves.lower(source, self.units).geometry
        rotated = Path(proxy.segments[3:] + proxy.segments[:3], True)
        backward = Path(tuple(Line(s.end, s.start) for s in reversed(proxy.segments)), True)
        self.assertEqual(area_geometry_data(proxy), area_geometry_data(backward))
        self.assertEqual(curves.restore(source.id.value, rotated, data), source.geometry)
        self.assertEqual(curves.restore(source.id.value, backward, data), source.geometry)

    def test_terminal_retrace_preserves_source_only_for_the_unchanged_zero_error_proxy(self):
        start, corner, end = Point(D(0), D(0)), Point(D(10), D(0)), Point(D(10), D(5))
        turn, terminal = Point(D(5), D(5)), Point(D(6), D(5))
        source = replace(
            self.source,
            geometry=Path(
                (Line(start, corner), Line(corner, end), Line(end, turn), Line(turn, terminal))
            ),
        )
        proxy = curves.lower(source, self.units)
        self.assertEqual(proxy.geometry, Path(source.geometry.segments[:-1]))
        carrier = legacy_curve_carrier((source,), self.units)
        row = table(sequence(carrier.require("records"))[0])
        self.assertEqual(row.require("tolerance"), D(0))
        data = curves.read(self.observation(carrier), self.units)
        self.assertEqual(curves.restore(source.id.value, proxy.geometry, data), source.geometry)
        edited = Path(proxy.geometry.segments[:-1] + (Line(end, Point(D(4), D(5))),))
        self.assertEqual(curves.restore(source.id.value, edited, data), edited)
        for invalid in (
            carrier.with_field("schema", "plaineda/native-exact-curves/1"),
            carrier.with_field("records", (row.with_field("tolerance", D("0.01")),)),
            carrier.with_field("records", (row.with_field("proxy", geometry_data(edited)),)),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                curves.read(self.observation(invalid), self.units)
        for point in (Point(D(4), D(5)), Point(D(11), D(5)), Point(D(6), D("5.001"))):
            unprojected = replace(
                source, geometry=Path(source.geometry.segments[:-1] + (Line(turn, point),))
            )
            self.assertIs(curves.lower(unprojected, self.units), unprojected)
        unprojected = replace(source, kind=Kind.CLINE, layer="ETCH/TOP", net="GND")
        self.assertIs(curves.lower(unprojected, self.units), unprojected)
