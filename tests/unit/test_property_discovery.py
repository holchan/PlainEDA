"""Extraction reports the accepted hidden Property Dictionary completeness gap."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.native.allegro.extraction import _property_dictionary_completeness_fields
from plaineda.native.allegro.observation import read


class PropertyDiscoveryTests(unittest.TestCase):
    def test_hidden_string_id_gap_is_explicit_and_never_claims_full_fidelity(self):
        observed = read(ROOT / "tests/fixtures/native/properties.sexp")
        status = _property_dictionary_completeness_fields(observed)

        self.assertEqual(status["property_definition_discovery"], "PARTIAL")
        self.assertEqual(
            status["hidden_unused_property_dictionary_completeness"], "NOT_GUARANTEED"
        )
        self.assertEqual(
            status["extraction_fidelity_scope"], "OBSERVABLE_AND_REPRESENTABLE_FACTS"
        )
        self.assertFalse(status["full_fidelity_claimed"])
        inventory = dict(observed.inventory)
        self.assertEqual(
            status["observed_property_dictionary_count"],
            len(inventory.get("property_definitions", ())),
        )
        self.assertEqual(
            status["enumerated_user_name_count"],
            len(inventory.get("property_user", ())),
        )


if __name__ == "__main__":
    unittest.main()
