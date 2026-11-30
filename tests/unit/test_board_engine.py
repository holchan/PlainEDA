"""Native success cannot bypass independent Board semantics or publication guards."""

import os
import subprocess
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from plaineda.application import Context, ExtractRequest
from plaineda.board import application as board_application
from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.capabilities import Feature, Gate, Profile, Status
from plaineda.board.ports import BoardObservation, UnknownPersistent
from plaineda.core.constraints import ConstraintRuleValue, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, sequence, table
from plaineda.core.document import load as load_document
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.project import load_project, resolve_project
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.core.workspace import initialize_workspace
from plaineda.native.allegro.board.port import PROFILE as BOARD_PROFILE
from plaineda.native.allegro.board.port import preflight
from tests.fixtures.board_components_regions import (
    _rectangle_bounds,
    two_component_region_board,
    two_component_routed_region_board,
)
from tests.fixtures.board_real_components import real_component_region_board
from tests.native.test_board_regions import (
    _region_board,
    _two_region_class_board,
    _two_region_geometry_board,
)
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
        self.materialize_error: PlainEDAError | None = None
        self.observed_profile = "fake"

    def preflight(self, board: m.Board) -> None:
        return None

    def materialize(self, plan, staging):
        self.calls.append("materialize")
        if self.materialize_error is not None:
            raise self.materialize_error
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
        staging.mkdir(parents=True, exist_ok=True)
        (staging / "observation.sexp").write_text("observed", encoding="utf-8")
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

    def prepare_debug_profile_native(self, root):
        authored = root / "authored"
        authored.mkdir()
        artifact = source.write_source(_region_board(), authored / "board.toml")
        port = FakePort(source.load(artifact).value)
        port.profile = BOARD_PROFILE
        port.observed_profile = BOARD_PROFILE.name
        native = root / "input.brd"
        native.write_bytes(b"board-native-input")
        return native, port

    @staticmethod
    def generic_csets_board() -> m.Board:
        example = (
            Path(__file__).parents[2]
            / "docs"
            / "examples"
            / "board"
            / "generic-csets"
            / "board.toml"
        )
        loaded = source.load(example).value
        board = source.from_data(source.data(loaded))
        csets = tuple(
            replace(
                cset,
                rules=(*cset.rules, ConstraintRuleValue("width_max", Decimal("0"))),
            )
            if cset.family == "physical" and cset.name == "POWER"
            else cset
            for cset in board.constraints.csets
        )
        return replace(board, constraints=replace(board.constraints, csets=csets))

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

    def test_standalone_module_definition_refuses_before_native_mutation_or_publication(self):
        with temporary_directory() as root:
            board = m.Board(
                EntityId("blank-board"),
                "BlankBoard",
                Units("mm", 4),
                module_definitions=(m.ModuleDefinition(EntityId("module")),),
            )
            artifact = source.write_source(board, root / "board.toml")
            port = FakePort(board)
            port.profile = BOARD_PROFILE

            with self.assertRaises(PlainEDAError) as caught:
                engine.build(artifact, root / "out.brd", root / "state", port)

            self.assertEqual(
                caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_MODULE_DEFINITION"
            )
            self.assertEqual(port.calls, [])
            self.assertFalse((root / "out.brd").exists())
            self.assertFalse((root / "state").exists())

    def test_extract_uses_isolated_native_and_source_survives_original_removal(self):
        with temporary_directory() as root:
            _, port = self.prepare(root)
            native = root / "input.brd"
            native.write_bytes(b"native-input")
            extracted = engine.extract(native, root / "extracted", root / "state", port)
            self.assertNotEqual(port.inspected, native)
            self.assertEqual(native.read_bytes(), b"native-input")
            self.assertEqual(port.calls, ["inspect"])
            normal_report = next((root / "state" / "extraction-reports").glob("*.toml"))
            normal_status = load_document(normal_report)
            normal_stages = {
                table(item).require("name"): table(item)
                for item in sequence(normal_status.require("stages"))
            }
            self.assertEqual(normal_status.require("mode"), "normal")
            self.assertEqual(normal_status.require("operation_status"), "COMPLETED")
            self.assertEqual(normal_stages["generation_1_materialize"].require("status"), "NOT_RUN")
            self.assertEqual(
                normal_stages["generation_1_materialize"].require("reason"),
                "normal_mode_skips_debug_proof",
            )
            native.unlink()
            port.calls.clear()
            engine.build(extracted, root / "first.brd", root / "state", port)
            again = engine.extract(root / "first.brd", root / "second", root / "state", port)
            engine.build(again, root / "second.brd", root / "state", port)
            self.assertEqual(extracted.read_bytes(), again.read_bytes())

    def test_extract_preserves_explicit_zero_cset_rule_and_ignores_definition_order(self):
        with temporary_directory() as root:
            board = self.generic_csets_board()
            board = replace(
                board,
                constraints=replace(
                    board.constraints,
                    csets=tuple(reversed(board.constraints.csets)),
                ),
            )
            native = root / "input.brd"
            native.write_bytes(b"original-board-bytes")
            port = FakePort(board)

            published = engine.extract(native, root / "extracted", root / "state", port)

            restored = source.load(published).value
            power = next(
                cset
                for cset in restored.constraints.csets
                if cset.family == "physical" and cset.name == "POWER"
            )
            rules = {rule.name: rule.value for rule in power.rules}
            self.assertEqual(rules["width_min"], Decimal("0.2"))
            self.assertEqual(rules["width_max"], Decimal("0"))
            self.assertEqual(native.read_bytes(), b"original-board-bytes")

    def test_staged_source_write_refuses_when_it_drops_an_explicit_zero_cset_rule(self):
        with temporary_directory() as root:
            board = self.generic_csets_board()
            native = root / "input.brd"
            native.write_bytes(b"original-board-bytes")
            destination = root / "existing-source"
            destination.mkdir()
            previous = destination / "previous.txt"
            previous.write_bytes(b"previous source bytes")
            destination_digest = content_digest(destination)
            original_writer = engine.write_source
            missing_width_max = replace(
                board,
                constraints=replace(
                    board.constraints,
                    csets=tuple(
                        replace(
                            cset,
                            rules=tuple(rule for rule in cset.rules if rule.name != "width_max"),
                        )
                        if cset.family == "physical" and cset.name == "POWER"
                        else cset
                        for cset in board.constraints.csets
                    ),
                ),
            )
            self.assertEqual(engine.compare(board, missing_width_max), ())

            def omit_power_width_max(candidate, path, **kwargs):
                return original_writer(missing_width_max, path, **kwargs)

            with (
                patch.object(engine, "write_source", side_effect=omit_power_width_max),
                self.assertRaises(PlainEDAError) as caught,
            ):
                engine.extract(
                    native,
                    destination,
                    root / "state",
                    FakePort(board),
                    replace=True,
                )

            self.assertEqual(
                caught.exception.diagnostic.code, "BOARD_CANONICAL_ROUNDTRIP_MISMATCH"
            )
            self.assertIn("physical.POWER.rules.width_max", caught.exception.diagnostic.location)
            self.assertEqual(content_digest(destination), destination_digest)
            self.assertEqual(native.read_bytes(), b"original-board-bytes")

    def test_source_generations_reject_common_rule_rewritten_as_closed_layer_scope(self):
        for generation in (1, 2):
            with self.subTest(generation=generation), temporary_directory() as root:
                board = _two_region_class_board()
                self.assertEqual(
                    board.technology.effective_stackups[0].layers, ("TOP", "BOTTOM")
                )
                selected_cset = next(
                    cset
                    for cset in board.constraints.csets
                    if cset.family == "physical" and cset.name == "REGION_PHYSICAL_A"
                )
                width_min = next(rule for rule in selected_cset.rules if rule.name == "width_min")
                self.assertEqual(width_min.value, Decimal("0.2"))
                native = root / "input.brd"
                native.write_bytes(b"original-board-bytes")
                destination = root / "existing-source"
                destination.mkdir()
                previous = destination / "previous.txt"
                previous.write_bytes(b"previous source bytes")
                destination_digest = content_digest(destination)
                port = FakePort(board)
                port.profile = BOARD_PROFILE
                port.observed_profile = BOARD_PROFILE.name
                original_writer = source.write_source
                writer_calls = 0

                def close_scope_after_write(
                    candidate,
                    path,
                    _generation=generation,
                    _width_min=width_min,
                    _original_writer=original_writer,
                    **kwargs,
                ):
                    nonlocal writer_calls
                    writer_calls += 1
                    if writer_calls == _generation:
                        csets = tuple(
                            replace(
                                cset,
                                rules=tuple(
                                    rule for rule in cset.rules if rule.name != "width_min"
                                ),
                                layers=(CSetLayerGroup(("TOP", "BOTTOM"), (_width_min,)),),
                            )
                            if cset.family == "physical" and cset.name == "REGION_PHYSICAL_A"
                            else cset
                            for cset in candidate.constraints.csets
                        )
                        scoped_candidate = replace(
                            candidate,
                            constraints=replace(candidate.constraints, csets=csets),
                        )
                        self.assertEqual(engine.compare(candidate, scoped_candidate), ())
                        candidate = scoped_candidate
                    return _original_writer(candidate, path, **kwargs)

                with (
                    patch.object(source, "write_source", side_effect=close_scope_after_write),
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    engine.extract(
                        native,
                        destination,
                        root / "state",
                        port,
                        mode="debug",
                        replace=True,
                    )

                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_SOURCE_GENERATION_MISMATCH"
                )
                self.assertIn("REGION_PHYSICAL_A", caught.exception.diagnostic.location)
                self.assertEqual(writer_calls, generation)
                self.assertEqual(content_digest(destination), destination_digest)
                self.assertEqual(native.read_bytes(), b"original-board-bytes")

    def test_extract_does_not_report_success_after_unexpected_native_inspection_error(self):
        class BrokenInspectionPort(FakePort):
            def inspect_native(self, native, staging):
                raise ValueError("inspect_native exploded before returning an observation")

        with temporary_directory() as root:
            authored = root / "authored"
            authored.mkdir()
            authored_source = authored / "board.toml"
            authored_source.write_text(dumps(source.blank()), encoding="utf-8")
            port = BrokenInspectionPort(source.load(authored_source).value)

            native = root / "input.brd"
            native.write_bytes(b"original-native")
            destination = root / "extracted"
            destination.mkdir()
            previous = destination / "previous-generation.txt"
            previous.write_bytes(b"preserve-existing-source")
            state = root / "state"
            report = state / "extraction-reports" / "inspection-failure.toml"

            with self.assertRaises(PlainEDAError) as caught:
                engine.extract(
                    native,
                    destination,
                    state,
                    port,
                    replace=True,
                    operation_report_output=report,
                )

            self.assertEqual(caught.exception.diagnostic.code, "BOARD_EXTRACTION_FAILED")
            self.assertEqual(caught.exception.diagnostic.location, "native_observation")
            self.assertEqual(caught.exception.diagnostic.report_path, str(report))
            self.assertIsInstance(caught.exception.__cause__, ValueError)
            self.assertEqual(
                str(caught.exception.__cause__),
                "inspect_native exploded before returning an observation",
            )
            self.assertEqual(native.read_bytes(), b"original-native")
            self.assertEqual(previous.read_bytes(), b"preserve-existing-source")
            self.assertFalse((destination / "board.toml").exists())
            recorded = load_document(report)
            self.assertEqual(recorded.require("operation_status"), "FAILED")
            self.assertEqual(recorded.require("error_code"), "ValueError")
            self.assertFalse(recorded.require("canonical_source_published"))
            self.assertEqual(
                recorded.require("publication_status"), "PREVIOUS_GENERATION_PRESERVED"
            )
            stages = {
                table(item).require("name"): table(item)
                for item in sequence(recorded.require("stages"))
            }
            self.assertEqual(stages["native_observation"].require("status"), "FAIL")
            self.assertEqual(stages["native_observation"].require("error_type"), "ValueError")

    def test_extract_propagates_keyboard_interrupt_after_recording_inconclusive_operation(self):
        class InterruptedInspectionPort(FakePort):
            def inspect_native(self, native, staging):
                raise KeyboardInterrupt()

        with temporary_directory() as root:
            authored = root / "authored"
            authored.mkdir()
            authored_source = authored / "board.toml"
            authored_source.write_text(dumps(source.blank()), encoding="utf-8")
            port = InterruptedInspectionPort(source.load(authored_source).value)
            native = root / "input.brd"
            native.write_bytes(b"original-native")
            destination = root / "extracted"
            state = root / "state"
            report = state / "extraction-reports" / "inspection-interrupted.toml"

            with self.assertRaises(KeyboardInterrupt):
                engine.extract(
                    native,
                    destination,
                    state,
                    port,
                    operation_report_output=report,
                )

            self.assertEqual(native.read_bytes(), b"original-native")
            self.assertFalse(destination.exists())
            recorded = load_document(report)
            self.assertEqual(recorded.require("operation_status"), "INCONCLUSIVE")
            self.assertFalse(recorded.require("canonical_source_published"))
            stages = {
                table(item).require("name"): table(item)
                for item in sequence(recorded.require("stages"))
            }
            self.assertEqual(stages["native_observation"].require("status"), "BLOCKED")

    def test_debug_runs_two_source_only_generations_and_records_their_observations(self):
        with temporary_directory() as root:
            native, port = self.prepare_debug_profile_native(root)
            report = root / "state" / "extraction-reports" / "debug.toml"
            input_digest = content_digest(native)

            output = engine.extract(
                native,
                root / "extracted",
                root / "state",
                port,
                mode="debug",
                operation_report_output=report,
            )

            self.assertTrue(output.is_file())
            self.assertEqual(
                port.calls, ["inspect", "materialize", "reopen", "materialize", "reopen"]
            )
            self.assertEqual(content_digest(native), input_digest)
            recorded = load_document(report)
            self.assertEqual(recorded.require("operation_status"), "COMPLETED")
            self.assertTrue(recorded.require("canonical_source_published"))
            self.assertEqual(recorded.require("input_digest_before"), input_digest)
            self.assertEqual(recorded.require("input_digest_after"), input_digest)
            stages = {
                table(item).require("name"): table(item)
                for item in sequence(recorded.require("stages"))
            }
            for name in (
                "generation_1_source_write",
                "generation_1_materialize",
                "generation_1_reopen",
                "generation_1_semantic_compare",
                "generation_2_source_generation",
                "generation_2_materialize",
                "generation_2_reopen",
                "generation_2_semantic_compare",
                "canonical_source_publication",
            ):
                with self.subTest(stage=name):
                    self.assertEqual(stages[name].require("status"), "PASS")
            proof = Path(recorded.require("proof_directory"))
            self.assertTrue((proof / "generation-1-source" / "board.toml").is_file())
            self.assertTrue((proof / "generation-1" / "materialize" / "result.brd").is_file())
            self.assertTrue((proof / "generation-1" / "reopen").is_dir())
            self.assertTrue((proof / "generation-2-source" / "board.toml").is_file())
            self.assertTrue((proof / "generation-2" / "materialize" / "result.brd").is_file())
            self.assertTrue((proof / "generation-2" / "reopen").is_dir())

    def test_debug_timeout_preserves_original_and_previous_publication_with_not_run_stages(self):
        with temporary_directory() as root:
            native, port = self.prepare_debug_profile_native(root)
            port.materialize_error = PlainEDAError("NATIVE_TIMEOUT", "native operation timed out")
            destination = root / "existing"
            destination.mkdir()
            (destination / "previous.toml").write_text("previous", encoding="utf-8")
            previous_digest = content_digest(destination)
            input_digest = content_digest(native)
            report = root / "state" / "extraction-reports" / "debug.toml"

            with self.assertRaises(PlainEDAError) as caught:
                engine.extract(
                    native,
                    destination,
                    root / "state",
                    port,
                    replace=True,
                    mode="debug",
                    operation_report_output=report,
                )

            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_TIMEOUT")
            self.assertEqual(caught.exception.diagnostic.report_path, str(report))
            self.assertEqual(content_digest(native), input_digest)
            self.assertEqual(content_digest(destination), previous_digest)
            recorded = load_document(report)
            self.assertEqual(recorded.require("operation_status"), "INCONCLUSIVE")
            self.assertFalse(recorded.require("canonical_source_published"))
            self.assertEqual(
                recorded.require("publication_status"), "PREVIOUS_GENERATION_PRESERVED"
            )
            stages = {
                table(item).require("name"): table(item)
                for item in sequence(recorded.require("stages"))
            }
            self.assertEqual(stages["generation_1_materialize"].require("status"), "BLOCKED")
            self.assertEqual(stages["generation_1_reopen"].require("status"), "NOT_RUN")
            self.assertEqual(stages["canonical_source_publication"].require("status"), "NOT_RUN")

    def assert_debug_failure_preserves_previous_publication(
        self,
        root: Path,
        native: Path,
        port: FakePort,
        *,
        expected_code: str,
        expected_status: str,
        failed_stage: str,
        stage_status: str,
        input_unchanged: bool = True,
    ) -> None:
        destination = root / "existing-source"
        destination.mkdir()
        previous = destination / "previous-generation.txt"
        previous.write_text("preserve this generation", encoding="utf-8")
        previous_digest = content_digest(destination)
        input_digest = content_digest(native)
        report = root / "state" / "extraction-reports" / "debug-failure.toml"

        with self.assertRaises(PlainEDAError) as caught:
            engine.extract(
                native,
                destination,
                root / "state",
                port,
                replace=True,
                mode="debug",
                operation_report_output=report,
            )

        self.assertEqual(caught.exception.diagnostic.code, expected_code)
        self.assertEqual(content_digest(destination), previous_digest)
        self.assertEqual(content_digest(native) == input_digest, input_unchanged)
        self.assertFalse((destination / "board.toml").exists())
        recorded = load_document(report)
        self.assertEqual(recorded.require("operation_status"), expected_status)
        self.assertEqual(recorded.require("publication_status"), "PREVIOUS_GENERATION_PRESERVED")
        self.assertFalse(recorded.require("canonical_source_published"))
        self.assertEqual(recorded.require("input_unchanged"), input_unchanged)
        stages = {
            table(item).require("name"): table(item)
            for item in sequence(recorded.require("stages"))
        }
        self.assertEqual(stages[failed_stage].require("status"), stage_status)

    def test_debug_generation_failures_and_input_changes_never_publish_partial_sources(self):
        class FailFirstMaterializePort(FakePort):
            def materialize(self, plan, staging):
                self.calls.append("materialize")
                raise ValueError("generation one failed before producing a native file")

        class TimeoutSecondMaterializePort(FakePort):
            def __init__(self, board):
                super().__init__(board)
                self.materializations = 0

            def materialize(self, plan, staging):
                self.materializations += 1
                if self.materializations == 2:
                    self.calls.append("materialize")
                    raise PlainEDAError("NATIVE_TIMEOUT", "generation two timed out")
                return super().materialize(plan, staging)

        class FailFirstReopenPort(FakePort):
            def observe_reopened(self, native, staging):
                self.calls.append("reopen")
                raise ValueError("generation one reopen failed")

        class DivergentReopenPort(FakePort):
            def __init__(self, board):
                super().__init__(board)
                self.reopened_board = replace(board, units=Units("mil", 4))

        class ChangedInputPort(FakePort):
            def __init__(self, board, native):
                super().__init__(board)
                self.native = native

            def materialize(self, plan, staging):
                result = super().materialize(plan, staging)
                self.native.write_bytes(b"changed externally during the debug proof")
                return result

        cases = (
            (
                "generation_one_exception",
                FailFirstMaterializePort,
                "BOARD_EXTRACTION_FAILED",
                "FAILED",
                "generation_1_materialize",
                "FAIL",
                True,
            ),
            (
                "generation_two_timeout",
                TimeoutSecondMaterializePort,
                "NATIVE_TIMEOUT",
                "INCONCLUSIVE",
                "generation_2_materialize",
                "BLOCKED",
                True,
            ),
            (
                "generation_one_reopen_exception",
                FailFirstReopenPort,
                "BOARD_EXTRACTION_FAILED",
                "FAILED",
                "generation_1_reopen",
                "FAIL",
                True,
            ),
            (
                "generation_one_comparison_divergence",
                DivergentReopenPort,
                "BOARD_SOURCE_REOPEN_MISMATCH",
                "FAILED",
                "generation_1_semantic_compare",
                "FAIL",
                True,
            ),
        )
        for label, port_type, code, status, stage, stage_status, unchanged in cases:
            with self.subTest(case=label), temporary_directory() as root:
                native, baseline = self.prepare_debug_profile_native(root)
                port = port_type(baseline.board)
                port.profile = BOARD_PROFILE
                port.observed_profile = BOARD_PROFILE.name
                self.assert_debug_failure_preserves_previous_publication(
                    root,
                    native,
                    port,
                    expected_code=code,
                    expected_status=status,
                    failed_stage=stage,
                    stage_status=stage_status,
                    input_unchanged=unchanged,
                )

        with self.subTest(case="input_changed_before_publication"), temporary_directory() as root:
            native, baseline = self.prepare_debug_profile_native(root)
            port = ChangedInputPort(baseline.board, native)
            port.profile = BOARD_PROFILE
            port.observed_profile = BOARD_PROFILE.name
            self.assert_debug_failure_preserves_previous_publication(
                root,
                native,
                port,
                expected_code="INPUT_CHANGED",
                expected_status="FAILED",
                failed_stage="input_integrity",
                stage_status="FAIL",
                input_unchanged=False,
            )

    def test_debug_refuses_a_board_outside_the_debug_profile_before_publication(self):
        with temporary_directory() as root:
            native, port = self.prepare_debug_profile_native(root)
            mixed = _two_region_class_board()
            mixed_region = replace(mixed.constraints.regions[1], class_rules=())
            port.board = replace(
                mixed,
                constraints=replace(
                    mixed.constraints,
                    regions=(mixed.constraints.regions[0], mixed_region),
                ),
            )
            port.profile = BOARD_PROFILE
            port.observed_profile = BOARD_PROFILE.name
            output = root / "extracted"
            output.mkdir()
            previous = output / "previous-generation.txt"
            previous.write_text("keep existing source", encoding="utf-8")
            previous_digest = content_digest(output)
            report = root / "state" / "extraction-reports" / "debug.toml"

            with self.assertRaises(PlainEDAError) as caught:
                engine.extract(
                    native,
                    output,
                    root / "state",
                    port,
                    replace=True,
                    mode="debug",
                    operation_report_output=report,
                )

            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DEBUG_PROFILE_UNSUPPORTED")
            self.assertEqual(content_digest(output), previous_digest)
            self.assertEqual(port.calls, ["inspect"])
            recorded = load_document(report)
            self.assertEqual(recorded.require("canonical_source_published"), False)
            self.assertEqual(
                recorded.require("publication_status"), "PREVIOUS_GENERATION_PRESERVED"
            )
            stages = {
                table(item).require("name"): table(item)
                for item in sequence(recorded.require("stages"))
            }
            self.assertEqual(stages["debug_profile_preflight"].require("status"), "FAIL")
            self.assertEqual(stages["generation_1_source_write"].require("status"), "NOT_RUN")

    def test_debug_scope_accepts_only_the_characterized_two_region_profiles(self):
        for candidate in (_two_region_geometry_board(), _two_region_class_board()):
            with self.subTest(regions=len(candidate.constraints.regions)):
                port = FakePort(candidate)
                port.profile = BOARD_PROFILE
                engine._require_board_debug_scope(candidate, port)

        mixed = _two_region_class_board()
        mixed_region = replace(mixed.constraints.regions[1], class_rules=())
        mixed = replace(
            mixed,
            constraints=replace(
                mixed.constraints,
                regions=(mixed.constraints.regions[0], mixed_region),
            ),
        )
        port = FakePort(mixed)
        port.profile = BOARD_PROFILE
        with self.assertRaises(PlainEDAError) as unsupported:
            engine._require_board_debug_scope(mixed, port)
        self.assertEqual(
            unsupported.exception.diagnostic.code,
            "BOARD_DEBUG_PROFILE_UNSUPPORTED",
        )

    def test_two_region_two_rectangle_profile_is_admitted_in_debug_scope(self):
        from tests.unit.test_board_regions import rectangle, two_region_board

        candidate = two_region_board(region_class_relations=True)
        first, second = candidate.constraints.regions
        candidate = replace(
            candidate,
            constraints=replace(
                candidate.constraints,
                regions=(
                    replace(
                        first,
                        shapes=(
                            first.shapes[0],
                            m.RegionShape(first.layers[0], rectangle(Decimal("-300"))),
                        ),
                    ),
                    replace(
                        second,
                        shapes=(
                            second.shapes[0],
                            m.RegionShape(second.layers[0], rectangle(Decimal("600"))),
                        ),
                    ),
                ),
            ),
        )
        preflight(candidate)
        port = FakePort(candidate)
        port.profile = BOARD_PROFILE
        engine._require_board_debug_scope(candidate, port)

    def assert_debug_scope_refuses(self, board: m.Board, reason: str) -> None:
        port = FakePort(board)
        port.profile = BOARD_PROFILE
        with self.assertRaises(PlainEDAError) as caught:
            engine._require_board_debug_scope(board, port)
        self.assertEqual(
            caught.exception.diagnostic.code,
            "BOARD_DEBUG_PROFILE_UNSUPPORTED",
        )
        self.assertIn(reason, caught.exception.diagnostic.location)

    def assert_source_validation_refuses(self, factory, code: str) -> None:
        with self.assertRaises(PlainEDAError) as caught:
            factory()
        self.assertEqual(caught.exception.diagnostic.code, code)

    def test_debug_scope_admits_variable_components_and_net_memberships(self):
        with temporary_directory() as root:
            candidate = two_component_region_board(root)
            port = FakePort(candidate)
            port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(candidate, port)

            added = replace(
                candidate.placement.components[0],
                refdes="R3",
                at=m.Point(Decimal("40"), Decimal("30")),
            )
            nets = tuple(
                replace(net, pins=(*net.pins, f"R3.{index}"))
                for index, net in enumerate(candidate.logical.nets, start=1)
            )
            expanded = replace(
                candidate,
                placement=replace(
                    candidate.placement,
                    components=(*candidate.placement.components, added),
                ),
                logical=replace(candidate.logical, nets=nets),
            )
            expanded_port = FakePort(expanded)
            expanded_port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(expanded, expanded_port)

            self.assert_source_validation_refuses(
                lambda: replace(
                    expanded,
                    placement=replace(
                        expanded.placement,
                        components=(
                            *expanded.placement.components,
                            replace(added, refdes="R1"),
                        ),
                    ),
                ),
                "BOARD_DUPLICATE_KEY",
            )
            self.assert_source_validation_refuses(
                lambda: replace(
                    expanded,
                    placement=replace(
                        expanded.placement,
                        components=(
                            *expanded.placement.components[:-1],
                            replace(added, footprint="MISSING_MASTER"),
                        ),
                    ),
                ),
                "BOARD_DANGLING_FOOTPRINT_REFERENCE",
            )
            self.assert_source_validation_refuses(
                lambda: replace(
                    expanded,
                    logical=replace(
                        expanded.logical,
                        nets=(
                            replace(expanded.logical.nets[0], pins=("R3.99",)),
                            *expanded.logical.nets[1:],
                        ),
                    ),
                ),
                "BOARD_DANGLING_PIN_REFERENCE",
            )
            self.assert_source_validation_refuses(
                lambda: replace(
                    expanded,
                    logical=replace(
                        expanded.logical,
                        nets=(
                            expanded.logical.nets[0],
                            replace(
                                expanded.logical.nets[1],
                                pins=(*expanded.logical.nets[1].pins, "R1.1"),
                            ),
                        ),
                    ),
                ),
                "BOARD_CONTRADICTORY_PIN_NET",
            )

    def test_debug_scope_allows_only_static_minimum_island_area(self):
        with temporary_directory() as root:
            candidate = two_component_routed_region_board(root)
            policy_board = replace(
                candidate,
                technology=replace(
                    candidate.technology,
                    shape_static=m.ShapePolicy(minimum_island_area=Decimal("0.25")),
                ),
            )
            port = FakePort(policy_board)
            port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(policy_board, port)

            unsupported = replace(
                policy_board,
                technology=replace(
                    policy_board.technology,
                    shape_static=m.ShapePolicy(remove_islands=True),
                ),
            )
            self.assert_debug_scope_refuses(
                unsupported,
                "routing_technology=additional_technology_owners_unsupported",
            )

    def test_debug_scope_allows_only_declared_typed_static_shape_properties(self):
        with temporary_directory() as root:
            candidate = two_component_routed_region_board(root)
            note = m.Property("COPPER_NOTE", "anchor")
            definition = m.PropertyDefinition("COPPER_NOTE", "STRING", ("shapes",))
            shape = replace(candidate.copper.shapes[0], properties=(note,))
            authored = replace(
                candidate,
                copper=replace(candidate.copper, shapes=(shape, *candidate.copper.shapes[1:])),
                properties=m.BoardProperties(definitions=(definition,)),
            )
            port = FakePort(authored)
            port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(authored, port)

            wrong_scope = replace(
                authored,
                properties=m.BoardProperties(
                    definitions=(m.PropertyDefinition("COPPER_NOTE", "STRING", ("nets",)),)
                ),
            )
            self.assert_debug_scope_refuses(
                wrong_scope,
                "copper_shape_properties=NET_A/TOP:undeclared_or_wrong_owner",
            )

            wrong_value = replace(
                authored,
                copper=replace(
                    authored.copper,
                    shapes=(
                        replace(shape, properties=(m.Property("COPPER_NOTE", 1),)),
                        *authored.copper.shapes[1:],
                    ),
                ),
            )
            self.assert_debug_scope_refuses(
                wrong_value,
                "copper_shape_properties=NET_A/TOP:uncharacterized_value",
            )

    def test_debug_scope_admits_variable_route_via_and_rule_cardinalities(self):
        with temporary_directory() as root:
            candidate = two_component_routed_region_board(root)
            port = FakePort(candidate)
            port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(candidate, port)

            added_via = replace(
                candidate.routing.vias[0],
                net="NET_B",
                at=Point(Decimal("40"), Decimal("40")),
            )
            added_anchor = replace(
                candidate.copper.shapes[0],
                net="NET_B",
                boundary=replace(
                    candidate.copper.shapes[0].boundary,
                    center=added_via.at,
                ),
            )
            extra_route = m.Route(
                net="NET_B",
                layer="BOTTOM",
                width=Decimal("0.25"),
                segments=(
                    m.RouteSegment(
                        geometry=Line(
                            Point(Decimal("40"), Decimal("40")),
                            Point(Decimal("41"), Decimal("41")),
                        )
                    ),
                ),
            )
            updated_csets = tuple(
                replace(
                    cset,
                    rules=(
                        replace(
                            cset.rules[0],
                            value={
                                "GLOBAL_PHYSICAL": Decimal("0.25"),
                                "REGION_PHYSICAL_A": Decimal("0.35"),
                                "REGION_PHYSICAL_B": Decimal("0.45"),
                            }[cset.name],
                        ),
                    ),
                )
                for cset in candidate.constraints.csets
            )
            generalized = replace(
                candidate,
                constraints=replace(candidate.constraints, csets=updated_csets),
                routing=replace(
                    candidate.routing,
                    routes=(*candidate.routing.routes, extra_route),
                    vias=(*candidate.routing.vias, added_via),
                ),
                copper=replace(
                    candidate.copper,
                    shapes=(*candidate.copper.shapes, added_anchor),
                ),
            )
            generalized_port = FakePort(generalized)
            generalized_port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(generalized, generalized_port)

            no_anchor = replace(
                generalized,
                copper=replace(
                    generalized.copper,
                    shapes=generalized.copper.shapes[:-1],
                ),
            )
            self.assert_debug_scope_refuses(
                no_anchor, "static_copper=requires_one_TOP_circle_anchor_per_via"
            )
            extra_pad_layer = replace(
                generalized,
                padstacks=(
                    replace(
                        generalized.padstacks[0],
                        pads=(
                            *generalized.padstacks[0].pads,
                            replace(
                                generalized.padstacks[0].pads[0],
                                selector="INNER",
                            ),
                        ),
                    ),
                ),
            )
            self.assert_debug_scope_refuses(
                extra_pad_layer,
                "routing_padstack=outside_characterized_through_via_recipe",
            )
            self.assert_source_validation_refuses(
                lambda: replace(
                    generalized,
                    routing=replace(
                        generalized.routing,
                        vias=(
                            *generalized.routing.vias[:-1],
                            replace(added_via, padstack="MISSING_PADSTACK"),
                        ),
                    ),
                ),
                "BOARD_DANGLING_PADSTACK_REFERENCE",
            )
            self.assert_source_validation_refuses(
                lambda: replace(
                    generalized,
                    routing=replace(
                        generalized.routing,
                        routes=(
                            *generalized.routing.routes[:-1],
                            replace(extra_route, net="MISSING_NET"),
                        ),
                    ),
                ),
                "BOARD_DANGLING_NET_REFERENCE",
            )

            extra_layer = replace(
                generalized,
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP"), m.Layer("BOTTOM"), m.Layer("INNER"))
                ),
            )
            self.assert_debug_scope_refuses(
                extra_layer, "routing_technology=requires_default_TOP_BOTTOM_layers"
            )

    def test_debug_scope_keeps_region_geometry_bounded_but_accepts_semantic_edits(self):
        with temporary_directory() as root:
            candidate = two_component_routed_region_board(root)
            changed_region = replace(
                candidate.constraints.regions[0],
                boundary=_rectangle_bounds(
                    Decimal("40"), Decimal("40"), Decimal("50"), Decimal("50")
                ),
            )
            moved = replace(
                candidate,
                constraints=replace(
                    candidate.constraints,
                    regions=(changed_region, candidate.constraints.regions[1]),
                ),
            )
            port = FakePort(moved)
            port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(moved, port)

            changed_membership = replace(
                candidate,
                logical=replace(
                    candidate.logical,
                    nets=(
                        replace(candidate.logical.nets[0], pins=("R1.1", "R2.2")),
                        replace(candidate.logical.nets[1], pins=("R1.2", "R2.1")),
                    ),
                ),
            )
            changed_port = FakePort(changed_membership)
            changed_port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(changed_membership, changed_port)

            unsupported_shape = replace(
                candidate,
                copper=replace(candidate.copper, shapes=candidate.copper.shapes[:-1]),
            )
            self.assert_debug_scope_refuses(
                unsupported_shape, "static_copper=requires_one_TOP_circle_anchor_per_via"
            )

    def test_debug_scope_still_refuses_general_region_geometry(self):
        rectangular = _region_board()
        region = replace(
            rectangular.constraints.regions[0],
            shapes=(
                m.RegionShape(
                    "CONSTRAINT REGION/OUTER_LAYERS",
                    Circle(Point(Decimal("100"), Decimal("100")), Decimal("25")),
                ),
            ),
        )
        candidate = replace(
            rectangular,
            constraints=replace(rectangular.constraints, regions=(region,)),
        )
        self.assert_debug_scope_refuses(
            candidate,
            "region_geometry=REGION_A:requires_axis_aligned_rectangles",
        )

    def test_debug_scope_admits_custom_through_via_recipe_and_multi_rule_csets(self):
        from plaineda.core.constraints import ConstraintRule

        with temporary_directory() as root:
            candidate = two_component_routed_region_board(root)
            custom_padstack = replace(
                candidate.padstacks[0],
                id=EntityId("CUSTOM_VIA_400"),
                name="CUSTOM_VIA_400",
                drill=replace(
                    candidate.padstacks[0].drill,
                    width=Decimal("0.25"),
                    height=Decimal("0.25"),
                ),
                pads=tuple(
                    replace(
                        pad,
                        shape="CIRCLE",
                        width=Decimal("0.5"),
                        height=Decimal("0.5"),
                        offset=Point(Decimal(0), Decimal(0)),
                    )
                    for pad in candidate.padstacks[0].pads
                ),
            )
            multi_rule_csets = tuple(
                replace(
                    cset,
                    rules=(
                        cset.rules[0],
                        ConstraintRule("width_max", Decimal("1.5")),
                    ),
                )
                if cset.name == "GLOBAL_PHYSICAL"
                else cset
                for cset in candidate.constraints.csets
            )
            custom_board = replace(
                candidate,
                padstacks=(custom_padstack,),
                routing=replace(
                    candidate.routing,
                    vias=tuple(
                        replace(via, padstack="CUSTOM_VIA_400") for via in candidate.routing.vias
                    ),
                ),
                constraints=replace(candidate.constraints, csets=multi_rule_csets),
            )
            preflight(custom_board)
            port = FakePort(custom_board)
            port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(custom_board, port)

    def test_debug_scope_admits_two_distinct_real_package_masters(self):
        with temporary_directory() as root:
            candidate = real_component_region_board(root, routed=True)
            port = FakePort(candidate)
            port.profile = BOARD_PROFILE
            engine._require_board_debug_scope(candidate, port)
            self.assert_source_validation_refuses(
                lambda: replace(
                    candidate,
                    routing=replace(
                        candidate.routing,
                        vias=(
                            replace(candidate.routing.vias[0], padstack="UNKNOWN"),
                            *candidate.routing.vias[1:],
                        ),
                    ),
                ),
                "BOARD_DANGLING_PADSTACK_REFERENCE",
            )

    def test_unit_conversion_reopen_uses_postconversion_board_for_validation(self):
        with temporary_directory() as root:
            artifact = root / "board.toml"
            artifact.write_text(dumps(source.blank()), encoding="utf-8")
            port = FakePort(source.load(artifact).value)
            original = replace(
                port.board,
                units=Units("mil", 3),
                technology=m.BoardTechnology(layers=(m.Layer("TOP", width=Decimal("1.115")),)),
            )
            post_conversion = replace(
                original,
                units=Units("mm", 4),
                technology=m.BoardTechnology(layers=(m.Layer("TOP", width=Decimal("0.0283")),)),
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

    def test_public_extraction_guards_project_preferences_and_retries_edited_grid(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            project_path = workspace.root / workspace.paths.project / "controller.toml"
            project_path.parent.mkdir(parents=True, exist_ok=True)

            def write_project(accuracy: int) -> None:
                project_path.write_text(
                    'schema = "plaineda/project/1"\n'
                    'name = "Controller"\n'
                    f"accuracy = {accuracy}\n",
                    encoding="utf-8",
                )

            write_project(3)
            original = replace(
                source.from_data(source.blank()),
                units=Units("mil", 3),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("1.115")),)
                ),
            )
            expected_mm3 = replace(
                original,
                units=Units("mm", 3),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("0.028")),)
                ),
            )
            expected_mm4 = replace(
                original,
                units=Units("mm", 4),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("0.0283")),)
                ),
            )
            native = root / "input.brd"
            native.write_bytes(b"native-input")
            native_digest = content_digest(native)
            destination = root / "recovered"
            port = FakePort(original)
            port.reopened_board = expected_mm3
            port.mutate = lambda: write_project(4)
            request = ExtractRequest(native, destination, unit="mm")
            context = Context(EMPTY_RESOLVER, workspace, resolve_project(None, workspace))

            with (
                patch("plaineda.native.allegro.board.port.connect", return_value=port),
                self.assertRaises(PlainEDAError) as caught,
            ):
                board_application.extract(request, context)

            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(caught.exception.diagnostic.location, str(project_path.resolve()))
            self.assertEqual(content_digest(native), native_digest)
            self.assertFalse(destination.exists())
            reports = tuple(
                (workspace.root / workspace.paths.state / "extraction-reports").glob("*.toml")
            )
            operation = next(
                load_document(path)
                for path in reports
                if load_document(path).get("schema") == "plaineda/board-extraction-report/1"
            )
            self.assertEqual(operation.require("error_code"), "INPUT_CHANGED")
            self.assertEqual(operation.require("grid_conversion_status"), "COMPUTED")
            self.assertEqual(operation.require("grid_conversion_target_units"), "mm")
            self.assertEqual(operation.require("grid_conversion_target_accuracy"), 3)
            self.assertFalse(operation.require("canonical_source_published"))

            port.reopened_board = expected_mm4
            context = Context(EMPTY_RESOLVER, workspace, resolve_project(None, workspace))
            with patch("plaineda.native.allegro.board.port.connect", return_value=port):
                result = board_application.extract(request, context)
            extracted = source.load(result.path).value
            self.assertEqual(extracted.units, Units("mm", 4))
            self.assertEqual(extracted.technology.layers[0].width, Decimal("0.0283"))
            conversion = load_document(Path(result.document.require("unit_conversion_report")))
            self.assertEqual(conversion.require("target_units"), "mm")
            self.assertEqual(conversion.require("target_accuracy"), 4)

    def test_publication_guard_detects_byte_identical_project_directory_retarget(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            target_a = root / "project-a"
            target_b = root / "project-b"
            target_a.mkdir()
            target_b.mkdir()
            project_bytes = (
                'schema = "plaineda/project/1"\n'
                'name = "Controller"\n'
                'accuracy = 3\n'
            )
            for target in (target_a, target_b):
                (target / "preferences.toml").write_text(project_bytes, encoding="utf-8")
            alias = root / "project-alias"

            def link_directory(target: Path) -> None:
                if os.name == "nt":
                    try:
                        alias.symlink_to(target, target_is_directory=True)
                    except OSError:
                        completed = subprocess.run(
                            ["cmd.exe", "/c", "mklink", "/J", str(alias), str(target)],
                            capture_output=True,
                            text=True,
                            check=False,
                        )
                        if completed.returncode != 0:
                            self.skipTest("Windows directory aliases are unavailable here")
                else:
                    alias.symlink_to(target, target_is_directory=True)

            link_directory(target_a)
            project = load_project(alias / "preferences.toml")
            original = replace(
                source.from_data(source.blank()),
                units=Units("mil", 3),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("1.115")),)
                ),
            )
            expected = replace(
                original,
                units=Units("mm", 3),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("0.028")),)
                ),
            )
            port = FakePort(original)
            port.reopened_board = expected
            native = root / "input.brd"
            native.write_bytes(b"native-input")
            destination = root / "existing"
            destination.mkdir()
            (destination / "keep.txt").write_text("previous", encoding="utf-8")
            previous_digest = content_digest(destination)
            request = ExtractRequest(native, destination, replace=True, unit="mm")
            context = Context(EMPTY_RESOLVER, workspace, project)
            real_replace = os.replace

            def replace_and_retarget(source_path, destination_path):
                result = real_replace(source_path, destination_path)
                if Path(destination_path) == destination and Path(source_path).name == "candidate":
                    if alias.is_junction():
                        alias.rmdir()
                    else:
                        alias.unlink()
                    link_directory(target_b)
                return result

            with (
                patch("plaineda.native.allegro.board.port.connect", return_value=port),
                patch("plaineda.core.transactions.os.replace", side_effect=replace_and_retarget),
                self.assertRaises(PlainEDAError) as caught,
            ):
                board_application.extract(request, context)

            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(
                caught.exception.diagnostic.location,
                str((alias / "preferences.toml").absolute()),
            )
            self.assertEqual(content_digest(destination), previous_digest)
            self.assertEqual((destination / "keep.txt").read_text(encoding="utf-8"), "previous")
            reports = tuple(
                (workspace.root / workspace.paths.state / "extraction-reports").glob("*.toml")
            )
            operation = next(
                load_document(path)
                for path in reports
                if load_document(path).get("schema") == "plaineda/board-extraction-report/1"
            )
            self.assertFalse(operation.require("canonical_source_published"))

    def test_explicit_grid_ignores_project_edits_and_missing_project_accuracy_uses_native(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            project_path = root / "explicit-project.toml"
            project_path.write_text(
                'schema = "plaineda/project/1"\nname = "Explicit"\naccuracy = 3\n',
                encoding="utf-8",
            )
            original = replace(
                source.from_data(source.blank()),
                units=Units("mil", 3),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("1.115")),)
                ),
            )
            expected_mm4 = replace(
                original,
                units=Units("mm", 4),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("0.0283")),)
                ),
            )
            native = root / "explicit.brd"
            native.write_bytes(b"native-input")
            destination = root / "explicit-output"
            port = FakePort(original)
            port.reopened_board = expected_mm4
            port.mutate = lambda: project_path.write_text(
                'schema = "plaineda/project/1"\nname = "Edited"\naccuracy = 4\n',
                encoding="utf-8",
            )
            request = ExtractRequest(native, destination, unit="mm", accuracy=4)
            context = Context(EMPTY_RESOLVER, workspace, load_project(project_path))
            with patch("plaineda.native.allegro.board.port.connect", return_value=port):
                board_application.extract(request, context)
            explicit = source.load(destination / "board.toml").value
            self.assertEqual(explicit.units, Units("mm", 4))

            no_project_port = FakePort(original)
            no_project_port.reopened_board = replace(
                original,
                units=Units("mm", 3),
                technology=m.BoardTechnology(
                    layers=(m.Layer("TOP", width=Decimal("0.028")),)
                ),
            )
            no_project = engine.extract(
                native,
                root / "no-project-output",
                root / "no-project-state",
                no_project_port,
                unit="mm",
            )
            retained = source.load(no_project).value
            self.assertEqual(retained.units, Units("mm", 3))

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
            Feature.MODULE_DEFINITION: "BOARD_UNSUPPORTED_MODULE_DEFINITION",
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
