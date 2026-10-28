"""Per-segment strokes stay explicit through text source and host edits."""

import json
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import (
    Artwork,
    Entity,
    Kind,
    Line,
    Path,
    Point,
    entity_data,
    entity_from_data,
    geometry_data,
)
from plaineda.footprint.artwork_io import read, source_data, write
from plaineda.native.allegro.artwork_plan import plan
from plaineda.native.allegro.source_comparator import artwork as compare
from plaineda.native.max.reconcile import reconcile
from tests.support import temporary_directory


class SegmentWidthTests(unittest.TestCase):
    def setUp(self):
        self.entity = Entity(
            EntityId("entity:strokes"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Path(
                (
                    Line(Point(D(0), D(0)), Point(D(2), D(0))),
                    Line(Point(D(2), D(0)), Point(D(2), D(3))),
                )
            ),
            D("0.2"),
            segment_widths=(D("0.2"), D(0)),
        )
        self.document = Artwork(
            self.entity.layer, Units("mm", 4), (self.entity,), self.entity.layer
        )

    def test_readable_state_and_native_plan_preserve_zero_stroke(self):
        self.assertEqual(entity_from_data(entity_data(self.entity)), self.entity)
        with temporary_directory() as directory:
            path = FilePath(directory) / "strokes.toml"
            write(path, self.document)
            self.assertEqual(
                source_data(read(path)), source_data(self.document)
            )
        native = "\n".join(plan(((FilePath("strokes.toml"), self.document),), self.document.units))
        self.assertIn("axlPathLine pedaPath 0.2", native)
        self.assertIn("axlPathLine pedaPath 0.0", native)
        with self.assertRaises(PlainEDAError):
            compare(
                self.document,
                replace(
                    self.document,
                    entities=(replace(self.entity, segment_widths=(D("0.2"), D("0.1"))),),
                ),
            )

    def test_uniform_strokes_are_compact_and_invalid_ownership_is_rejected(self):
        compact = replace(self.entity, segment_widths=(D("0.3"), D("0.3")))
        self.assertEqual(compact.width, D("0.3"))
        self.assertEqual(compact.segment_widths, ())
        self.assertIsNone(entity_data(compact).get("segment_widths"))
        for widths in ((D("0.2"),), (D("0.2"), D(-1)), (D("0.3"), D(0))):
            with self.subTest(widths=widths), self.assertRaises(PlainEDAError):
                replace(self.entity, segment_widths=widths)

    def test_max_noop_preserves_strokes_and_explicit_whole_width_edit_replaces_them(self):
        geometry = json.loads(canonical_json(geometry_data(self.entity.geometry)), parse_float=D)
        row = {
            "handle": 1,
            "key": self.entity.id.value,
            "properties": self.entity.properties,
            "current": geometry,
            "metadata": {
                "kind": "LINE",
                "layer": self.entity.layer,
                "width": "0.2",
                "filled": False,
                "net": "",
                "parent": 0,
                "segment_widths": ["0.2", "0"],
            },
        }

        def request():
            return table(
                freeze(
                    {
                        "schema": "plaineda/max-witness/2",
                        "header": '{"id":"artwork:strokes","unit":"mm","accuracy":4}',
                        "nodes": [row],
                    }
                )
            )

        self.assertEqual(reconcile(request()).entities, (self.entity,))
        row["metadata"] = row["metadata"] | {"segment_widths": ["0.20000001", "0.30000001"]}
        edited = reconcile(request()).entities[0]
        self.assertEqual(edited.segment_widths, (D("0.20000001"), D("0.30000001")))
        row["metadata"] = row["metadata"] | {"segment_widths": ["0.2", "0"]}
        self.assertEqual(reconcile(request()).entities, (self.entity,))
        row["metadata"] = row["metadata"] | {"width": "0.5", "segment_widths": []}
        edited = reconcile(request()).entities[0]
        self.assertEqual((edited.width, edited.segment_widths), (D("0.5"), ()))
