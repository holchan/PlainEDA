"""Scoped Max replacement uses visible geometry and explicit local relationships."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Circle, Entity, Kind, Point
from plaineda.native.max.reconcile import reconcile


class MaxReconciliationTests(unittest.TestCase):
    def fixture(self):
        source = Entity(
            EntityId("art:original"),
            Kind.CIRCLE,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            Circle(Point(D("1.1234567890123456789"), D(2)), D("3.1234567890123456789")),
            D("0.1234567890123456789"),
        )
        projection = {"type": "circle", "center": [D("1.1234568"), 2], "radius": D("3.1234568")}
        row = {
            "handle": 10,
            "key": "circle",
            "properties": {"comment": "kept"},
            "current": projection,
            "metadata": {
                "kind": "CIRCLE",
                "layer": source.layer,
                "width": str(source.width),
                "filled": False,
                "net": "",
                "parent": 0,
                "segment_widths": [],
            },
        }
        header = '{"id":"artwork:test","unit":"mm","accuracy":4}'
        return source, row, header

    def request(self, rows, header):
        return table(freeze({"schema": "plaineda/max-witness/2", "nodes": rows, "header": header}))

    def test_export_consumes_the_visible_geometry_even_without_an_edit(self):
        source, row, header = self.fixture()
        actual = reconcile(self.request([row], header)).entities[0]
        self.assertEqual(actual.geometry.radius, D("3.1235"))
        self.assertNotEqual(actual.geometry, source.geometry)
        self.assertEqual(actual.id.value, "circle")
        self.assertEqual(actual.properties.get("comment"), "kept")

    def test_geometry_is_snapped_but_owner_width_is_preserved_exactly(self):
        _, row, header = self.fixture()
        row["current"] = row["current"] | {"radius": D("4.25000001")}
        row["metadata"] = row["metadata"] | {"width": "0.23000000417232513"}
        actual = reconcile(self.request([row], header)).entities[0]
        self.assertEqual(actual.geometry.radius, D("4.2500"))
        self.assertEqual(actual.width, D("0.23000000417232513"))

    def test_original_source_and_baseline_cannot_participate_in_replacement(self):
        _, row, header = self.fixture()
        for field in ("source", "baseline", "owner"):
            with self.subTest(field=field), self.assertRaises(PlainEDAError):
                reconcile(self.request([row | {field: "stale"}], header))

    def test_explicit_names_define_keys_without_original_or_copy_matching(self):
        _, row, header = self.fixture()
        copy = row | {"handle": 11, "key": "second-circle"}
        first = reconcile(self.request([row, copy], header))
        second = reconcile(self.request([copy, row], header))
        self.assertEqual(set(first.entities), set(second.entities))
        self.assertEqual(first.entities[0].id.value, "circle")
        self.assertEqual(first.entities[1].id.value, "second-circle")
        self.assertEqual(first, reconcile(self.request([row, copy], header)))
        with self.assertRaisesRegex(PlainEDAError, "Rename"):
            reconcile(self.request([row, row | {"handle": 11}], header))

    def test_void_parent_is_an_explicit_handle_inside_the_exported_scope(self):
        _, row, header = self.fixture()
        void = row | {
            "key": "cutout",
            "handle": 11,
            "metadata": row["metadata"] | {"kind": "VOID", "parent": 10},
        }
        result = reconcile(self.request([void, row], header))
        self.assertEqual(result.entities[0].parent, "")
        self.assertIs(result.entities[0].owner, result.entities[1])
        with self.assertRaisesRegex(PlainEDAError, "parent present"):
            reconcile(self.request([void], header))

    def test_invalid_metadata_and_duplicate_handles_are_rejected(self):
        _, row, header = self.fixture()
        for metadata in (
            row["metadata"] | {"kind": "UNKNOWN"},
            row["metadata"] | {"width": "NaN"},
            row["metadata"] | {"width": -1},
            row["metadata"] | {"filled": "false"},
        ):
            with self.subTest(metadata=metadata), self.assertRaises(PlainEDAError):
                reconcile(self.request([row | {"metadata": metadata}], header))
        with self.assertRaises(PlainEDAError):
            reconcile(self.request([row, row], header))

    def test_unknown_protocol_fields_and_version_are_rejected(self):
        _, row, header = self.fixture()
        request = self.request([row], header)
        for changed in (request.with_field("schema", "unknown"), request.with_field("extra", True)):
            with self.assertRaises(PlainEDAError):
                reconcile(changed)
