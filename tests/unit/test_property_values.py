"""Presence-only properties do not reinterpret false or numeric zero as deletion."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.composition import Composition, Edit, EditKind, resolve
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.footprint.properties import Assignment, Definition, validate_assignments
from plaineda.native.allegro.properties import assignments_plan


class PropertyValueTests(unittest.TestCase):
    def definition(self, data_type, *, minimum=None, maximum=None):
        return Definition("TEST", data_type, ("designs",), False, "", minimum, maximum)

    def test_boolean_presence_is_true_or_absent_and_false_is_rejected(self):
        definition = self.definition("BOOLEAN")
        present = Assignment("design", "test", True)
        validate_assignments((definition,), (present,))
        validate_assignments((definition,), ())
        self.assertIn("axlDBAddProp", assignments_plan((present,), (definition,))[-1])
        with self.assertRaises(PlainEDAError) as caught:
            Assignment("design", "TEST", False)
        self.assertEqual(caught.exception.diagnostic.code, "PROPERTY_BOOLEAN_FALSE")
        for invalid in (0, 1, "false"):
            with self.subTest(value=invalid), self.assertRaises(PlainEDAError):
                validate_assignments((definition,), (Assignment("design", "TEST", invalid),))

    def test_zero_is_a_numeric_assignment_and_type_and_range_are_shared(self):
        definition = self.definition("INTEGER", minimum=D(0), maximum=D(2))
        zero = Assignment("design", "TEST", 0)
        validate_assignments((definition,), (zero,))
        self.assertIn('"TEST" 0', assignments_plan((zero,), (definition,))[-1])
        for invalid in (True, "0", D("0.5"), 3):
            with self.subTest(value=invalid), self.assertRaises(PlainEDAError):
                validate_assignments((definition,), (Assignment("design", "TEST", invalid),))

    def test_design_root_assignment_requires_a_design_or_layout_target_class(self):
        allowed = Definition("DESIGN_NOTE", "STRING", ("layouts",), False, "", None, None)
        validate_assignments((allowed,), (Assignment("design", "DESIGN_NOTE", "note"),))

        pin_only = Definition("PIN_NOTE", "STRING", ("pins",), False, "", None, None)
        with self.assertRaises(PlainEDAError) as caught:
            validate_assignments((pin_only,), (Assignment("design", "PIN_NOTE", "note"),))

        self.assertEqual(caught.exception.diagnostic.code, "PROPERTY_TARGET_CLASS_MISMATCH")
        self.assertEqual(caught.exception.diagnostic.location, "PIN_NOTE")

    def test_composition_deletes_presence_without_a_false_value(self):
        initial = Table((("assignments", (Assignment("design", "TEST", True).document(),)),))
        deleted = resolve(
            Composition((Edit(EditKind.DELETE, ("assignments",)),)),
            Table(),
            lambda _: Table(),
            initial=initial,
        ).document
        self.assertIsNone(deleted.get("assignments"))
        self.assertEqual(
            initial.require("assignments"), (Assignment("design", "TEST", True).document(),)
        )


if __name__ == "__main__":
    unittest.main()
