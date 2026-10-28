"""Native success cannot bypass independent Board semantics or publication guards."""

import unittest
from dataclasses import replace

from plaineda.board import engine, source
from plaineda.board.capabilities import Feature, Gate, Profile, Status
from plaineda.board.ports import BoardObservation, UnknownPersistent
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps
from plaineda.core.values import Units
from tests.support import temporary_directory


class FakePort:
    def __init__(self, board):
        self.board = board
        self.profile = Profile(
            "fake", tuple(Gate(feature, Status.SUPPORTED, "Fixture") for feature in Feature)
        )
        self.calls = []
        self.unknowns = ()
        self.mutate = lambda: None
        self.observed_profile = "fake"

    def materialize(self, plan, staging):
        self.calls.append("materialize")
        self.mutate()
        path = staging / "result.brd"
        path.write_bytes(b"fake-native-success")
        return path

    def inspect_native(self, native, staging):
        self.calls.append("inspect")
        self.inspected = native
        return BoardObservation(self.board, self.observed_profile, self.unknowns)

    def observe_reopened(self, native, staging):
        self.calls.append("reopen")
        return BoardObservation(self.board, self.observed_profile, self.unknowns)


class BoardEngineTests(unittest.TestCase):
    def prepare(self, root):
        artifact = root / "board.toml"
        artifact.write_text(dumps(source.blank()), encoding="utf-8")
        return artifact, FakePort(source.load(artifact).value)

    def test_build_requires_independent_reopen(self):
        with temporary_directory() as root:
            artifact, port = self.prepare(root)
            output = engine.build(artifact, root / "out.brd", root / "state", port)
            self.assertEqual(output.read_bytes(), b"fake-native-success")
            self.assertEqual(port.calls, ["materialize", "reopen"])

    def test_successful_native_call_with_wrong_units_preserves_existing_output(self):
        with temporary_directory() as root:
            artifact, port = self.prepare(root)
            port.board = replace(port.board, units=Units("mil", 3))
            output = root / "out.brd"
            output.write_bytes(b"previous-design")
            with self.assertRaises(PlainEDAError) as caught:
                engine.build(artifact, output, root / "state", port, replace=True)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_SEMANTIC_MISMATCH")
            self.assertEqual(output.read_bytes(), b"previous-design")

    def test_changed_source_during_native_build_preserves_output(self):
        with temporary_directory() as root:
            artifact, port = self.prepare(root)
            port.mutate = lambda: artifact.write_text(
                dumps(source.blank("Edited")), encoding="utf-8"
            )
            output = root / "out.brd"
            output.write_bytes(b"previous-design")
            with self.assertRaises(PlainEDAError) as caught:
                engine.build(artifact, output, root / "state", port, replace=True)
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(output.read_bytes(), b"previous-design")

    def test_unknown_reopened_property_is_fatal(self):
        with temporary_directory() as root:
            artifact, port = self.prepare(root)
            port.unknowns = (
                UnknownPersistent("design", "property", "Persistent property unclassified."),
            )
            with self.assertRaises(PlainEDAError) as caught:
                engine.build(artifact, root / "out.brd", root / "state", port)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNKNOWN_PERSISTENT_PROPERTY")
            self.assertFalse((root / "out.brd").exists())

    def test_profile_mismatch_cannot_publish(self):
        with temporary_directory() as root:
            artifact, port = self.prepare(root)
            port.observed_profile = "other-runtime"
            with self.assertRaises(PlainEDAError) as caught:
                engine.build(artifact, root / "out.brd", root / "state", port)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_PROFILE_MISMATCH")

    def test_missing_capability_refuses_before_native_mutation_or_staging(self):
        with temporary_directory() as root:
            artifact, port = self.prepare(root)
            port.profile = Profile("empty-profile", ())
            with self.assertRaises(PlainEDAError) as caught:
                engine.build(artifact, root / "out.brd", root / "state", port)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_CAPABILITY")
            self.assertEqual(port.calls, [])
            self.assertFalse((root / "state").exists())

    def test_extract_uses_isolated_native_and_source_survives_original_removal(self):
        with temporary_directory() as root:
            _, port = self.prepare(root)
            native = root / "input.brd"
            native.write_bytes(b"native-input")
            extracted = engine.extract(native, root / "extracted", root / "state", port)
            self.assertNotEqual(port.inspected, native)
            self.assertEqual(native.read_bytes(), b"native-input")
            native.unlink()
            port.calls.clear()
            engine.build(extracted, root / "first.brd", root / "state", port)
            again = engine.extract(root / "first.brd", root / "second", root / "state", port)
            engine.build(again, root / "second.brd", root / "state", port)
            self.assertEqual(extracted.read_bytes(), again.read_bytes())

    def test_unknown_attachment_refuses_extraction_without_replacing_source(self):
        with temporary_directory() as root:
            _, port = self.prepare(root)
            native = root / "input.brd"
            native.write_bytes(b"native-input")
            destination = root / "existing"
            destination.mkdir()
            (destination / "authored.txt").write_text("keep", encoding="utf-8")
            port.unknowns = (
                UnknownPersistent("attachment", "attachment", "Unclassified payload."),
            )
            with self.assertRaises(PlainEDAError) as caught:
                engine.extract(native, destination, root / "state", port, replace=True)
            self.assertEqual(
                caught.exception.diagnostic.code, "BOARD_UNKNOWN_PERSISTENT_ATTACHMENT"
            )
            self.assertEqual(caught.exception.diagnostic.location, "attachment")
            self.assertEqual(native.read_bytes(), b"native-input")
            self.assertEqual((destination / "authored.txt").read_text(encoding="utf-8"), "keep")

    def test_special_feature_gates_have_specific_diagnostics(self):
        expected = {
            Feature.MODULE: "BOARD_UNSUPPORTED_MODULE_OCCURRENCE",
            Feature.VIA_STRUCTURE: "BOARD_UNCERTIFIED_VIASTRUCTURE",
            Feature.DYNAMIC_FILLET: "BOARD_UNSUPPORTED_DYNAMIC_FILLET_REGENERATION",
        }
        for feature, code in expected.items():
            with self.subTest(feature=feature), self.assertRaises(PlainEDAError) as caught:
                Profile("production", ()).require((feature,))
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_profile_rejects_duplicate_gates(self):
        gate = Gate(Feature.BLANK, Status.SUPPORTED, "Fixture")
        with self.assertRaises(PlainEDAError):
            Profile("bad", (gate, gate))
