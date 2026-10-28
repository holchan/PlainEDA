"""Editing grids retain their patterns and reject inconsistent or lossy state."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.values import Units
from plaineda.footprint.grids import Grid, Grids, LayerGrid
from plaineda.footprint.parameters import Settings
from plaineda.native.allegro import grids
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.skill import parse


class GridTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        records = parse((ROOT / "tests/fixtures/native/grids.sexp").read_text(encoding="utf-8"))
        self.observed = Observation(
            "design", ("SYMBOL", "PACKAGE"), (), (), (), (("grids", records),)
        )
        self.bounds = table(freeze({"min_x": -1, "min_y": -1, "max_x": 1, "max_y": 1}))

    def change(self, target, **changes):
        rows = []
        for label, raw in dict(self.observed.inventory)["grids"]:
            fields = dict(zip(raw[1::2], raw[2::2], strict=True))
            if label == target:
                fields.update(changes)
            rows.append((label, (None, *(item for pair in fields.items() for item in pair))))
        return replace(self.observed, inventory=(("grids", tuple(rows)),))

    def test_simple_spacing_is_scalar_and_patterns_keep_order(self):
        live = grids.read(self.observed, self.units)
        self.assertEqual(live.non_etch.origin_x, D("-0.0789"))
        self.assertEqual(live.non_etch.document().require("x_spacing"), D("0.0123"))
        self.assertEqual(live.layers[0].grid.x_spacing, (D("0.0234"), D("0.0345")))
        self.assertEqual(Settings.read(Settings(grids=live).document()).grids, live)
        grids.verify(live, self.observed, self.units)
        self.assertNotIn("major", str(live.document()))

    def test_sparse_zero_origin_is_an_explicit_request(self):
        source = Grids(
            Grid(origin_x=D(0)),
            (LayerGrid("ETCH/TOP", Grid(y_spacing=(D("0.0234"), D("0.0345")))),),
        )
        self.assertEqual(Settings.read(Settings(grids=source).document()).grids, source)
        self.assertEqual(source.document().require("non_etch"), Table((("origin_x", D(0)),)))
        with self.assertRaises(PlainEDAError):
            grids.verify(source, self.observed, self.units)
        grids.verify(source, self.change("non-etch", xOrigin=D(0)), self.units)

    def test_non_etch_only_and_empty_settings_do_not_require_a_layer_list(self):
        for source in (Grids(), Grids(Grid(x_spacing=(D("0.1"),))), Grids(Grid(origin_x=D(0)))):
            with self.subTest(source=source):
                self.assertEqual(Settings.read(Settings(grids=source).document()).grids, source)

    def test_invalid_source_shapes_and_unknown_fields_are_refused(self):
        for value in (
            {"non_etch": {"x_spacing": [D("0.1"), D("0.2")]}},
            {"non_etch": {"x_spacing": 0}},
            {"non_etch": {"x_spacing": -1}},
            {"non_etch": {"origin_x": True}},
            {"layers": [{"layer": "ETCH/TOP", "x_spacing": []}]},
            {"layers": [{"layer": "ETCH/TOP", "y_spacing": [True]}]},
            {"layers": [{"layer": "ETCH/TOP"}, {"layer": "ETCH/top"}]},
            {"layers": [{"layer": "PIN/SOLDERMASK_TOP"}]},
            {"non_etch": {"x_major": 1}},
        ):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                Settings.read(Settings().document().with_field("grids", table(freeze(value))))

    def test_context_requires_known_layers_representable_values_and_valid_origins(self):
        for source, code in (
            (Grids(layers=(LayerGrid("ETCH/MISSING", Grid()),)), "GRID_LAYER_MISSING"),
            (Grids(Grid(origin_x=D("1.0001"))), "GRID_ORIGIN_OUTSIDE_EXTENTS"),
            (Grids(Grid(x_spacing=(D("0.00001"),))), "GRID_QUANTUM_INVALID"),
        ):
            with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                source.validate_context(self.units, self.bounds, ("ETCH/TOP", "ETCH/BOTTOM"))
            self.assertEqual(caught.exception.diagnostic.code, code)
        # Zero is permitted even when the drawing extents do not contain it.
        positive = table(freeze({"min_x": 1, "min_y": 1, "max_x": 2, "max_y": 2}))
        Grids(Grid(D(0), D(0))).validate_context(self.units, positive, ())

    def test_reader_refuses_unknown_readonly_or_inconsistent_grid_records(self):
        for changes in (
            {"unknown": 1},
            {"readOnly": True},
            {"name": "OTHER"},
            {"xMajor": D("0.0578")},
            {"xOrigin": D("0.07891")},
            {"xGrids": D("0.0234")},
            {"yGrids": ()},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                grids.read(self.change("TOP", **changes), self.units)
        with self.assertRaises(PlainEDAError):
            grids.read(replace(self.observed, inventory=()), self.units)

    def test_independent_judgment_detects_pattern_order_and_origin_edits(self):
        expected = grids.read(self.observed, self.units)
        for changes, field in (
            ({"xGrids": (D("0.0345"), D("0.0234"))}, "x_spacing"),
            ({"xOrigin": D("-0.0788")}, "origin_x"),
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError) as caught:
                grids.verify(expected, self.change("TOP", **changes), self.units)
            self.assertEqual(caught.exception.diagnostic.location, "ETCH/TOP." + field)
        grids.verify(Grids(Grid(origin_y=D("0.089"))), self.change("TOP", xOrigin=D(0)), self.units)


if __name__ == "__main__":
    unittest.main()
