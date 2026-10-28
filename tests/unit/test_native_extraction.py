"""Public extraction keeps diagnostic publications and transaction journals disjoint."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.values import EntityId, Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class NativeExtractionTests(unittest.TestCase):
    def test_incomplete_dictionary_refuses_before_source_publication(self):
        with temporary_directory() as root:
            original = root / "original.dra"
            original.write_bytes(b"unchanged native input")
            state = root / "state"
            published = root / "published"
            canonical = sources()
            decoded = Decoded(canonical, (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()
            with (
                patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                patch("plaineda.native.allegro.extraction.metadata.read", return_value=None),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch("plaineda.native.allegro.extraction.build") as build,
                self.assertRaises(PlainEDAError) as caught,
            ):
                extract(original, published, state, runtime)
            self.assertEqual(
                caught.exception.diagnostic.code, "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED"
            )
            self.assertFalse(published.exists())
            self.assertEqual(original.read_bytes(), b"unchanged native input")
            runtime.run.assert_not_called()
            build.assert_not_called()
            status_files = tuple((state / "extractions").glob("*/extraction-status.toml"))
            self.assertEqual(len(status_files), 1)
            status = load(status_files[0])
            self.assertFalse(status.require("canonical_source_published"))

    def test_requested_unit_conversion_refuses_before_loss_or_publication(self):
        with temporary_directory() as root:
            original = root / "original.dra"
            original.write_bytes(b"unchanged native input")
            state = root / "state"
            published = root / "published"
            report = root / "reports/conversion.toml"
            canonical = Sources.empty(
                EntityId("footprint:conversion-test"), "Conversion test", Units("mm", 4)
            )
            decoded = Decoded(canonical, (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()
            with (
                patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                patch("plaineda.native.allegro.extraction.metadata.read", return_value=None),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.build") as build,
                self.assertRaises(PlainEDAError) as caught,
            ):
                extract(
                    original,
                    published,
                    state,
                    runtime,
                    unit="in",
                    accuracy=2,
                    report_output=report,
                )
            self.assertEqual(
                caught.exception.diagnostic.code, "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED"
            )
            self.assertFalse(published.exists())
            self.assertEqual(original.read_bytes(), b"unchanged native input")
            build.assert_not_called()
            status = load(report)
            self.assertEqual(status.require("requested_target_units"), "in")
            self.assertEqual(status.require("requested_target_accuracy"), 2)
            self.assertTrue(status.require("source_accuracy_preserved"))
            self.assertFalse(status.require("quantization_applied"))
            self.assertFalse(status.require("canonical_source_published"))
