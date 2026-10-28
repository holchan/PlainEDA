"""STEP mappings retain asset references and exact authored transforms."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load
from plaineda.core.values import EntityId, Units
from plaineda.footprint.step import Model, Step, convert_step_units
from tests.support import temporary_directory


class StepTests(unittest.TestCase):
    def test_primary_and_alternative_asset_transforms_have_deterministic_exact_sources(self):
        primary = Model(
            EntityId("model:body"),
            "../assets/body.step",
            "primary",
            (D("0.1"), D("-2.3"), D(0)),
            (D(0), D(90), D("1.25")),
        )
        alternative = Model(
            EntityId("model:alternative"), "C:/models/alternative.stp", "alt", color=0
        )
        state = Step((primary, alternative))
        with temporary_directory() as root:
            path = root / "models.toml"
            path.write_text(dumps(state.document()), encoding="utf-8")
            self.assertEqual(Step.read(load(path)), state)
            self.assertEqual(dumps(Step.read(load(path)).document()), dumps(state.document()))

    def test_mapping_label_id_and_placement_ambiguity_are_rejected(self):
        model = Model(EntityId("model:body"), "body.step", "primary")
        with self.assertRaises(PlainEDAError):
            Step((model, model))
        with self.assertRaises(PlainEDAError):
            Model(model.id, model.file, "secondary")
        with self.assertRaises(PlainEDAError):
            Model(model.id, model.file, "alt", (D("Infinity"), D(0), D(0)))
        with self.assertRaises(PlainEDAError):
            Model(model.id, model.file, "alt", color=True)

    def test_step_offsets_convert_but_rotation_and_asset_identity_remain_authored(self):
        model = Model(
            EntityId("model:body"),
            "body.step",
            "primary",
            (D("25.4"), D("-25.4"), D("0.254")),
            (D("0"), D("90"), D("1.25")),
        )
        converted, report = convert_step_units(Step((model,)), Units("mm", 4), Units("in", 4))
        result = converted.models[0]
        self.assertEqual(result.offset, (D("1.0000"), D("-1.0000"), D("0.0100")))
        self.assertEqual(result.rotation, model.rotation)
        self.assertEqual(
            (result.id, result.file, result.mapping),
            (model.id, model.file, model.mapping),
        )
        self.assertEqual(len(report), 3)

    def test_step_offset_grid_loss_refuses_without_field_evidence(self):
        model = Model(EntityId("model:body"), "body.step", "primary", (D("0.0007"), D(0), D(0)))
        with self.assertRaises(PlainEDAError) as caught:
            convert_step_units(Step((model,)), Units("mil", 3), Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")

