"""Shape controls preserve mode semantics, explicit zero and one shared hatch owner."""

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
from plaineda.footprint.parameters import Settings
from plaineda.footprint.shape_parameters import Shapes, StaticShapes
from plaineda.native.allegro import shape_parameters
from plaineda.native.allegro.observation import Fields, read


class ShapeParameterTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.observed = read(ROOT / "tests/fixtures/native/shape-parameters-blank.sexp")

    def change(self, name, **changes):
        original = dict(dict(self.observed.parameters)[name].entries)
        return replace(
            self.observed,
            parameters=tuple(
                (
                    key,
                    Fields(tuple(sorted({**original, **changes}.items())))
                    if key == name
                    else value,
                )
                for key, value in self.observed.parameters
            ),
        )

    def test_native_clearance_markers_decode_to_modes_without_duplicate_values(self):
        live = shape_parameters.read(self.observed, self.units)
        self.assertEqual(live.partial_hatch_fill, "OFF")
        self.assertEqual(live.static.minimum_aperture, D("0.1016"))
        self.assertEqual(live.static.suppress_below_length, D("0.635"))
        self.assertEqual(live.static.pin_clearance, "THERMAL_ANTIPAD")
        self.assertIsNone(live.static.pin_default_clearance)
        self.assertEqual(live.static.line_clearance, "DRC")
        self.assertIsNone(live.static.line_default_clearance)
        self.assertEqual(live.static.thermal_width, 0)
        self.assertFalse(live.static.combine_pin_voids)
        self.assertEqual(Settings.read(Settings(shapes=live).document()).shapes, live)
        source = dumps(Settings(shapes=live).document())
        self.assertNotIn("-0.0003", source)
        self.assertNotIn("pin_default_clearance", source)
        self.assertIn("thermal_width = 0", source)
        shape_parameters.verify(live, self.observed, self.units)

    def test_default_mode_requires_a_value_and_other_modes_have_no_amount(self):
        default = self.change("shapeStatic", pinClearanceType="Default", pinDefault=D("0.125"))
        live = shape_parameters.read(default, self.units)
        self.assertEqual(live.static.pin_clearance, "DEFAULT")
        self.assertEqual(live.static.pin_default_clearance, D("0.125"))
        for mode, value in (("DEFAULT", None), ("DRC", D(1)), (None, D(1)), ("DEFAULT", D(-1))):
            with self.subTest(mode=mode), self.assertRaises(PlainEDAError):
                StaticShapes(pin_clearance=mode, pin_default_clearance=value)
        for changes in (
            {"pinDefault": D("-0.0002")},
            {"pinClearanceType": "Default", "pinDefault": D(-1)},
            {"pinClearanceType": "None", "pinDefault": D("-0.0002")},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                shape_parameters.read(self.change("shapeStatic", **changes), self.units)

    def test_missing_unknown_and_off_grid_native_state_is_refused(self):
        for changes in (
            {"newField": 3},
            {"allowSplit": "Maybe"},
            {"inlinePinVoid": 1},
            {"thermalMax": True},
            {"thermalMax": 9},
            {"minAperture": D("0.0002")},
            {"areaSuppress": D("0.63501")},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                shape_parameters.read(self.change("shapeStatic", **changes), self.units)
        with self.assertRaises(PlainEDAError):
            shape_parameters.read(replace(self.observed, parameters=()), self.units)
        with self.assertRaisesRegex(PlainEDAError, "between shape families"):
            shape_parameters.read(self.change("shapeDynamic", xHatchFillPartial="High"), self.units)

    def test_sparse_source_preserves_explicit_zero_and_false_and_rejects_unknown_fields(self):
        requested = Shapes(static=StaticShapes(thermal_width=D(0), combine_pin_voids=False))
        document = Settings(shapes=requested).document()
        self.assertEqual(Settings.read(document).shapes, requested)
        integral = (
            Settings()
            .document()
            .with_field("shapes", Table((("static", Table((("thermal_connections", D("4.0")),))),)))
        )
        self.assertEqual(Settings.read(integral).shapes.static.thermal_connections, 4)
        self.assertEqual(shape_parameters.plan(None, self.units), [])
        code = "\n".join(shape_parameters.plan(requested, self.units))
        self.assertIn("pedaParameter->thermalWidth = 0", code)
        self.assertIn("pedaParameter->inlinePinVoid = nil", code)
        self.assertNotIn("pedaParameter->minAperture", code)
        for static in (
            {"guess": 1},
            {"thermal_width": -1},
            {"combine_pin_voids": 0},
            {"thermal_connections": True},
            {"pin_default_clearance": 1},
        ):
            bad = (
                Settings()
                .document()
                .with_field("shapes", Table((("static", table(freeze(static))),)))
            )
            with self.subTest(static=static), self.assertRaises(PlainEDAError):
                Settings.read(bad)

    def test_unwritable_requested_state_fails_before_native_execution(self):
        for static in (
            StaticShapes(minimum_aperture=D("0.0002")),
            StaticShapes(minimum_aperture=D("0.00031")),
            StaticShapes(snap_hatch_voids=True),
        ):
            with self.subTest(static=static), self.assertRaises(PlainEDAError):
                shape_parameters.plan(Shapes(static=static), self.units)
        # Shared partial fill has one owner and uses the working dynamic setter.
        code = "\n".join(shape_parameters.plan(Shapes("HIGH"), self.units))
        self.assertIn('axlGetParam "shapeDynamic"', code)
        self.assertNotIn('axlGetParam "shapeStatic"', code)

    def test_changed_persisted_semantics_fail_independent_judgment(self):
        expected = shape_parameters.read(self.observed, self.units)
        for changes in (
            {"thermalWidth": D("0.0001")},
            {"inlinePinVoid": True},
            {"thermalMax": 3},
            {"allowSplit": "No"},
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(PlainEDAError, "control differs"),
            ):
                shape_parameters.verify(expected, self.change("shapeStatic", **changes), self.units)


if __name__ == "__main__":
    unittest.main()
