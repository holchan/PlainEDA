"""Parameter controls use live typed values and preserve unlimited semantics."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import Units
from plaineda.footprint.parameters import Display, Settings, Smoothing
from plaineda.native.allegro import settings
from plaineda.native.allegro.observation import Fields, read


class ParameterSettingsTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.observed = read(ROOT / "tests/fixtures/native/editing-controls.sexp")
        self.expected = Settings(
            Display("PACKAGE GEOMETRY/SILKSCREEN_TOP", "ETCH/BOTTOM"),
            Smoothing("ARC", "ALL", 7, D("1.25"), True),
        )

    def change(self, name, fields):
        return replace(
            self.observed,
            parameters=tuple(
                (key, Fields(tuple(sorted(fields.items()))) if key == name else value)
                for key, value in self.observed.parameters
            ),
        )

    def test_live_controls_serialize_to_the_shared_parameter_model(self):
        live = settings.read(self.observed, self.units)
        self.assertEqual(live, self.expected)
        self.assertEqual(Settings.read(live.document()), live)
        settings.verify(self.expected, self.observed, self.units)
        fields = dict(dict(self.observed.parameters)["customSmooth"].entries)
        fields["minPadEntryLength"] = D(-1)
        unlimited = settings.read(self.change("customSmooth", fields), self.units)
        self.assertIsNone(unlimited.smoothing.minimum_pad_entry_length)
        self.assertIsNone(unlimited.smoothing.document().get("minimum_pad_entry_length"))

    def test_partial_source_resolves_declared_defaults_without_requesting_other_families(self):
        document = Settings().document().with_field("smoothing", Table((("corner", "ARC"),)))
        resolved = Settings.read(document)
        self.assertEqual(resolved, Settings(smoothing=Smoothing(corner="ARC")))
        integral = document.with_field("smoothing", Table((("iterations", D("7.0")),)))
        self.assertEqual(Settings.read(integral).smoothing.iterations, 7)
        plan = "\n".join(settings.plan(Settings(), self.units))
        self.assertIn("axlColorSet 'all", plan)
        self.assertNotIn("axlGetParam", plan)
        for unknown in (
            document.with_field("smoothing", Table((("guess", 1),))),
            document.with_field("smoothing", Table((("iterations", True),))),
            document.with_field("smoothing", Table((("minimum_pad_entry_length", -1),))),
        ):
            with self.assertRaises(PlainEDAError):
                Settings.read(unknown)

    def test_native_unknown_fields_choices_and_actual_off_grid_values_fail(self):
        fields = dict(dict(self.observed.parameters)["customSmooth"].entries)
        for changes in (
            {"newSetting": True},
            {"cornerType": "unknown"},
            {"minPadEntryLength": D("1.25001")},
            {"maxIterations": True},
            {"allowElectricalDRCs": 1},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                settings.read(self.change("customSmooth", {**fields, **changes}), self.units)

    def test_persisted_value_changes_fail_judgment(self):
        fields = dict(dict(self.observed.parameters)["customSmooth"].entries)
        for changes in (
            {"maxIterations": 8},
            {"minPadEntryLength": D("1.2501")},
            {"allowElectricalDRCs": None},
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(PlainEDAError, "controls differ"),
            ):
                settings.verify(
                    self.expected, self.change("customSmooth", {**fields, **changes}), self.units
                )
        with self.assertRaisesRegex(PlainEDAError, "layer controls differ"):
            settings.verify(
                replace(self.expected, display=Display("ETCH/TOP", "ETCH/BOTTOM")),
                self.observed,
                self.units,
            )


if __name__ == "__main__":
    unittest.main()
