"""Scoped controls keep authored presence separate from inherited effective values."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps
from plaineda.core.values import EntityId, Units
from plaineda.footprint.parameters import Settings
from plaineda.footprint.shape_parameters import (
    DynamicShapes,
    Hatch,
    ShapeConnection,
    ShapeOverride,
    Shapes,
    ThermalWidth,
)
from plaineda.footprint.technology import PhysicalLayer, Technology
from plaineda.native.allegro import dynamic_shape_parameters, shape_overrides
from plaineda.native.allegro.observation import Fields, read


class ShapeOverrideTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.blank = read(ROOT / "tests/fixtures/native/shape-parameters-blank.sexp")
        self.observed = read(ROOT / "tests/fixtures/native/shape-layer-controls.sexp")

    def change(self, name, *, remove=(), **updates):
        key = shape_overrides.PREFIX + name
        old = dict(dict(self.observed.parameters)[key].entries)
        changed = {field: value for field, value in old.items() if field not in remove}
        changed.update(updates)
        return replace(
            self.observed,
            parameters=tuple(
                (selector, Fields(tuple(sorted(changed.items()))) if selector == key else fields)
                for selector, fields in self.observed.parameters
            ),
        )

    def test_readable_source_keeps_false_and_absence_with_one_owner_per_scope(self):
        rows = shape_overrides.read(self.observed, self.units)
        controls = {row.scope: row for row in rows}
        bottom = controls["ETCH/BOTTOM"]
        self.assertFalse(bottom.dynamic.thermal_width.use_fixed_width)
        self.assertIsNone(bottom.dynamic.thermal_width.fixed_width)
        self.assertEqual(bottom.dynamic.thermal_width.extra_width, D("0.0789"))
        self.assertEqual(controls["ETCH/TOP"].dynamic.hatch.line_angle_1, 0)
        document = Settings(shapes=Shapes(overrides=rows)).document()
        self.assertEqual(Settings.read(document).shapes.overrides, rows)
        source = dumps(document)
        self.assertIn('[shapes.overrides."ETCH/BOTTOM".thermal_width]', source)
        self.assertIn("use_fixed_width = false", source)
        self.assertNotIn("\nfixed_width = 0\n", source)
        self.assertEqual(shape_overrides.read(self.blank, self.units), ())

    def test_missing_unknown_and_ambiguous_native_scope_state_is_refused(self):
        for changed in (
            replace(self.observed, inventory=()),
            replace(
                self.observed,
                parameters=tuple(
                    row
                    for row in self.observed.parameters
                    if row[0] != shape_overrides.PREFIX + "TOP"
                ),
            ),
            self.change("TOP", mystery=1),
            self.change("TOP", thermalWidthUseFixed=0),
            self.change("TOP", xHatchLineAngle1=D("0.0001")),
            self.change("TOP", minAperture=D("0.0002")),
            self.change("cdn_outer", thermalWidthUseFixed=True),
        ):
            with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                shape_overrides.read(changed, self.units)

    def test_independent_judgment_checks_presence_and_inactive_values(self):
        expected = shape_overrides.read(self.observed, self.units)
        shape_overrides.verify(expected, self.observed, self.units)
        for changed in (
            self.change("BOTTOM", remove=("thermalWidthUseFixed",)),
            self.change("TOP", thermalWidthFixed=D("0.0457")),
            self.change("TOP", thermalWidthUseFixed=True),
        ):
            with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                shape_overrides.verify(expected, changed, self.units)

    def test_scope_census_must_include_every_independently_registered_etch_layer(self):
        complete = replace(
            self.observed,
            inventory=tuple(
                sorted(
                    (
                        *self.observed.inventory,
                        ("layers", (("ETCH", ("TOP", "L2_SIG", "L3_GND", "BOTTOM"), ()),)),
                    )
                )
            ),
        )
        self.assertEqual(
            shape_overrides.read(complete, self.units),
            shape_overrides.read(self.observed, self.units),
        )
        missing = replace(
            complete,
            parameters=tuple(
                row for row in complete.parameters if row[0] != shape_overrides.PREFIX + "L3_GND"
            ),
            inventory=tuple(
                (
                    key,
                    tuple(name for name in value if name != "L3_GND")
                    if key == "dynamic_shape_scopes"
                    else value,
                )
                for key, value in complete.inventory
            ),
        )
        with self.assertRaisesRegex(PlainEDAError, "independent layer registry"):
            shape_overrides.read(missing, self.units)

    def test_context_and_sparse_inherited_companions_are_checked(self):
        for scope in ("PIN/TOP", "ETCH/", "ETCH/TOP/OTHER", "ETCH/CDN_OUTER", "bad\nname"):
            with self.subTest(scope=scope), self.assertRaises(PlainEDAError):
                ShapeOverride(scope, DynamicShapes(minimum_aperture=D(1)))
        with self.assertRaises(PlainEDAError):
            ShapeOverride("ETCH/TOP")
        with self.assertRaises(PlainEDAError):
            Shapes(
                overrides=(
                    ShapeOverride("ETCH/TOP", DynamicShapes(minimum_aperture=D(1))),
                    ShapeOverride("ETCH/top", DynamicShapes(minimum_aperture=D(2))),
                )
            )
        bad = Shapes(
            overrides=(ShapeOverride("ETCH/MISSING", DynamicShapes(minimum_aperture=D(1))),)
        )
        with self.assertRaises(PlainEDAError):
            bad.validate_layers(("ETCH/TOP", "ETCH/BOTTOM"))
        defaults = dynamic_shape_parameters.read(self.blank, self.units)
        for controls in (
            DynamicShapes(hatch=Hatch(border_width=D("0.0003"))),
            DynamicShapes(pins=ShapeConnection(minimum_connections=5)),
        ):
            with self.subTest(controls=controls), self.assertRaises(PlainEDAError):
                shape_overrides.validate_effective(
                    defaults, (ShapeOverride("ETCH/TOP", controls),), Technology((), ())
                )

    def test_native_plan_refuses_unavailable_scopes_and_controls(self):
        for row in (
            ShapeOverride("OUTER", DynamicShapes(fill_style="XHATCH")),
            ShapeOverride("ETCH/TOP", DynamicShapes(fill_style="XHATCH")),
            ShapeOverride("ETCH/TOP", DynamicShapes(pins=ShapeConnection(best_fit=False))),
            ShapeOverride("ETCH/TOP", DynamicShapes(thermal_width=ThermalWidth(extra_width=D(0)))),
            ShapeOverride("OUTER", DynamicShapes(hatch=Hatch(border_width=D(0)))),
            ShapeOverride("ETCH/TOP", DynamicShapes(hatch=Hatch(border_width=D(0)))),
        ):
            with self.subTest(row=row), self.assertRaises(PlainEDAError) as caught:
                shape_overrides.plan((row,), self.units, Technology((), ()))
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        code = "\n".join(
            shape_overrides.plan(
                (
                    ShapeOverride(
                        "ETCH/TOP",
                        DynamicShapes(
                            thermal_width=ThermalWidth(use_fixed_width=False),
                        ),
                    ),
                ),
                self.units,
                Technology((), ()),
            )
        )
        self.assertIn("remprop pedaParameter key", code)
        self.assertIn("pedaParameter->thermalWidthUseFixed = nil", code)
        self.assertLess(code.index("INVALID_SHAPE_HATCH"), code.index("pedaParameter->"))

    def test_layer_membership_uses_the_ordered_physical_stackup(self):
        layers = tuple(
            PhysicalLayer(EntityId(f"layer:{index}"), index, kind, name, "COPPER", D("0.035"))
            for index, (name, kind) in enumerate(
                (
                    ("TOP", "CONDUCTOR"),
                    ("L2", "CONDUCTOR"),
                    ("GND", "PLANE"),
                    ("BOTTOM", "CONDUCTOR"),
                )
            )
        )
        valid = ShapeOverride("ETCH/GND", DynamicShapes(minimum_aperture=D(1)))
        shape_overrides.plan((valid,), self.units, Technology((), layers))
        with self.assertRaises(PlainEDAError):
            shape_overrides.plan(
                (replace(valid, scope="ETCH/MISSING"),), self.units, Technology((), layers)
            )
        bad = (
            Settings()
            .document()
            .with_field(
                "shapes",
                Table((("overrides", Table((("ETCH/TOP", Table((("invented", True),))),))),)),
            )
        )
        with self.assertRaises(PlainEDAError):
            Settings.read(bad)

    def test_layer_hatch_patterns_preserve_native_ownership_boundaries(self):
        for index in (1, 2):
            fields = (f"line_width_{index}", f"line_spacing_{index}", f"line_angle_{index}")
            for omitted in fields:
                partial = {
                    field: D(0) if "angle" in field else D("0.1")
                    for field in fields
                    if field != omitted
                }
                controls = DynamicShapes(hatch=Hatch(**partial))
                source = ShapeOverride("ETCH/TOP", controls)
                with self.subTest(pattern=index, omitted=omitted):
                    with self.assertRaises(PlainEDAError) as caught:
                        shape_overrides.plan((source,), self.units, Technology((), ()))
                    diagnostic = caught.exception.diagnostic
                    self.assertEqual(diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
                    self.assertTrue(diagnostic.location.endswith(".hatch." + omitted))
                    self.assertIn(f"line_angle_{index}", diagnostic.remedy)
            complete = {field: D(0) if "angle" in field else D("0.1") for field in fields}
            source = ShapeOverride("ETCH/TOP", DynamicShapes(hatch=Hatch(**complete)))
            code = "\n".join(shape_overrides.plan((source,), self.units, Technology((), ())))
            self.assertIn(f"pedaParameter->xHatchLineAngle{index} = 0.0", code)
            self.assertNotIn(f"pedaParameter->xHatchLineAngle{3 - index} =", code)


if __name__ == "__main__":
    unittest.main()
