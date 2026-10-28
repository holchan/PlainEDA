"""Test preferences preserve sparse intent and close native names over live recipes."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Padstack
from plaineda.footprint.parameters import Settings
from plaineda.footprint.test_preparation import (
    Displacement,
    PadstackChoice,
)
from plaineda.footprint.test_preparation import (
    TestGrid as PreparationGrid,
)
from plaineda.footprint.test_preparation import (
    TestLabels as PreparationLabels,
)
from plaineda.footprint.test_preparation import (
    TestPreparation as PreparationSettings,
)
from plaineda.footprint.test_preparation import (
    TestProbes as PreparationProbes,
)
from plaineda.native.allegro import test_preparation
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.skill import parse


class TestPreparationTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.native = Fields.decode(
            parse(
                (ROOT / "tests/fixtures/native/test-preparation.sexp").read_text(encoding="utf-8")
            )
        )
        self.observed = Observation(
            "design", ("SYMBOL", "PACKAGE"), (), (("testprep", self.native),), ()
        )
        self.recipe = Padstack.read(
            load(
                ROOT
                / "docs/examples/footprint/contacts-basics/footprint.sources"
                / "padstacks/SMD_CIRCLE.toml"
            )
        )

    def change(self, **changes):
        return replace(
            self.observed,
            parameters=(
                (
                    "testprep",
                    Fields(
                        tuple(
                            sorted(
                                {
                                    **dict(self.native.entries),
                                    **changes,
                                }.items()
                            )
                        )
                    ),
                ),
            ),
        )

    def test_actual_header_inactive_amounts_false_and_empty_selections_are_preserved(self):
        live = test_preparation.read(self.observed, self.units)
        self.assertEqual(live.displacement, Displacement(D("0.0123"), D("0.0234")))
        self.assertEqual(
            live.labels, PreparationLabels(True, False, D("-0.0056"), D("0.0078"), 270)
        )
        self.assertFalse(live.unused_pins)
        self.assertEqual(live.probes.padstack, PadstackChoice())
        self.assertEqual(
            Settings.read(Settings(test_preparation=live).document()).test_preparation, live
        )
        test_preparation.verify(live, self.observed, self.units)

    def test_sparse_zero_false_and_clear_are_distinct_from_inheritance(self):
        requested = PreparationSettings(
            auto_insert=False,
            minimum_spacing=D(0),
            grid=PreparationGrid(D(0)),
            labels=PreparationLabels(visible=False, rotation=0),
            probes=PreparationProbes(padstack=PadstackChoice()),
        )
        document = Settings(test_preparation=requested).document()
        self.assertEqual(Settings.read(document).test_preparation, requested)
        source = dumps(document)
        self.assertIn("auto_insert = false", source)
        self.assertIn('padstack = ""', source)
        self.assertNotIn("y_spacing", source)
        self.assertNotIn("offset_x", source)
        test_preparation.verify(
            requested,
            self.change(
                autoInsert=None,
                minTestSpacing=D(0),
                testGridX=D(0),
                textRotation=0,
            ),
            self.units,
        )
        self.assertEqual(test_preparation.plan(PreparationSettings(), self.units), [])

    def test_invalid_sources_are_refused_without_native_coercion(self):
        for controls in (
            {"unknown": 1},
            {"unused_pins": 1},
            {"side": "either"},
            {"method": "unknown"},
            {"minimum_spacing": -1},
            {"grid": {"x_spacing": -1}},
            {"labels": {"rotation": 45}},
            {"labels": {"rotation": True}},
            {"labels": {"rotation": D("90.5")}},
            {"probes": {"padstack": "bad\nname"}},
            {"probes": {"via": "bad\x7fname"}},
            {"displacement": {"minimum": 2, "maximum": 1}},
        ):
            with self.subTest(controls=controls), self.assertRaises(PlainEDAError):
                Settings.read(
                    Settings().document().with_field("test_preparation", table(freeze(controls)))
                )
        with self.assertRaises(PlainEDAError):
            test_preparation.plan(PreparationSettings(minimum_spacing=D("0.00001")), self.units)
        with self.assertRaises(PlainEDAError) as caught:
            test_preparation.plan(PreparationSettings(unused_pins=True), self.units)
        self.assertEqual(caught.exception.diagnostic.location, "test_preparation.unused_pins")

    def test_native_census_types_and_true_semantic_changes_are_not_normalized(self):
        for changes in (
            {"unknown": 1},
            {"objType": "testprep"},
            {"unusedPins": 1},
            {"textRotation": D(270)},
            {"layer": "EITHER"},
            {"pinType": "unknown"},
            {"minTestDisplacement": D("0.0235")},
            {"minTestSpacing": D("0.07891")},
            {"testPadDB": Foreign("missing")},
            {"testPad": "missing"},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                test_preparation.read(self.change(**changes), self.units)
        with self.assertRaises(PlainEDAError):
            test_preparation.read(replace(self.observed, parameters=()), self.units)
        full = test_preparation.read(self.observed, self.units)
        for name, value, path in (
            ("displayText", True, "labels.visible"),
            ("textOffsetX", D("-0.0055"), "labels.offset_x"),
            ("pinType", "via", "pin_type"),
            ("maxTestDisplacement", D("0.0235"), "displacement.maximum"),
        ):
            with self.subTest(name=name), self.assertRaises(PlainEDAError) as caught:
                test_preparation.verify(full, self.change(**{name: value}), self.units)
            self.assertEqual(caught.exception.diagnostic.location, "test_preparation." + path)

    def test_recipe_selection_requires_matching_live_handle_name_and_canonical_identity(self):
        root = NativeObject("design", Fields((("padstacks", (Foreign("pad"),)),)), None)
        pad = NativeObject("pad", Fields((("name", self.recipe.name),)), None)
        observed = replace(
            self.change(testPad=self.recipe.name, testPadDB=Foreign("pad")), objects=(root, pad)
        )
        live = test_preparation.read(observed, self.units, (self.recipe,))
        self.assertEqual(live.probes.padstack, PadstackChoice(self.recipe.id))
        requested = PreparationSettings(
            probes=PreparationProbes(padstack=PadstackChoice(self.recipe.id))
        )
        test_preparation.verify(requested, observed, self.units, (self.recipe,))
        alias = replace(
            observed,
            parameters=(
                (
                    "testprep",
                    Fields(
                        tuple(
                            sorted(
                                {
                                    **dict(dict(observed.parameters)["testprep"].entries),
                                    "testPad": self.recipe.name.lower(),
                                }.items()
                            )
                        )
                    ),
                ),
            ),
        )
        self.assertEqual(test_preparation.read(alias, self.units, (self.recipe,)), live)
        with self.assertRaises(PlainEDAError):
            test_preparation.read(observed, self.units)
        with self.assertRaises(PlainEDAError):
            test_preparation.read(
                replace(
                    observed, objects=(root, replace(pad, attributes=Fields((("name", "other"),))))
                ),
                self.units,
                (self.recipe,),
            )
        with self.assertRaises(PlainEDAError):
            test_preparation.read(
                replace(
                    observed, objects=(replace(root, attributes=Fields((("padstacks", ()),))), pad)
                ),
                self.units,
                (self.recipe,),
            )

    def test_missing_or_incompatible_recipes_and_inherited_ranges_fail_before_assignments(self):
        for probes in (
            PreparationProbes(padstack=PadstackChoice(EntityId("padstack:missing"))),
            PreparationProbes(via=PadstackChoice(self.recipe.id)),
            PreparationProbes(pad_type="THROUGH", padstack=PadstackChoice(self.recipe.id)),
        ):
            with self.subTest(probes=probes), self.assertRaises(PlainEDAError):
                test_preparation.plan(
                    PreparationSettings(probes=probes), self.units, (self.recipe,)
                )
        code = "\n".join(
            test_preparation.plan(
                PreparationSettings(displacement=Displacement(minimum=D(9999))), self.units
            )
        )
        self.assertLess(
            code.index("(when (9999.0 > pedaParameter->maxTestDisplacement)"),
            code.index("pedaParameter->minTestDisplacement = 9999.0"),
        )

    def test_explicit_and_inherited_probe_sides_are_checked_before_native_assignment(self):
        probes = PreparationProbes("EITHER", padstack=PadstackChoice(self.recipe.id))
        for side in ("TOP", "EITHER"):
            with self.subTest(side=side), self.assertRaises(PlainEDAError) as caught:
                test_preparation.plan(
                    PreparationSettings(side=side, probes=probes), self.units, (self.recipe,)
                )
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_TEST_PADSTACK")
        test_preparation.plan(
            PreparationSettings(side="BOTTOM", probes=probes), self.units, (self.recipe,)
        )
        code = "\n".join(
            test_preparation.plan(PreparationSettings(probes=probes), self.units, (self.recipe,))
        )
        self.assertLess(
            code.index("(unless (member pedaParameter->layer '(bottom))"),
            code.index('pedaParameter->testPad = "SMD_CIRCLE"'),
        )


if __name__ == "__main__":
    unittest.main()
