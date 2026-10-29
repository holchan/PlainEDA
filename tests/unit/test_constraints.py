"""Constraint boundaries reject ambiguous definitions and missing references."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, equal, load
from plaineda.core.values import EntityId, Units
from plaineda.footprint.constraints import Assignment, Constraints, Definition, Mode, Value
from plaineda.native.allegro import constraints as native_constraints
from plaineda.native.allegro.constraints import Decoded
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.support import temporary_directory


class ConstraintTests(unittest.TestCase):
    def test_native_electrical_csets_use_name_unless_an_external_owner_targets_them(self):
        definition = Definition(EntityId("constraint:authored-id"), "Electrical", "HIGH")
        state = Constraints((definition,))
        program = "\n".join(native_constraints.plan(state))

        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn('(setarray pedaEntities "constraint:authored-id" pedaConstraint)', program)

    def test_electrical_composite_value_is_refused_without_flattening(self):
        root = NativeObject(
            "root", Fields((("ecsets", (Foreign("ecset"),)),)), None
        )
        cset = NativeObject("ecset", Fields((("name", "TIMING"),)), None)
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, cset),
            (),
            (),
            (
                (
                    "electrical_constraints",
                    (
                        (
                            Foreign("ecset"),
                            "TIMING",
                            None,
                            (("Array_Formula", ("R=1", ("term", "VCORE"))),),
                        ),
                    ),
                ),
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            native_constraints.read(observed, Units("mm", 4))

        self.assertEqual(
            caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_UNCLASSIFIED"
        )
        self.assertEqual(caught.exception.diagnostic.location, "Array_Formula")

    def test_native_cset_readback_matches_name_and_returns_source_id_alias(self):
        expected_definition = Definition(
            EntityId("constraint:authored-id"), "Electrical", "HIGH", (Value("Rule", 3),)
        )
        actual_definition = Definition(
            EntityId("constraint:HIGH"), "Electrical", "HIGH", (Value("Rule", 3),)
        )
        expected = Constraints((expected_definition,))
        actual = Decoded(Constraints((actual_definition,)), ((actual_definition.id, "cset"),))
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (NativeObject("root", Fields(()), None),),
            (),
            (),
        )

        with patch("plaineda.native.allegro.constraints.read", return_value=actual):
            locators = native_constraints.verify(expected, observed, Units("mm", 4))

        self.assertEqual(locators, ((expected_definition.id, "cset"),))

    def test_roundtrip_preserves_sparse_zero_false_and_definition_assignment_ownership(self):
        definition = Definition(
            EntityId("constraint:physical"),
            "Physical",
            "PHYSICAL",
            (Value("width_min", D(0)), Value("allow_etch", False)),
        )
        state = Constraints(
            (definition,),
            (Assignment("net:supply", definition.id),),
            (Mode("Electrical", "Maximum_Via_Count", "off"),),
        )
        with temporary_directory() as directory:
            path = directory / "constraints.toml"
            path.write_text(dumps(state.document()), encoding="utf-8")
            self.assertTrue(equal(load(path), state.document()))
            self.assertEqual(Constraints.read(load(path)), state)

    def test_missing_reference_and_duplicate_family_assignment_are_rejected(self):
        first = Definition(EntityId("constraint:a"), "Electrical", "A")
        second = Definition(EntityId("constraint:b"), "Electrical", "B")
        with self.assertRaises(PlainEDAError):
            Constraints((), (Assignment("net:p", first.id),))
        with self.assertRaises(PlainEDAError):
            Constraints(
                (first, second), (Assignment("net:p", first.id), Assignment("net:p", second.id))
            )

    def test_definition_collision_and_duplicate_values_are_rejected(self):
        first = Definition(EntityId("constraint:a"), "Electrical", "A")
        with self.assertRaises(PlainEDAError):
            Constraints((first, first))
        with self.assertRaises(PlainEDAError):
            Constraints(
                (
                    Definition(
                        first.id,
                        "Electrical",
                        "A",
                        (Value("Impedance", D(5)), Value("Impedance", D(10))),
                    ),
                )
            )
