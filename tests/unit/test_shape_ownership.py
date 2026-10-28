"""Equal local values require native changed-parent evidence, never deduplication.

The compact fixture retains original native records and actual marker witnesses
from an independently reopened, authored sparse-group design. TOP owns every
supported control; BOTTOM inherits the OUTER group's three sparse controls.
"""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps
from plaineda.core.values import Units
from plaineda.footprint.parameters import Settings
from plaineda.footprint.shape_parameters import Shapes
from plaineda.native.allegro import shape_overrides, shape_ownership
from plaineda.native.allegro.observation import Fields, read


class ShapeOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.observed = read(ROOT / "tests/fixtures/native/shape-group-ownership.sexp")
        self.units = Units("mm", 4)

    def inventory(self, key, value):
        return replace(
            self.observed,
            inventory=tuple(
                (name, value if name == key else old) for name, old in self.observed.inventory
            ),
        )

    def evidence(self, scope, key, transform):
        rows = dict(self.observed.inventory)[shape_ownership.INVENTORY]
        return self.inventory(
            shape_ownership.INVENTORY,
            tuple(
                (
                    name,
                    group,
                    tuple(
                        transform(field) if name == scope and field[0] == key else field
                        for field in fields
                    ),
                )
                for name, group, fields in rows
            ),
        )

    def assert_invalid(self, changed):
        with self.assertRaises(PlainEDAError) as caught:
            shape_overrides.read(changed, self.units)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SHAPE_INHERITANCE_UNCLASSIFIED")

    def test_native_witnesses_preserve_equal_locals_and_inheritance(self):
        masks = shape_ownership.local_fields(self.observed, ("TOP", "BOTTOM"))
        self.assertEqual(masks["TOP"], frozenset(shape_ownership.KEYS))
        self.assertEqual(masks["BOTTOM"], frozenset())
        overrides = shape_overrides.read(self.observed, self.units)
        rows = {row.scope: row for row in overrides}
        self.assertNotIn("ETCH/BOTTOM", rows)
        self.assertFalse(rows["OUTER"].dynamic.thermal_width.use_fixed_width)
        self.assertFalse(rows["ETCH/TOP"].dynamic.thermal_width.use_fixed_width)
        self.assertIsNone(rows["OUTER"].dynamic.thermal_width.fixed_width)
        self.assertEqual(rows["ETCH/TOP"].dynamic.thermal_width.fixed_width, D("0.0456"))
        controls = Settings(shapes=Shapes(overrides=overrides))
        self.assertEqual(Settings.read(controls.document()), controls)
        self.assertIn("[shapes.overrides.OUTER.thermal_width]", dumps(controls.document()))

    def test_changed_parent_evidence_is_required_and_claim_is_recomputed(self):
        for label, changed in (
            ("missing", self.evidence("TOP", "thermalWidthUseFixed", lambda f: (f[0], f[1], None))),
            (
                "unchanged marker",
                self.evidence(
                    "TOP", "thermalWidthUseFixed", lambda f: (f[0], f[1], ((None, None, None),))
                ),
            ),
            (
                "unchanged parent",
                self.evidence(
                    "TOP", "thermalWidthUseFixed", lambda f: (f[0], f[1], ((True, None, None),))
                ),
            ),
            (
                "wrong owner",
                self.evidence("TOP", "thermalWidthUseFixed", lambda f: (f[0], "INHERITED", f[2])),
            ),
            (
                "ambiguous child",
                self.evidence(
                    "TOP",
                    "thermalWidthOverSize",
                    lambda f: (f[0], f[1], ((D("0.0034"), D("0.0034"), D("0.99")),)),
                ),
            ),
            (
                "contradiction",
                self.evidence(
                    "TOP",
                    "thermalWidthUseFixed",
                    lambda f: (f[0], f[1], (*f[2], (True, True, True))),
                ),
            ),
        ):
            with self.subTest(case=label):
                self.assert_invalid(changed)

    def test_native_value_types_prevent_boolean_and_numeric_aliases(self):
        for label, key, witness in (
            ("integer boolean", "thermalWidthUseFixed", (1, 1, None)),
            ("numeric child boolean", "thermalWidthUseFixed", (True, True, 1)),
            ("boolean amount", "thermalWidthOverSize", (True, True, D("0.0123"))),
            ("nonfinite amount", "thermalWidthOverSize", (D("NaN"), D("NaN"), D("0.0123"))),
        ):
            with self.subTest(case=label):
                self.assert_invalid(
                    self.evidence("TOP", key, lambda f, witness=witness: (f[0], f[1], (witness,)))
                )
        selector = shape_overrides.PREFIX + "TOP"
        changed = replace(
            self.observed,
            parameters=tuple(
                (
                    name,
                    Fields(
                        tuple(
                            (key, 0 if key == "thermalWidthUseFixed" else value)
                            for key, value in fields.entries
                        )
                    ),
                )
                if name == selector
                else (name, fields)
                for name, fields in self.observed.parameters
            ),
        )
        self.assert_invalid(changed)

    def test_direct_verdicts_cannot_smuggle_marker_evidence(self):
        self.assert_invalid(
            self.evidence("TOP", "minAperture", lambda f: (f[0], f[1], ((D(1), D(1), D(1)),)))
        )
        self.assert_invalid(self.evidence("BOTTOM", "minAperture", lambda f: (f[0], f[1], ())))

    def test_ownership_census_is_closed_and_matches_physical_context(self):
        rows = dict(self.observed.inventory)[shape_ownership.INVENTORY]
        top, bottom = rows
        for label, value in (
            ("missing layer", (top,)),
            ("duplicate layer", (top, top)),
            ("wrong group", ((top[0], "cdn_inner_signal", top[2]), bottom)),
            ("missing field", ((top[0], top[1], top[2][1:]), bottom)),
            ("duplicate field", ((top[0], top[1], (*top[2], top[2][0])), bottom)),
            ("unknown field", ((top[0], top[1], (*top[2], ("mystery", "ABSENT", None))), bottom)),
        ):
            with self.subTest(case=label):
                self.assert_invalid(self.inventory(shape_ownership.INVENTORY, value))
        self.assert_invalid(self.inventory("xsection", ()))

    def test_independent_verifier_detects_changed_equal_local_presence(self):
        expected = shape_overrides.read(self.observed, self.units)
        changed = self.evidence(
            "TOP", "thermalWidthUseFixed", lambda f: (f[0], "INHERITED", ((True, True, True),))
        )
        with self.assertRaises(PlainEDAError) as caught:
            shape_overrides.verify(expected, changed, self.units)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PARAMETER_MISMATCH")


if __name__ == "__main__":
    unittest.main()
