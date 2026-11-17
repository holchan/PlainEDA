"""Footprint text anchors convert with evidence scoped to native text fields."""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.text import Text, convert_text_units


class TextUnitConversionTests(unittest.TestCase):
    def test_probe_characterized_positive_and_negative_text_coordinates(self):
        text = Text(
            EntityId("text:sample"),
            7,
            "SEED_TEXT",
            Point(D("1.115"), D("-1.125")),
            D(45),
            True,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("textblock:default"),
        )
        evidence = (
            "PLAINEDA_UNITS_RESULT_20261025_232739/"
            "input/accuracy_down/02_reopen/records.txt#reopened-seed-text-coordinate"
        )
        policies = {
            (7, "position.x"): QuantizationPolicy("ROUND_HALF_EVEN", evidence),
            (7, "position.y"): QuantizationPolicy("ROUND_HALF_EVEN", evidence),
        }

        converted, reports = convert_text_units(
            (text,), Units("mil", 3), Units("mil", 2), policies=policies
        )

        self.assertEqual(converted[0].position, Point(D("1.12"), D("-1.12")))
        self.assertEqual(converted[0].value, text.value)
        self.assertEqual(converted[0].rotation, text.rotation)
        self.assertEqual(converted[0].layer, text.layer)
        self.assertEqual(converted[0].block, text.block)
        self.assertEqual(
            tuple(row.difference_mm for row in reports), (D("0.000127"), D("0.000127"))
        )
        self.assertTrue(all(row.quantized for row in reports))
        self.assertTrue(all(row.quantization_evidence == evidence for row in reports))

    def test_exact_text_coordinate_conversion_needs_no_policy(self):
        text = Text(
            EntityId("text:exact"),
            3,
            "EXACT",
            Point(D("1.115"), D("-1.125")),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("textblock:default"),
        )

        converted, reports = convert_text_units((text,), Units("mil", 3), Units("mil", 4))

        self.assertEqual(converted[0].position, text.position)
        self.assertEqual(tuple(row.difference_mm for row in reports), (D(0), D(0)))
        self.assertTrue(all(row.quantization_rounding is None for row in reports))
        self.assertTrue(all(row.quantization_evidence is None for row in reports))

    def test_text_coordinate_grid_loss_without_evidence_refuses(self):
        text = Text(
            EntityId("text:off-grid"),
            4,
            "OFF_GRID",
            Point(D("1.115"), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("textblock:default"),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_text_units((text,), Units("mil", 3), Units("mm", 4))

        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertEqual(caught.exception.diagnostic.location, "text[index=4].position.x")

    def test_stale_text_quantization_field_refuses(self):
        text = Text(
            EntityId("text:exact"),
            5,
            "EXACT",
            Point(D("1.1"), D("2.2")),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("textblock:default"),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_text_units(
                (text,),
                Units("mil", 3),
                Units("mil", 3),
                policies={
                    (5, "position.z"): QuantizationPolicy(
                        "ROUND_HALF_EVEN", "fixture:stale-text-field"
                    )
                },
            )

        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")
        self.assertEqual(caught.exception.diagnostic.location, "text[index=5].position.z")

    def test_owner_scoped_policy_refuses_ambiguous_legacy_text_index(self):
        texts = (
            Text(
                EntityId("text:first"),
                9,
                "FIRST",
                Point(D("1.115"), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                EntityId("textblock:default"),
            ),
            Text(
                EntityId("text:second"),
                9,
                "SECOND",
                Point(D("1.125"), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                EntityId("textblock:default"),
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_text_units(
                texts,
                Units("mil", 3),
                Units("mil", 2),
                policies={
                    (9, "position.x"): QuantizationPolicy(
                        "ROUND_HALF_EVEN", "fixture:text-owner-rounding"
                    )
                },
            )

        self.assertEqual(
            caught.exception.diagnostic.code, "AMBIGUOUS_TEXT_QUANTIZATION_OWNER"
        )
        self.assertEqual(caught.exception.diagnostic.location, "text[index=9].position.x")

    def test_duplicate_legacy_indexes_without_owner_policy_remain_convertible(self):
        texts = (
            Text(
                EntityId("text:first"),
                9,
                "FIRST",
                Point(D("1"), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                EntityId("textblock:default"),
            ),
            Text(
                EntityId("text:second"),
                9,
                "SECOND",
                Point(D("2"), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                EntityId("textblock:default"),
            ),
        )

        converted, reports = convert_text_units(texts, Units("mil", 3), Units("mil", 3))

        self.assertEqual(tuple(item.position.x for item in converted), (D("1"), D("2")))
        self.assertTrue(all(not item.quantized for item in reports))


if __name__ == "__main__":
    unittest.main()
