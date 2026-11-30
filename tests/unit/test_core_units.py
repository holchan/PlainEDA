"""Exact length conversion requires a characterized owner rounding route."""

from __future__ import annotations

import sys
import unittest
from decimal import (
    ROUND_DOWN,
    ROUND_UP,
    Decimal,
    Inexact,
    Rounded,
    localcontext,
)
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import (
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    resolve_extraction_units,
)


class CoreUnitConversionTests(unittest.TestCase):
    def test_grid_and_exact_conversion_ignore_restrictive_decimal_context(self):
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            context.clear_flags()
            before = str(context)
            for accuracy, expected in enumerate(
                ("1", "0.1", "0.01", "0.001", "0.0001", "0.00001", "0.000001")
            ):
                with self.subTest(accuracy=accuracy):
                    self.assertEqual(Units("mm", accuracy).quantum, Decimal(expected))
            result = convert_length(
                Decimal("1"),
                Units("mm", 6),
                Units("mm", 6),
                owner="padstack[name=VIA].hole",
                field="diameter",
            )
            self.assertEqual(result.emitted, Decimal("1"))
            self.assertEqual(result.difference_mm, Decimal("0"))
            self.assertFalse(result.quantized)
            self.assertEqual(
                Units("in", 6).convert(Decimal("100"), Units("mm", 6)), Decimal("2540")
            )
            self.assertEqual(str(context), before)

    def test_nonterminating_conversion_uses_half_even_and_preserves_caller_context(self):
        expected = Decimal(
            "39.370078740157480314960629921259842519685039370078740157480314960629921259"
            "84251968503937007874015748"
        )
        for rounding in (ROUND_UP, ROUND_DOWN):
            for preset_flag in (False, True):
                with (
                    self.subTest(rounding=rounding, preset_flag=preset_flag),
                    localcontext() as context,
                ):
                    context.prec = 2
                    context.Emin = -2
                    context.Emax = 2
                    context.rounding = rounding
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                    context.clear_flags()
                    context.flags[Inexact] = preset_flag
                    before = str(context)
                    self.assertEqual(
                        Units("mm", 6).convert(Decimal("1"), Units("mil", 6)), expected
                    )
                    self.assertEqual(str(context), before)

    def test_quantization_policy_and_loss_ignore_restrictive_decimal_context(self):
        owner, field = "padstack[name=VIA].hole", "diameter"
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            context.clear_flags()
            context.flags[Rounded] = True
            before = str(context)
            for rounding, expected in (("ROUND_HALF_UP", "0.0191"), ("ROUND_HALF_EVEN", "0.0190")):
                with self.subTest(rounding=rounding):
                    policy = QuantizationPolicy(rounding, "fixture:conversion-rounding")
                    result = convert_length(
                        Decimal("0.75"),
                        Units("mil", 3),
                        Units("mm", 4),
                        owner=owner,
                        field=field,
                        quantization=policy,
                    )
                    self.assertEqual(result.emitted, Decimal(expected))
                    self.assertEqual(result.difference_mm, Decimal("0.00005"))
                    self.assertEqual((result.owner, result.field), (owner, field))
                    self.assertEqual(result.quantization_rounding, policy.rounding)
                    self.assertEqual(result.quantization_evidence, policy.evidence)
            with self.assertRaises(PlainEDAError) as caught:
                convert_length(
                    Decimal("0.75"), Units("mil", 3), Units("mm", 4), owner=owner, field=field
                )
            self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
            self.assertEqual(caught.exception.diagnostic.location, f"{owner}.{field}")
            self.assertEqual(str(context), before)

    def test_resolution_uses_flag_then_project_then_native_per_dimension(self):
        native = Units("mil", 3)
        self.assertEqual(resolve_extraction_units(native), native)
        self.assertEqual(resolve_extraction_units(native, project_unit="mm"), Units("mm", 3))
        self.assertEqual(resolve_extraction_units(native, project_accuracy=5), Units("mil", 5))
        self.assertEqual(
            resolve_extraction_units(
                native,
                project_unit="um",
                project_accuracy=2,
                unit="mm",
            ),
            Units("mm", 2),
        )
        self.assertEqual(
            resolve_extraction_units(
                native,
                project_unit="mm",
                project_accuracy=2,
                accuracy=4,
            ),
            Units("mm", 4),
        )

    def test_exactly_representable_conversion_needs_no_rounding_policy(self):
        result = convert_length(
            Decimal("1000"),
            Units("mil", 3),
            Units("in", 3),
            owner="artwork[layer=ETCH/TOP]",
            field="entities[0].x",
        )
        self.assertEqual(
            result,
            LengthConversion(
                "artwork[layer=ETCH/TOP]",
                "entities[0].x",
                Decimal("1000"),
                Units("mil", 3),
                Decimal("1.000"),
                Units("in", 3),
                Decimal("0"),
            ),
        )
        self.assertFalse(result.quantized)

    def test_exact_conversion_does_not_claim_an_unused_rounding_policy(self):
        result = convert_length(
            Decimal("1000"),
            Units("mil", 3),
            Units("in", 3),
            owner="artwork[layer=ETCH/TOP]",
            field="entities[0].x",
            quantization=QuantizationPolicy("ROUND_HALF_UP", "fixture:exact-conversion"),
        )
        self.assertFalse(result.quantized)
        self.assertIsNone(result.quantization_rounding)
        self.assertIsNone(result.quantization_evidence)

    def test_uncharacterized_grid_loss_refuses_with_owner_and_field(self):
        with self.assertRaises(PlainEDAError) as caught:
            convert_length(
                Decimal("1.115"),
                Units("mil", 3),
                Units("mm", 4),
                owner="artwork[layer=ETCH/TOP]",
                field="entities[0].x",
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertEqual(
            caught.exception.diagnostic.location,
            "artwork[layer=ETCH/TOP].entities[0].x",
        )

    def test_characterized_conversion_reports_only_the_new_value_and_physical_delta(self):
        policy = QuantizationPolicy("ROUND_HALF_UP", "native-reopen:artwork-coordinate:mm4")
        first = convert_length(
            Decimal("1.115"),
            Units("mil", 3),
            Units("mm", 4),
            owner="artwork[layer=ETCH/TOP]",
            field="entities[0].x",
            quantization=policy,
        )
        second = convert_length(
            Decimal("1.125"),
            Units("mil", 3),
            Units("mm", 4),
            owner="artwork[layer=ETCH/TOP]",
            field="entities[1].x",
            quantization=policy,
        )
        self.assertEqual(
            (first.emitted, first.difference_mm), (Decimal("0.0283"), Decimal("0.000021"))
        )
        self.assertEqual(
            (second.emitted, second.difference_mm), (Decimal("0.0286"), Decimal("0.000025"))
        )
        self.assertTrue(first.quantized)
        self.assertTrue(second.quantized)
        self.assertEqual(first.count, 1)

    def test_rounding_ties_are_explicit_and_handle_negative_lengths_exactly(self):
        def convert(value: str, rounding: str) -> LengthConversion:
            return convert_length(
                Decimal(value),
                Units("mil", 3),
                Units("mm", 4),
                owner="padstack[name=VIA].hole",
                field="diameter",
                quantization=QuantizationPolicy(rounding, "fixture:conversion-rounding"),
            )

        self.assertEqual(convert("0.75", "ROUND_HALF_EVEN").emitted, Decimal("0.0190"))
        self.assertEqual(convert("0.75", "ROUND_HALF_UP").emitted, Decimal("0.0191"))
        self.assertEqual(convert("-0.75", "ROUND_HALF_EVEN").emitted, Decimal("-0.0190"))
        self.assertEqual(convert("-0.75", "ROUND_HALF_UP").emitted, Decimal("-0.0191"))
        self.assertEqual(convert("-0.75", "ROUND_DOWN").emitted, Decimal("-0.0190"))
        self.assertEqual(convert("-0.75", "ROUND_UP").emitted, Decimal("-0.0191"))

    def test_policy_requires_an_explicit_supported_rule_and_evidence(self):
        for rounding, evidence in (("ROUND_05UP", "probe"), ("ROUND_HALF_UP", "")):
            with self.subTest(rounding=rounding), self.assertRaises(PlainEDAError) as caught:
                QuantizationPolicy(rounding, evidence)
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_QUANTIZATION_POLICY")


if __name__ == "__main__":
    unittest.main()
