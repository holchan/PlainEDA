"""Extraction must fail closed when hidden property discovery is incomplete."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.values import Units
from plaineda.native.allegro.extraction import _require_complete_property_dictionary_discovery
from plaineda.native.allegro.observation import read
from tests.support import temporary_directory


class PropertyDiscoveryTests(unittest.TestCase):
    def test_hidden_string_id_gap_refuses_exact_extraction_and_preserves_observed_grid(self):
        observed = read(ROOT / "tests/fixtures/native/properties.sexp")
        with temporary_directory() as root:
            source = root / "original.dra"
            source.write_bytes(b"native source marker")
            destination = root / "canonical-source"
            report = root / "state/extraction-status.toml"
            with self.assertRaises(PlainEDAError) as caught:
                _require_complete_property_dictionary_discovery(
                    source, Units("mil", 5), Units("mm", 4), observed, report
                )
            self.assertEqual(
                caught.exception.diagnostic.code, "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED"
            )
            self.assertFalse(destination.exists())
            status = load(report)
            self.assertEqual(status.require("property_definition_discovery"), "NOT_CERTIFIED")
            self.assertEqual(status.require("hidden_string_id_discovery"), "INCOMPLETE")
            self.assertEqual(status.require("observed_units"), "mil")
            self.assertEqual(status.require("observed_accuracy"), 5)
            self.assertEqual(status.require("requested_target_units"), "mm")
            self.assertEqual(status.require("requested_target_accuracy"), 4)
            self.assertEqual(status.require("source_accuracy_preserved"), True)
            self.assertEqual(status.require("quantization_applied"), False)
            self.assertEqual(status.require("canonical_source_published"), False)


if __name__ == "__main__":
    unittest.main()
