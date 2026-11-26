"""Hole conversion follows the dimensions retained by canonical source."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Padstack, convert_contact_units, padstack_identity
from plaineda.footprint.drilling import ActualHole, Manufacturing, Tolerance
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import convert_sources_units

SOURCE = Units("mil", 3)
TARGET = Units("mm", 4)
HALF_EVEN = QuantizationPolicy("ROUND_HALF_EVEN", "fixture:hole-half-even")
FLOOR = QuantizationPolicy("ROUND_FLOOR", "fixture:hole-floor")
OWNER = "padstack[name=hole]"


def recipe(kind: str = "CIRCLE_DRILL") -> Padstack:
    return Padstack(
        padstack_identity("hole"),
        "hole",
        "THROUGH",
        Drill(
            kind,
            D("1.125"),
            D("1.125"),
            "PLATED",
            Point(D(0), D(0)),
            Manufacturing(actual=ActualHole(D("1.125"), D("1.125"), Tolerance(), Tolerance())),
        ),
        (),
    )


class DrillUnitConversionTests(unittest.TestCase):
    def test_equal_aliases_report_once_and_conflicting_evidence_refuses(self):
        policies = {
            (OWNER, f"drill.{field}"): HALF_EVEN for field in ("diameter", "width", "height")
        }
        recipes, _, _, report = convert_contact_units(
            (recipe(),),
            (),
            (),
            SOURCE,
            TARGET,
            policies=policies,
            default_quantization=HALF_EVEN,
        )
        self.assertEqual(Padstack.read(recipes[0].document()), recipes[0])
        self.assertEqual(sum(row.field == "drill.diameter" for row in report), 1)
        policies[(OWNER, "drill.height")] = QuantizationPolicy(
            "ROUND_HALF_EVEN", "fixture:independent-evidence"
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_contact_units(
                (recipe(),),
                (),
                (),
                SOURCE,
                TARGET,
                policies=policies,
                default_quantization=HALF_EVEN,
            )
        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_QUANTIZATION_POLICY")

    def test_exact_and_zero_drills_do_not_require_rounding(self):
        for diameter in (D(0), D(1)):
            with self.subTest(diameter=diameter):
                item = recipe()
                item = replace(
                    item,
                    drill=replace(
                        item.drill, width=diameter, height=diameter, manufacturing=Manufacturing()
                    ),
                )
                recipes, _, _, report = (
                    convert_contact_units((item,), (), (), Units("mm", 4), Units("mil", 4))
                    if diameter == 0
                    else convert_contact_units((item,), (), (), Units("mm", 4), Units("mm", 3))
                )
                self.assertEqual(Padstack.read(recipes[0].document()), recipes[0])
                self.assertFalse(any(row.quantized for row in report))
                self.assertEqual(sum(row.field == "drill.diameter" for row in report), 1)

    def test_slot_diameter_policy_is_unused(self):
        for prefix in ("drill", "drill.actual"):
            with self.subTest(prefix=prefix), self.assertRaises(PlainEDAError) as caught:
                convert_contact_units(
                    (recipe("OVAL_SLOT"),),
                    (),
                    (),
                    SOURCE,
                    TARGET,
                    policies={(OWNER, f"{prefix}.diameter"): HALF_EVEN},
                    default_quantization=HALF_EVEN,
                )
            self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")

    def test_canonical_scalar_policies_and_round_trip(self):
        for kind, field in (("CIRCLE_DRILL", "diameter"), ("SQUARE_DRILL", "width")):
            with self.subTest(kind=kind):
                recipes, _, _, report = convert_contact_units(
                    (recipe(kind),),
                    (),
                    (),
                    SOURCE,
                    TARGET,
                    policies={
                        (OWNER, f"drill.{field}"): HALF_EVEN,
                        (OWNER, "drill.actual.diameter"): HALF_EVEN,
                    },
                )
                converted = recipes[0]
                self.assertEqual(
                    (converted.drill.width, converted.drill.height), (D("0.0286"),) * 2
                )
                self.assertEqual(Padstack.read(converted.document()), converted)
                self.assertEqual(
                    [
                        row.field
                        for row in report
                        if row.field
                        in {
                            "drill.width",
                            "drill.height",
                            "drill.diameter",
                            "drill.actual.width",
                            "drill.actual.height",
                            "drill.actual.diameter",
                        }
                    ],
                    [f"drill.{field}", "drill.actual.diameter"],
                )

    def test_legacy_alias_selects_one_dimension(self):
        for kind in ("CIRCLE_DRILL", "SQUARE_DRILL"):
            for alias in ("width", "height"):
                with self.subTest(kind=kind, alias=alias):
                    recipes, _, _, report = convert_contact_units(
                        (recipe(kind),),
                        (),
                        (),
                        SOURCE,
                        TARGET,
                        policies={(OWNER, f"drill.{alias}"): FLOOR},
                        default_quantization=HALF_EVEN,
                    )
                    self.assertEqual(
                        (recipes[0].drill.width, recipes[0].drill.height), (D("0.0285"),) * 2
                    )
                    self.assertEqual(Padstack.read(recipes[0].document()), recipes[0])
                    self.assertEqual(
                        sum(
                            row.field.startswith("drill.actual.") and row.field.endswith("diameter")
                            for row in report
                        ),
                        1,
                    )

    def test_conflicting_aliases_refuse_before_losing_a_dimension(self):
        for prefix in ("drill", "drill.actual"):
            with self.subTest(prefix=prefix), self.assertRaises(PlainEDAError) as caught:
                convert_contact_units(
                    (recipe(),),
                    (),
                    (),
                    SOURCE,
                    TARGET,
                    policies={
                        (OWNER, f"{prefix}.width"): HALF_EVEN,
                        (OWNER, f"{prefix}.height"): FLOOR,
                    },
                    default_quantization=HALF_EVEN,
                )
            self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_QUANTIZATION_POLICY")
            self.assertEqual(caught.exception.diagnostic.location, f"{OWNER}.{prefix}.diameter")

    def test_actual_aliases_share_one_policy(self):
        for alias in ("width", "height"):
            with self.subTest(alias=alias):
                recipes, _, _, _ = convert_contact_units(
                    (recipe(),),
                    (),
                    (),
                    SOURCE,
                    TARGET,
                    policies={(OWNER, f"drill.actual.{alias}"): FLOOR},
                    default_quantization=HALF_EVEN,
                )
                actual = recipes[0].drill.manufacturing.actual
                self.assertIsNotNone(actual)
                if actual is None:
                    self.fail("Missing actual hole")
                self.assertEqual((actual.width, actual.height), (D("0.0285"),) * 2)
                self.assertEqual(Padstack.read(recipes[0].document()), recipes[0])

    def test_slots_retain_independent_axes(self):
        for kind in ("OVAL_SLOT", "RECTANGLE_SLOT"):
            with self.subTest(kind=kind):
                recipes, _, _, report = convert_contact_units(
                    (recipe(kind),),
                    (),
                    (),
                    SOURCE,
                    TARGET,
                    policies={
                        (OWNER, "drill.width"): HALF_EVEN,
                        (OWNER, "drill.height"): FLOOR,
                        (OWNER, "drill.actual.width"): FLOOR,
                        (OWNER, "drill.actual.height"): HALF_EVEN,
                    },
                )
                converted = recipes[0]
                self.assertEqual(
                    (converted.drill.width, converted.drill.height), (D("0.0286"), D("0.0285"))
                )
                self.assertEqual(Padstack.read(converted.document()), converted)
                self.assertEqual(sum(row.field == "drill.actual.height" for row in report), 1)

    def test_full_footprint_routes_canonical_hole_policies(self):
        sources = replace(
            Sources.empty(EntityId("footprint:hole-conversion"), "Hole conversion", SOURCE),
            padstacks=(recipe(),),
        )
        converted = convert_sources_units(
            sources,
            TARGET,
            policies={
                (OWNER, "drill.diameter"): HALF_EVEN,
                (OWNER, "drill.actual.diameter"): HALF_EVEN,
            },
        )
        item = converted.sources.padstacks[0]
        self.assertEqual(Padstack.read(item.document()), item)


if __name__ == "__main__":
    unittest.main()
