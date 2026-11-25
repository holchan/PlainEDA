"""Scalar pad figures convert one authored dimension without duplicating policy identity."""

import sys
import unittest
from collections.abc import Mapping
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import QuantizationPolicy, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import (
    DonutFigure,
    Drill,
    Pad,
    Padstack,
    PlainFigure,
    PolygonFigure,
    convert_contact_units,
    padstack_identity,
)

SOURCE = Units("mil", 3)
TARGET = Units("mm", 4)
PATH = "pads[TOP:REGULAR]"
HALF_EVEN = QuantizationPolicy("ROUND_HALF_EVEN", "fixture:scalar-half-even")
FLOOR = QuantizationPolicy("ROUND_FLOOR", "fixture:scalar-floor")


def pad(shape: str, width: str, height: str | None = None) -> Pad:
    detail = PlainFigure()
    if shape == "DONUT":
        detail = DonutFigure(D("0.5"))
    elif shape == "N_SIDED_POLY":
        detail = PolygonFigure(8)
    return Pad(
        "TOP",
        "REGULAR",
        shape,
        D(width),
        D(width if height is None else height),
        Point(D(0), D(0)),
        detail,
    )


def recipe(name: str, *pads: Pad, usage: str = "SMD") -> Padstack:
    return Padstack(
        padstack_identity(name),
        name,
        usage,
        Drill("NONE", D(0), D(0), "", Point(D(0), D(0))),
        pads,
    )


def convert(
    item: Padstack,
    *,
    policies: Mapping[tuple[str, str], QuantizationPolicy] | None = None,
):
    recipes, _, _, report = convert_contact_units(
        (item,), (), (), SOURCE, TARGET, policies=policies
    )
    return recipes[0].pads[0], report


class ScalarContactUnitConversionTests(unittest.TestCase):
    def test_scalar_shapes_convert_one_canonical_dimension_and_report_one_row(self):
        for shape, field in (
            ("CIRCLE", "diameter"),
            ("SQUARE", "width"),
            ("OCTAGON", "diameter"),
            ("DONUT", "diameter"),
            ("N_SIDED_POLY", "diameter"),
        ):
            with self.subTest(shape=shape):
                name = f"scalar-{shape.casefold()}"
                owner = f"padstack[name={name}]"
                converted, report = convert(
                    recipe(name, pad(shape, "1.115")),
                    policies={(owner, f"{PATH}.{field}"): HALF_EVEN},
                )
                self.assertEqual((converted.width, converted.height), (D("0.0283"), D("0.0283")))
                rows = [row for row in report if row.field in {f"{PATH}.diameter", f"{PATH}.width"}]
                self.assertEqual(
                    [(row.owner, row.field) for row in rows],
                    [(owner, f"{PATH}.{field}")],
                )
                self.assertEqual(rows[0].quantization_rounding, "ROUND_HALF_EVEN")

    def test_scalar_policy_uses_the_canonical_document_fixed_point(self):
        for shape, field in (
            ("CIRCLE", "diameter"),
            ("SQUARE", "width"),
            ("OCTAGON", "diameter"),
            ("DONUT", "diameter"),
            ("N_SIDED_POLY", "diameter"),
        ):
            with self.subTest(shape=shape):
                name = f"tied-{shape.casefold()}"
                owner = f"padstack[name={name}]"
                converted, _ = convert(
                    recipe(name, pad(shape, "1.125")),
                    policies={(owner, f"{PATH}.{field}"): HALF_EVEN},
                )
                canonical = converted.document()
                self.assertIn(field, dict(canonical.entries))
                self.assertNotIn("height", dict(canonical.entries))
                self.assertEqual(Pad.read(canonical), converted)
                self.assertEqual((converted.width, converted.height), (D("0.0286"), D("0.0286")))

    def test_legacy_modeled_fields_address_the_one_scalar_dimension(self):
        for shape, field, legacy in (
            ("CIRCLE", "diameter", ("width", "height")),
            ("SQUARE", "width", ("height",)),
        ):
            with self.subTest(shape=shape), self.subTest("equal aliases"):
                owner = f"padstack[name=alias-{shape.casefold()}]"
                converted, report = convert(
                    recipe(f"alias-{shape.casefold()}", pad(shape, "1.115")),
                    policies={
                        (owner, f"{PATH}.{field}"): HALF_EVEN,
                        **{(owner, f"{PATH}.{alias}"): HALF_EVEN for alias in legacy},
                    },
                )
                dimension_fields = {
                    f"{PATH}.diameter",
                    f"{PATH}.width",
                    f"{PATH}.height",
                }
                rows = [
                    row for row in report if row.owner == owner and row.field in dimension_fields
                ]
                self.assertEqual([row.field for row in rows], [f"{PATH}.{field}"])
                self.assertEqual((converted.width, converted.height), (D("0.0283"),) * 2)
            with self.subTest(shape=shape), self.subTest("legacy only"):
                owner = f"padstack[name=legacy-{shape.casefold()}]"
                converted, report = convert(
                    recipe(f"legacy-{shape.casefold()}", pad(shape, "1.115")),
                    policies={(owner, f"{PATH}.{legacy[0]}"): HALF_EVEN},
                )
                rows = [
                    row for row in report if row.owner == owner and row.field in dimension_fields
                ]
                self.assertEqual([row.field for row in rows], [f"{PATH}.{field}"])
                self.assertEqual((converted.width, converted.height), (D("0.0283"),) * 2)

    def test_conflicting_scalar_policies_refuse_one_physical_dimension(self):
        item = recipe("circle", pad("CIRCLE", "1.115"))
        owner = "padstack[name=circle]"
        for policies in (
            {
                (owner, f"{PATH}.diameter"): HALF_EVEN,
                (owner, f"{PATH}.width"): FLOOR,
            },
            {
                (owner, f"{PATH}.width"): HALF_EVEN,
                (owner, f"{PATH}.height"): FLOOR,
            },
            {
                (owner, f"{PATH}.diameter"): HALF_EVEN,
                (owner, f"{PATH}.width"): QuantizationPolicy(
                    "ROUND_HALF_EVEN", "fixture:other-evidence"
                ),
            },
        ):
            with self.subTest(policies=policies), self.assertRaises(PlainEDAError) as caught:
                convert(item, policies=policies)
            self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_QUANTIZATION_POLICY")
            self.assertEqual(
                caught.exception.diagnostic.location,
                f"{owner}.{PATH}.diameter",
            )

    def test_unrelated_scalar_field_policy_is_refused_as_unused(self):
        item = recipe("circle", pad("CIRCLE", "1"))
        with self.assertRaises(PlainEDAError) as caught:
            convert(
                item,
                policies={("padstack[name=circle]", f"{PATH}.radius"): HALF_EVEN},
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")
        self.assertEqual(
            caught.exception.diagnostic.location,
            f"padstack[name=circle].{PATH}.radius",
        )

    def test_independent_rectangle_dimensions_still_use_two_policies_and_rows(self):
        item = recipe("RECT", pad("RECTANGLE", "1.115", "0.8"))
        owner = "padstack[name=RECT]"
        with self.assertRaises(PlainEDAError) as caught:
            convert(item, policies={(owner, f"{PATH}.width"): HALF_EVEN})
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertEqual(caught.exception.diagnostic.location, f"{owner}.{PATH}.height")

        converted, report = convert(
            item,
            policies={
                (owner, f"{PATH}.width"): HALF_EVEN,
                (owner, f"{PATH}.height"): HALF_EVEN,
            },
        )
        self.assertEqual((converted.width, converted.height), (D("0.0283"), D("0.0203")))
        self.assertEqual(
            [row.field for row in report if row.field in {f"{PATH}.width", f"{PATH}.height"}],
            [f"{PATH}.width", f"{PATH}.height"],
        )


if __name__ == "__main__":
    unittest.main()
