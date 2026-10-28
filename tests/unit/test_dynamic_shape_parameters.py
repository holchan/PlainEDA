"""Dynamic settings preserve dormant values and independently reject changed state."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.values import Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.parameters import Settings
from plaineda.footprint.shape_parameters import (
    DynamicShapes,
    Hatch,
    ShapeConnection,
    Shapes,
    ThermalWidth,
)
from plaineda.native.allegro import dynamic_shape_parameters as native
from plaineda.native.allegro.observation import Fields, read


class DynamicShapeTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.observed = read(ROOT / "tests/fixtures/native/shape-parameters-blank.sexp")

    def change(self, **changes):
        original = dict(dict(self.observed.parameters)["shapeDynamic"].entries)
        return replace(
            self.observed,
            parameters=tuple(
                (
                    key,
                    Fields(tuple(sorted({**original, **changes}.items())))
                    if key == "shapeDynamic"
                    else value,
                )
                for key, value in self.observed.parameters
            ),
        )

    def test_complete_live_surface_has_one_readable_owner_and_preserves_dormant_values(self):
        live = native.read(self.observed, self.units)
        self.assertEqual(live.hatch.origin, Point(D(0), D(0)))
        self.assertEqual(live.hatch.line_angle_2, 90)
        self.assertEqual(live.pins.clearance, "DRC")
        self.assertEqual(live.pins.maximum_connections, 4)
        self.assertFalse(live.thermal_width.use_fixed_width)
        self.assertEqual(live.thermal_width.fixed_width, 0)
        settings = Settings(shapes=Shapes(dynamic=live))
        self.assertEqual(Settings.read(settings.document()), settings)
        source = dumps(settings.document())
        self.assertIn("[shapes.dynamic.pins]", source)
        self.assertIn('clearance = "DRC"', source)
        self.assertNotIn("ClearanceOther", source)
        self.assertNotIn("xHatch", source)
        native.verify(live, self.observed, self.units)

    def test_sparse_false_zero_and_angle_units_are_distinct_from_absence(self):
        requested = DynamicShapes(
            combine_pin_voids_distance=D(0),
            delete_isolated_shapes=False,
            hatch=Hatch(line_angle_1=D("10.123"), origin=Point(D(1), D(-2))),
            pins=ShapeConnection(clearance="DRC", extra_clearance=D(0)),
            thermal_width=ThermalWidth(use_fixed_width=False, fixed_width=D(0), extra_width=D(2)),
        )
        self.assertEqual(
            Settings.read(Settings(shapes=Shapes(dynamic=requested)).document()).shapes.dynamic,
            requested,
        )
        code = "\n".join(native.plan(requested, Units("mil", 0)))
        self.assertIn("pedaParameter->inlinePinVoid = 0.0", code)
        self.assertIn("pedaParameter->deleteIsolatedShapes = nil", code)
        self.assertIn("pedaParameter->xHatchLineAngle1 = 10.123", code)
        self.assertIn("pedaParameter->pinClearanceOther = nil", code)
        self.assertNotIn("pedaParameter->minAperture =", code)
        self.assertEqual(native.plan(None, self.units), [])

    def test_invalid_relationships_unknown_fields_and_bool_numbers_are_refused(self):
        for constructor in (
            lambda: Hatch(border_width=D(1), line_width_1=D(2)),
            lambda: ShapeConnection(thermal="ORTHOGONAL", maximum_connections=5),
            lambda: ShapeConnection(minimum_connections=4, maximum_connections=3),
        ):
            with self.assertRaises(PlainEDAError):
                constructor()
        for bad in (
            {"unknown": 1},
            {"pins": {"best_fit": 0}},
            {"pins": {"maximum_connections": True}},
            {"hatch": {"origin": {"x": 0}}},
            {"minimum_aperture": 0},
            {"smd": {"thermal": "NONE", "maximum_connections": 8}},
        ):
            document = (
                Settings()
                .document()
                .with_field("shapes", Table((("dynamic", table(freeze(bad))),)))
            )
            with self.subTest(bad=bad), self.assertRaises(PlainEDAError):
                Settings.read(document)

    def test_unclassified_missing_or_invalid_native_fields_fail_closed(self):
        for changes in (
            {"unknown": True},
            {"xHatchOrigin": (D(0),)},
            {"pinMaxTherms": D("4.0")},
            {"pinBestFit": False},
            {"minAperture": D("0.0002")},
            {"pinMinTherms": 5},
            {"xHatchLineWidth1": D("0.128")},
            {"lineOversize": D("0.00001")},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                native.read(self.change(**changes), self.units)
        with self.assertRaises(PlainEDAError):
            native.read(replace(self.observed, parameters=()), self.units)

    def test_changed_persisted_settings_fail_independent_judgment(self):
        expected = native.read(self.observed, self.units)
        for changes in (
            {"pinBestFit": True},
            {"pinOversize": D("0.0001")},
            {"xHatchLineAngle1": D("0.001")},
            {"thermalWidthFixed": D("0.0001")},
            {"voidSuppressedPads": True},
            {"deleteIsolatedShapes": True},
            {"pinMinTherms": 1},
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(PlainEDAError, "control differs"),
            ):
                native.verify(expected, self.change(**changes), self.units)

    def test_known_ignored_controls_fail_preflight_and_native_grid_is_not_rounded(self):
        for value in (
            DynamicShapes(fill_style="XHATCH"),
            DynamicShapes(thermal_width=ThermalWidth(use_fixed_width=False, fixed_width=D(1))),
            DynamicShapes(hatch=Hatch(line_angle_1=D("10.1234"))),
            DynamicShapes(minimum_aperture=D("0.0002")),
            DynamicShapes(line_extra_clearance=D("0.00001")),
        ):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                native.plan(value, self.units)


if __name__ == "__main__":
    unittest.main()
