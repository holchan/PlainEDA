"""Read-only queries address natural keys and structural records without authored IDs."""

import unittest

from plaineda.core.composition import field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table


class FieldSelectorTests(unittest.TestCase):
    def test_natural_field_and_structural_index_are_explicit(self):
        source = table(
            freeze(
                {
                    "components": [
                        {"refdes": "U1", "at": [10, 2]},
                        {"refdes": "U2", "at": [5, 3]},
                    ]
                }
            )
        )
        self.assertEqual(lookup(source, field_path("components[refdes=U1].at")), (10, 2))
        self.assertEqual(lookup(source, field_path("components[index=1].at")), (5, 3))
        self.assertIsNone(lookup(source, field_path("components[U1].at")))

    def test_no_fuzzy_repair_or_duplicate_selection(self):
        source = table(freeze({"nets": [{"name": "GND"}, {"name": "GND"}]}))
        self.assertIsNone(lookup(source, field_path("nets[name=gnd]")))
        with self.assertRaises(PlainEDAError):
            lookup(source, field_path("nets[name=GND]"))

    def test_missing_or_invalid_structural_index(self):
        source = table(freeze({"routes": [{"net": "GND"}]}))
        self.assertIsNone(lookup(source, field_path("routes[index=8]")))
        with self.assertRaises(PlainEDAError):
            lookup(source, field_path("routes[index=-1]"))

    def test_existing_id_selectors_keep_their_meaning(self):
        source = table(freeze({"symbols": [{"id": "definition.a", "name": "Display"}]}))
        self.assertEqual(lookup(source, field_path("symbols[definition.a].name")), "Display")

    def test_bare_native_values_keep_spaces_dots_and_balanced_brackets(self):
        source = table(freeze({"rows": [{"name": "A.B [1]", "value": "existing"}]}))
        self.assertEqual(lookup(source, field_path("rows[name=A.B [1]].value")), "existing")
        self.assertEqual(lookup(source, field_path('rows[name="A.B [1]"].value')), "existing")
        self.assertEqual(
            lookup(source, field_path(r'rows[name="A\u002eB \u005b1\u005d"].value')),
            "existing",
        )

    def test_unbounded_index_text_has_a_bounded_result(self):
        source = table(freeze({"routes": [{"net": "GND"}]}))
        self.assertIsNone(lookup(source, ("routes[index=" + "9" * 5000 + "]",)))
        self.assertEqual(
            lookup(source, ("routes[index=" + "0" * 5000 + "]",)), table(freeze({"net": "GND"}))
        )
