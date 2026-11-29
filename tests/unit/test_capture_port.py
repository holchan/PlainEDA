"""Exercise guarded engine workflows through a fake Capture port, without Cadence."""

import sys
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import capture_bindings
from plaineda.capture.ports import CapturePort as PortableCapturePort
from plaineda.capture.ports import SchematicObservation as PortableSchematicObservation
from plaineda.capture.report import record_runtime_failure
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture.flat import Observation as FlatObservation
from plaineda.native.capture.port import (
    CapturePort as NativeCapturePort,
)
from plaineda.native.capture.port import (
    NativeCapture,
    SchematicObservation,
    connect,
)
from plaineda.schematic import engine as schematic
from plaineda.symbol import engine as symbol
from tests.support import temporary_directory

BINDINGS = capture_bindings()


class FakeCapture:
    def __init__(
        self, value, *, failure="", changed=False, changed_number=False, after_observe=None
    ):
        self.value = value
        self.events = []
        self.failure = failure
        self.changed = changed
        self.changed_number = changed_number
        self.after_observe = after_observe

    def record(self, operation):
        self.events.append(operation)
        if operation == self.failure:
            raise PlainEDAError("FAKE_CAPTURE_REFUSAL", "Independent gate refused the result.")

    def plan_symbols(self, value, path):
        self.record("plan-symbols")
        path.write_bytes(b"constructed plan")
        self.value = value
        return value

    def materialize_symbols(self, value, plan, native, directory):
        self.record("write-symbols")
        native.write_bytes(b"materialized OLB")

    def observe_symbols(self, native, directory):
        self.record("observe-symbols")
        if not native.is_file():
            raise AssertionError("Observation must receive an actual materialized file")
        if self.after_observe:
            self.after_observe()
        if self.changed_number:
            first, *others = self.value.symbols
            mapping, *remaining = first.mappings
            position, _ = mapping.numbers[0]
            changed_mapping = replace(
                mapping, numbers=((position, "999"), *mapping.numbers[1:])
            )
            return replace(
                self.value,
                symbols=(replace(first, mappings=(changed_mapping, *remaining)), *others),
            )
        if self.changed:
            first, *others = self.value.symbols
            return replace(self.value, symbols=(replace(first, name="Changed"), *others))
        return self.value

    def plan_schematic(self, value, path):
        self.record("plan-schematic")
        path.write_bytes(b"constructed plan")
        self.value = value
        return value

    def materialize_schematic(self, value, plan, native, directory):
        self.record("write-schematic")
        native.write_bytes(b"materialized DSN")

    def observe_schematic(self, native, directory):
        self.record("observe-schematic")
        if not native.is_file():
            raise AssertionError("Observation must reopen an actual file")
        value = (
            replace(self.value, pages=(replace(self.value.pages[0], name="Changed"),))
            if self.changed
            else self.value
        )
        return SchematicObservation(value, Mock())

    def verify_topology(self, expected, observed):
        self.record("verify-topology")

    def verify_flat(self, expected, native, directory):
        self.record("verify-flat")


class CapturePortTests(unittest.TestCase):
    def test_symbol_engine_can_build_and_extract_through_a_fake_port(self):
        source = ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected)
        with temporary_directory() as root:
            native = root / "library.olb"
            symbol.build(
                source, native, root / "build-state", port, BINDINGS.symbol_projection
            )
            rebuilt = symbol.extract(
                native,
                root / "sources",
                root / "extract-state",
                port,
                BINDINGS.symbol_projection,
            )
            self.assertEqual(
                symbol.semantic_state(
                    symbol.load_collection(rebuilt).value,
                    projection=BINDINGS.symbol_projection,
                ),
                symbol.semantic_state(expected, projection=BINDINGS.symbol_projection),
            )
        self.assertEqual(
            port.events, ["plan-symbols", "write-symbols", "observe-symbols", "observe-symbols"]
        )

    def test_schematic_engine_keeps_both_independent_gates_after_materialization(self):
        source = ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        port = FakeCapture(schematic.load(source).value)
        with temporary_directory() as root:
            native = root / "design.dsn"
            schematic.build(
                source, native, root / "state", port, BINDINGS.schematic_projection
            )
            self.assertEqual(native.read_bytes(), b"materialized DSN")
        self.assertEqual(
            port.events,
            [
                "plan-schematic",
                "write-schematic",
                "observe-schematic",
                "verify-topology",
                "verify-flat",
            ],
        )

    def test_schematic_extraction_checks_topology_and_flat_before_publishing(self):
        source = ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        port = FakeCapture(schematic.load(source).value)
        with temporary_directory() as root:
            native = root / "source.dsn"
            native.write_bytes(b"original native work")
            extracted = schematic.extract(
                native,
                root / "sources",
                root / "state",
                port,
                BINDINGS.schematic_projection,
            )
            self.assertTrue(extracted.is_file())
            self.assertEqual(native.read_bytes(), b"original native work")
        self.assertEqual(port.events, ["observe-schematic", "verify-topology", "verify-flat"])

    def test_symbol_debug_runs_two_source_only_generations_before_publication(self):
        source = ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected)
        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            original = native.read_bytes()
            result = symbol.extract(
                native,
                root / "sources",
                root / "state",
                port,
                BINDINGS.symbol_projection,
                mode="debug",
            )
            self.assertTrue(result.is_file())
            self.assertEqual(native.read_bytes(), original)
            reports = tuple((root / "state" / "extraction-reports").glob("*.toml"))
            self.assertEqual(len(reports), 1)
            report = tomllib.loads(reports[0].read_text(encoding="utf-8"))
            self.assertEqual(report["mode"], "debug")
            self.assertEqual(report["operation_status"], "COMPLETED")
            self.assertTrue(report["canonical_source_published"])
            self.assertTrue(report["input_unchanged"])
            stages = {row["name"]: row["status"] for row in report["stages"]}
            for name in (
                "generation_1_source_only_build_reopen",
                "generation_1_independent_extract",
                "generation_1_source_comparison",
                "generation_2_source_only_build_reopen",
                "generation_2_independent_extract",
                "generation_2_source_comparison",
            ):
                self.assertEqual(stages[name], "PASS")

    def test_schematic_debug_runs_topology_checked_generations_before_publication(self):
        source = ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        expected = schematic.load(source).value
        port = FakeCapture(expected)
        with temporary_directory() as root:
            native = root / "source.dsn"
            native.write_bytes(b"original DSN")
            original = native.read_bytes()
            result = schematic.extract(
                native,
                root / "sources",
                root / "state",
                port,
                BINDINGS.schematic_projection,
                mode="debug",
            )
            self.assertTrue(result.is_file())
            self.assertEqual(native.read_bytes(), original)
            report = tomllib.loads(
                next((root / "state" / "extraction-reports").glob("*.toml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(report["operation_status"], "COMPLETED")
            stages = {row["name"]: row["status"] for row in report["stages"]}
            for name in (
                "native_topology_verification",
                "native_flat_verification",
                "generation_1_source_comparison",
                "generation_2_source_comparison",
            ):
                self.assertEqual(stages[name], "PASS")

    def test_capture_debug_failure_keeps_source_unpublished_and_reports_stage(self):
        source = ROOT / "docs/examples/symbol/blank/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected, failure="plan-symbols")
        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            with self.assertRaises(PlainEDAError) as caught:
                symbol.extract(
                    native,
                    root / "sources",
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    mode="debug",
                )
            self.assertFalse((root / "sources").exists())
            self.assertEqual(native.read_bytes(), b"original OLB")
            report_path = Path(caught.exception.diagnostic.report_path)
            report = tomllib.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["operation_status"], "FAILED")
            failed = [row for row in report["stages"] if row["status"] == "FAIL"]
            self.assertEqual(
                [row["name"] for row in failed], ["generation_1_source_only_build_reopen"]
            )

    def test_capture_runtime_timeout_report_measures_and_preserves_existing_output(self):
        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            destination = root / "sources"
            destination.mkdir()
            (destination / "collection.toml").write_text("previous", encoding="utf-8")
            report_path = root / "state" / "extraction-reports" / "timeout.toml"
            error = PlainEDAError("NATIVE_TIMEOUT", "Capture exceeded the selected timeout.")
            record_runtime_failure(
                report_path,
                native,
                destination,
                "symbol",
                "debug",
                error,
                replace=True,
                keep_previous=True,
            )
            report = tomllib.loads(report_path.read_text(encoding="utf-8"))
            stages = {row["name"]: row for row in report["stages"]}
            self.assertEqual(report["operation_status"], "BLOCKED")
            self.assertEqual(report["publication_status"], "PREVIOUS_GENERATION_PRESERVED")
            self.assertTrue(report["input_unchanged"])
            self.assertEqual(report["flags"], {"keep_previous": True, "replace": True})
            self.assertEqual(stages["capture_runtime_resolution"]["status"], "BLOCKED")
            self.assertEqual(stages["native_input_validation"]["status"], "NOT_RUN")
            self.assertEqual(
                (destination / "collection.toml").read_text(encoding="utf-8"), "previous"
            )

    def test_a_native_semantic_mismatch_preserves_the_previous_symbol_output(self):
        source = ROOT / "docs/examples/symbol/blank/symbol.toml"
        port = FakeCapture(symbol.load_collection(source).value, changed=True)
        with temporary_directory() as root:
            native = root / "library.olb"
            native.write_bytes(b"previous library")
            with self.assertRaises(PlainEDAError) as caught:
                symbol.build(
                    source,
                    native,
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SEMANTIC_MISMATCH")
            self.assertEqual(native.read_bytes(), b"previous library")

    def test_a_changed_physical_pin_number_preserves_the_previous_symbol_output(self):
        source = ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected, changed_number=True)
        with temporary_directory() as root:
            native = root / "library.olb"
            native.write_bytes(b"previous library")
            with self.assertRaises(PlainEDAError) as caught:
                symbol.build(
                    source,
                    native,
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SEMANTIC_MISMATCH")
            self.assertEqual(native.read_bytes(), b"previous library")

    def test_topology_and_flat_refusals_report_the_stage_and_preserve_previous_sources(self):
        source = ROOT / "docs/examples/schematic/blank/schematic.toml"
        for failure, stage in (
            ("verify-topology", "native_topology_verification"),
            ("verify-flat", "native_flat_verification"),
        ):
            port = FakeCapture(schematic.load(source).value, failure=failure)
            with self.subTest(failure=failure), temporary_directory() as root:
                native = root / "source.dsn"
                native.write_bytes(b"native work")
                destination = root / "sources"
                destination.mkdir()
                previous = destination / "schematic.toml"
                previous.write_text("previous source", encoding="utf-8")
                with self.assertRaises(PlainEDAError) as caught:
                    schematic.extract(
                        native,
                        destination,
                        root / "state",
                        port,
                        BINDINGS.schematic_projection,
                        replace=True,
                    )
                self.assertEqual(caught.exception.diagnostic.code, "FAKE_CAPTURE_REFUSAL")
                report = tomllib.loads(
                    Path(caught.exception.diagnostic.report_path).read_text(encoding="utf-8")
                )
                stages = {row["name"]: row["status"] for row in report["stages"]}
                self.assertEqual(stages[stage], "FAIL")
                self.assertEqual(report["publication_status"], "PREVIOUS_GENERATION_PRESERVED")
                self.assertEqual(previous.read_text(encoding="utf-8"), "previous source")
                self.assertEqual(native.read_bytes(), b"native work")

    def test_each_schematic_gate_can_refuse_publication_without_losing_previous_work(self):
        source = ROOT / "docs/examples/schematic/blank/schematic.toml"
        for failure in ("observe-schematic", "verify-topology", "verify-flat", "semantics"):
            port = FakeCapture(
                schematic.load(source).value, failure=failure, changed=failure == "semantics"
            )
            with self.subTest(failure=failure), temporary_directory() as root:
                native = root / "design.dsn"
                native.write_bytes(b"previous design")
                with self.assertRaises(PlainEDAError):
                    schematic.build(
                        source,
                        native,
                        root / "state",
                        port,
                        BINDINGS.schematic_projection,
                        replace=True,
                    )
                self.assertEqual(native.read_bytes(), b"previous design")
                if failure == "verify-topology":
                    self.assertNotIn("verify-flat", port.events)

    def test_source_change_during_observation_cannot_publish_a_stale_build(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_bytes((ROOT / "docs/examples/symbol/blank/symbol.toml").read_bytes())
            native = root / "library.olb"
            native.write_bytes(b"previous library")
            port = FakeCapture(
                symbol.load_collection(source).value,
                after_observe=lambda: source.write_bytes(b"# concurrent edit\n"),
            )
            with self.assertRaises(PlainEDAError) as caught:
                symbol.build(
                    source,
                    native,
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(native.read_bytes(), b"previous library")
            self.assertEqual(source.read_bytes(), b"# concurrent edit\n")

    def test_factory_discovers_one_runtime_and_passes_it_to_the_adapter(self):
        runtime = Mock()
        with patch(
            "plaineda.native.capture.port.Runtime.discover", return_value=runtime
        ) as discover:
            capture = connect(Path("selected-runtime"), 45)
        discover.assert_called_once_with(Path("selected-runtime"), 45)
        self.assertIsInstance(capture, NativeCapture)
        self.assertIs(capture.runtime, runtime)

    def test_native_import_path_reexports_the_portable_contract_and_observation(self):
        self.assertIs(PortableCapturePort, NativeCapturePort)
        self.assertIs(PortableSchematicObservation, SchematicObservation)

    def test_real_port_keeps_topology_and_flat_observation_failures_visible(self):
        value = schematic.load(ROOT / "docs/examples/schematic/blank/schematic.toml").value
        capture = NativeCapture(Mock())
        refusal = PlainEDAError("INDEPENDENT_MISMATCH", "Changed native connectivity.")
        with patch("plaineda.native.capture.port.topology.verify", side_effect=refusal):
            with self.assertRaises(PlainEDAError) as caught:
                capture.verify_topology(value, SchematicObservation(value, Mock()))
            self.assertIs(caught.exception, refusal)
        with (
            patch(
                "plaineda.native.capture.port.flat.observe",
                return_value=FlatObservation((), (), ()),
            ) as observe,
            patch("plaineda.native.capture.port.flat.verify", side_effect=refusal),
        ):
            with self.assertRaises(PlainEDAError) as caught:
                capture.verify_flat(value, Path("native.dsn"), Path("observation"))
            self.assertIs(caught.exception, refusal)
            observe.assert_called_once_with(
                Path("native.dsn"), capture.runtime, Path("observation")
            )
