"""Native success cannot bypass independent Board semantics or publication guards."""

import unittest
from dataclasses import replace
from decimal import Decimal

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.capabilities import Feature, Gate, Profile, Status
from plaineda.board.ports import BoardObservation, UnknownPersistent
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, sequence, table
from plaineda.core.document import load as load_document
from plaineda.core.values import Units
from tests.support import temporary_directory


class FakePort:
    def __init__(self, board: m.Board):
        self.board = board
        self.reopened_board: m.Board | None = None
        self.profile = Profile(
            "fake", tuple(Gate(feature, Status.SUPPORTED, "Fixture") for feature in Feature)
        )
        self.calls: list[str] = []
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
        return BoardObservation(
            self.board if self.reopened_board is None else self.reopened_board,
            self.observed_profile,
            self.unknowns,
        )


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

    def test_unit_conversion_reopen_uses_postconversion_board_for_validation(self):
        with temporary_directory() as root:
            artifact = root / "board.toml"
            artifact.write_text(dumps(source.blank()), encoding="utf-8")
            port = FakePort(source.load(artifact).value)
            original = replace(
                port.board,
                units=Units("mil", 3),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("1.115")),)
                ),
            )
            post_conversion = replace(
                original,
                units=Units("mm", 4),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("0.0283")),)
                ),
            )
            port.board = original
            port.reopened_board = post_conversion
            native = root / "original.brd"
            native.write_bytes(b"native-input")
            source_bytes = native.read_bytes()
            report_path = root / "conversion-report.toml"

            converted_path = engine.extract(
                native,
                root / "converted",
                root / "state",
                port,
                unit="mm",
                accuracy=4,
                report_output=report_path,
            )

            converted = source.load(converted_path).value
            self.assertEqual(converted.units, Units("mm", 4))
            self.assertEqual(converted.technology.layers[0].width, Decimal("0.0283"))
            self.assertEqual(native.read_bytes(), source_bytes)
            self.assertEqual(
                port.calls,
                ["inspect", "materialize", "reopen", "materialize", "reopen"],
            )
            report_row = table(sequence(load_document(report_path).require("conversions"))[0])
            self.assertEqual(report_row.require("observed"), Decimal("1.115"))
            self.assertEqual(report_row.require("observed_unit"), "mil")
            self.assertEqual(report_row.require("emitted"), Decimal("0.0283"))
            self.assertEqual(report_row.require("emitted_unit"), "mm")
            self.assertEqual(report_row.require("difference_mm"), Decimal("0.000021"))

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
