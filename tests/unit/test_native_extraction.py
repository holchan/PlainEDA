"""Public extraction keeps diagnostic publications and transaction journals disjoint."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, load
from plaineda.core.values import EntityId, Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class NativeExtractionTests(unittest.TestCase):
    def test_normal_mode_keeps_observation_and_audit_but_skips_debug_generations(self):
        with temporary_directory() as root:
            original = root / "r0402.dra"
            original.write_bytes(b"bounded fake native input")
            state = root / "state"
            published = root / "published"
            canonical = sources()
            decoded = Decoded(canonical, (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()

            class Audit:
                def document(self):
                    return Table()

                def require(self, diagnostics=""):
                    return None

            with (
                patch(
                    "plaineda.native.allegro.extraction.observe", return_value=observed
                ) as observe,
                patch("plaineda.native.allegro.extraction.metadata.read", return_value=None),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit", return_value=Audit()
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                patch(
                    "plaineda.native.allegro.extraction._require_complete_property_dictionary_discovery"
                ),
                patch("plaineda.native.allegro.extraction.build") as build,
            ):
                result = extract(original, published, state, runtime, mode="normal")

            self.assertTrue((published / "footprint.toml").is_file())
            self.assertEqual(result.root, published.resolve())
            self.assertEqual(observe.call_count, 2)  # input and fresh factory baseline
            runtime.run.assert_called_once()
            build.assert_not_called()
            run = next((state / "extractions").iterdir())
            self.assertFalse((run / "first.dra").exists())
            self.assertFalse((run / "second.dra").exists())
            self.assertFalse((run / "first-source-comparison.toml").exists())
            self.assertFalse((run / "second-source-comparison.toml").exists())

    def test_debug_mode_runs_both_isolated_source_generations(self):
        with temporary_directory() as root:
            original = root / "r0402.dra"
            original.write_bytes(b"bounded fake native input")
            state = root / "state"
            published = root / "published"
            decoded = Decoded(sources(), (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()

            class Audit:
                def document(self):
                    return Table()

                def require(self, diagnostics=""):
                    return None

            def fake_build(package, destination, proof_state, runtime, **kwargs):
                return SimpleNamespace(output=destination)

            with (
                patch(
                    "plaineda.native.allegro.extraction.observe", return_value=observed
                ) as observe,
                patch("plaineda.native.allegro.extraction.metadata.read", return_value=None),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit", return_value=Audit()
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                patch(
                    "plaineda.native.allegro.extraction._require_complete_property_dictionary_discovery"
                ),
                patch("plaineda.native.allegro.extraction.build", side_effect=fake_build) as build,
                patch("plaineda.native.allegro.extraction.verify", return_value=()),
                patch("plaineda.native.allegro.extraction.verification_report") as report,
            ):
                result = extract(original, published, state, runtime, mode="debug")

            self.assertTrue((published / "footprint.toml").is_file())
            self.assertEqual(result.root, published.resolve())
            self.assertEqual(observe.call_count, 4)  # input, baseline, and two independent opens
            self.assertEqual(build.call_count, 2)
            self.assertEqual(report.call_count, 2)
            first_output, second_output = (call.args[1] for call in build.call_args_list)
            self.assertEqual((first_output.name, second_output.name), ("first.dra", "second.dra"))
            self.assertNotEqual(first_output, second_output)

    def test_normal_refuses_when_step_or_via_audit_requires_missing_proof(self):
        for required_proof in ("step", "via"):
            with self.subTest(required_proof=required_proof), temporary_directory() as root:
                original = root / "input.dra"
                original.write_bytes(b"unchanged")
                state = root / "state"
                published = root / "published"
                base = sources()
                source_view = SimpleNamespace(
                    id=base.id,
                    name=base.name,
                    design=base.design,
                    units=base.units,
                    step=SimpleNamespace(models=(object(),) if required_proof == "step" else ()),
                    vias=(object(),) if required_proof == "via" else (),
                )
                decoded = SimpleNamespace(sources=source_view, locators=())
                observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
                runtime = Mock()
                authored = Mock()
                failure = PlainEDAError(
                    "NATIVE_PRESERVATION_UNAVAILABLE",
                    f"Missing independent {required_proof} proof.",
                )

                class Audit:
                    def __init__(self, error):
                        self.error = error

                    def document(self):
                        return Table()

                    def require(self, diagnostics=""):
                        raise self.error

                with (
                    patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                    patch("plaineda.native.allegro.extraction.metadata.read", return_value=None),
                    patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                    patch("plaineda.native.allegro.extraction.capture", return_value=()),
                    patch(
                        "plaineda.native.allegro.extraction.preservation.audit",
                        return_value=Audit(failure),
                    ),
                    patch(
                        "plaineda.native.allegro.extraction.convert_sources_units",
                        return_value=SimpleNamespace(sources=authored, report_document=Mock()),
                    ),
                    patch("plaineda.native.allegro.extraction._require_certified_target"),
                    patch(
                        "plaineda.native.allegro.extraction._require_complete_property_dictionary_discovery"
                    ),
                    patch("plaineda.native.allegro.extraction.build") as build,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    extract(original, published, state, runtime, mode="normal")

                self.assertIs(caught.exception, failure)
                self.assertEqual(
                    caught.exception.diagnostic.code, "NATIVE_PRESERVATION_UNAVAILABLE"
                )
                self.assertFalse(published.exists())
                self.assertEqual(original.read_bytes(), b"unchanged")
                build.assert_not_called()
                authored.write.assert_not_called()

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
