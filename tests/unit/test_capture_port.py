"""Exercise guarded engine workflows through a fake Capture port, without Cadence."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture.port import NativeCapture, SchematicObservation, connect
from plaineda.schematic import engine as schematic
from plaineda.symbol import engine as symbol
from tests.support import temporary_directory


class FakeCapture:
    def __init__(self, value, *, failure="", changed=False, after_observe=None):
        self.value = value
        self.events = []
        self.failure = failure
        self.changed = changed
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
            symbol.build(source, native, root / "build-state", port)
            rebuilt = symbol.extract(native, root / "sources", root / "extract-state", port)
            self.assertEqual(
                symbol.semantic_state(symbol.load_collection(rebuilt).value),
                symbol.semantic_state(expected),
            )
        self.assertEqual(
            port.events, ["plan-symbols", "write-symbols", "observe-symbols", "observe-symbols"]
        )

    def test_schematic_engine_keeps_both_independent_gates_after_materialization(self):
        source = ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        port = FakeCapture(schematic.load(source).value)
        with temporary_directory() as root:
            native = root / "design.dsn"
            schematic.build(source, native, root / "state", port)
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
            extracted = schematic.extract(native, root / "sources", root / "state", port)
            self.assertTrue(extracted.is_file())
            self.assertEqual(native.read_bytes(), b"original native work")
        self.assertEqual(port.events, ["observe-schematic", "verify-topology", "verify-flat"])

    def test_a_native_semantic_mismatch_preserves_the_previous_symbol_output(self):
        source = ROOT / "docs/examples/symbol/blank/symbol.toml"
        port = FakeCapture(symbol.load_collection(source).value, changed=True)
        with temporary_directory() as root:
            native = root / "library.olb"
            native.write_bytes(b"previous library")
            with self.assertRaises(PlainEDAError) as caught:
                symbol.build(source, native, root / "state", port, replace=True)
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SEMANTIC_MISMATCH")
            self.assertEqual(native.read_bytes(), b"previous library")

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
                    schematic.build(source, native, root / "state", port, replace=True)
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
                symbol.build(source, native, root / "state", port, replace=True)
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

    def test_real_port_keeps_topology_and_flat_observation_failures_visible(self):
        value = schematic.load(ROOT / "docs/examples/schematic/blank/schematic.toml").value
        capture = NativeCapture(Mock())
        refusal = PlainEDAError("INDEPENDENT_MISMATCH", "Changed native connectivity.")
        with patch("plaineda.native.capture.port.topology.verify", side_effect=refusal):
            with self.assertRaises(PlainEDAError) as caught:
                capture.verify_topology(value, SchematicObservation(value, Mock()))
            self.assertIs(caught.exception, refusal)
        with (
            patch("plaineda.native.capture.port.flat.observe", return_value=Mock()) as observe,
            patch("plaineda.native.capture.port.flat.verify", side_effect=refusal),
        ):
            with self.assertRaises(PlainEDAError) as caught:
                capture.verify_flat(value, Path("native.dsn"), Path("observation"))
            self.assertIs(caught.exception, refusal)
            observe.assert_called_once_with(
                Path("native.dsn"), capture.runtime, Path("observation")
            )
