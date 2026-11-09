"""Native success cannot bypass independent Board semantics or publication guards."""

import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.capabilities import Feature, Gate, Profile, Status
from plaineda.board.ports import BoardObservation, UnknownPersistent
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, sequence, table
from plaineda.core.document import load as load_document
from plaineda.core.geometry import Line, Point
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board.port import PROFILE as TASK138_PROFILE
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

    def prepare_task138_native(self, root):
        authored = root / "authored"
        authored.mkdir()
        artifact = source.write_source(_region_board(), authored / "board.toml")
        port = FakePort(source.load(artifact).value)
        port.profile = TASK138_PROFILE
        port.observed_profile = TASK138_PROFILE.name
        native = root / "input.brd"
        native.write_bytes(b"task138-native-input")
        return native, port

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
            native, port = self.prepare_task138_native(root)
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
            native, port = self.prepare_task138_native(root)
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

    def test_debug_refuses_a_board_outside_the_task138_profile_before_publication(self):
        with temporary_directory() as root:
            _, port = self.prepare(root)
            native = root / "input.brd"
            native.write_bytes(b"native-input")
            output = root / "extracted"
            report = root / "state" / "extraction-reports" / "debug.toml"

            with self.assertRaises(PlainEDAError) as caught:
                engine.extract(
                    native,
                    output,
                    root / "state",
                    port,
                    mode="debug",
                    operation_report_output=report,
                )

            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DEBUG_PROFILE_UNSUPPORTED")
            self.assertFalse(output.exists())
            self.assertEqual(port.calls, ["inspect"])
            recorded = load_document(report)
            self.assertEqual(recorded.require("canonical_source_published"), False)
            stages = {
                table(item).require("name"): table(item)
                for item in sequence(recorded.require("stages"))
            }
            self.assertEqual(stages["generation_1_source_write"].require("status"), "NOT_RUN")

    def test_debug_scope_accepts_only_the_characterized_two_region_profiles(self):
        for candidate in (_two_region_geometry_board(), _two_region_class_board()):
            with self.subTest(regions=len(candidate.constraints.regions)):
                port = FakePort(candidate)
                port.profile = TASK138_PROFILE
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
        port.profile = TASK138_PROFILE
        with self.assertRaises(PlainEDAError) as unsupported:
            engine._require_board_debug_scope(mixed, port)
        self.assertEqual(
            unsupported.exception.diagnostic.code,
            "BOARD_DEBUG_PROFILE_UNSUPPORTED",
        )

    def test_debug_scope_accepts_only_the_task169_two_component_region_integration(self):
        with temporary_directory() as root:
            candidate = two_component_region_board(root)
            port = FakePort(candidate)
            port.profile = TASK138_PROFILE
            engine._require_board_debug_scope(candidate, port)

            incomplete = replace(
                candidate,
                logical=replace(
                    candidate.logical,
                    nets=(
                        replace(candidate.logical.nets[0], pins=("R1.1",)),
                        candidate.logical.nets[1],
                    ),
                ),
            )
            with self.subTest(case="missing membership"), self.assertRaises(PlainEDAError):
                engine._require_board_debug_scope(incomplete, FakePort(incomplete))

            miswired = replace(
                candidate,
                logical=replace(
                    candidate.logical,
                    nets=(
                        replace(candidate.logical.nets[0], pins=("R1.1", "R2.2")),
                        replace(candidate.logical.nets[1], pins=("R1.2", "R2.1")),
                    ),
                ),
            )
            with self.subTest(case="crossed pin numbers"), self.assertRaises(PlainEDAError):
                engine._require_board_debug_scope(miswired, FakePort(miswired))

            third_component = replace(
                candidate.placement.components[1],
                refdes="R3",
                at=m.Point(Decimal("40"), Decimal("30")),
            )
            expanded = replace(
                candidate,
                placement=replace(
                    candidate.placement,
                    components=(*candidate.placement.components, third_component),
                ),
            )
            with self.subTest(case="third occurrence"), self.assertRaises(PlainEDAError):
                engine._require_board_debug_scope(expanded, FakePort(expanded))

    def test_debug_scope_accepts_only_the_task169_inside_outside_route_profile(self):
        with temporary_directory() as root:
            candidate = two_component_routed_region_board(root)
            port = FakePort(candidate)
            port.profile = TASK138_PROFILE
            engine._require_board_debug_scope(candidate, port)

            canonical_defaults = replace(
                candidate,
                technology=m.BoardTechnology(),
                padstacks=(replace(candidate.padstacks[0], id=m.EntityId("padstack:derived")),),
            )
            canonical_port = FakePort(canonical_defaults)
            canonical_port.profile = TASK138_PROFILE
            engine._require_board_debug_scope(canonical_defaults, canonical_port)

            with self.subTest(case="missing via copper anchor"), self.assertRaises(PlainEDAError):
                missing_anchor = replace(
                    candidate,
                    copper=replace(candidate.copper, shapes=candidate.copper.shapes[:1]),
                )
                engine._require_board_debug_scope(missing_anchor, FakePort(missing_anchor))

            with (
                self.subTest(case="component route endpoint is not a pin"),
                self.assertRaises(PlainEDAError),
            ):
                routes = list(candidate.routing.routes)
                first_segment = routes[0].segments[0]
                routes[0] = replace(
                    routes[0],
                    segments=(
                        replace(
                            first_segment,
                            geometry=Line(
                                Point(Decimal("19.4"), Decimal("20")),
                                Point(Decimal("18.5"), Decimal("20")),
                            ),
                        ),
                    ),
                )
                disconnected = replace(
                    candidate, routing=replace(candidate.routing, routes=tuple(routes))
                )
                engine._require_board_debug_scope(disconnected, FakePort(disconnected))

            with (
                self.subTest(case="via bridge belongs to another net"),
                self.assertRaises(PlainEDAError),
            ):
                routes = list(candidate.routing.routes)
                routes[2] = replace(routes[2], net="NET_B")
                crossed = replace(
                    candidate, routing=replace(candidate.routing, routes=tuple(routes))
                )
                engine._require_board_debug_scope(crossed, FakePort(crossed))

            with (
                self.subTest(case="no route inside overridden Region"),
                self.assertRaises(PlainEDAError),
            ):
                moved_region = replace(
                    candidate.constraints.regions[0],
                    boundary=_rectangle_bounds(
                        Decimal("40"), Decimal("40"), Decimal("50"), Decimal("50")
                    ),
                )
                moved = replace(
                    candidate,
                    constraints=replace(
                        candidate.constraints,
                        regions=(moved_region, candidate.constraints.regions[1]),
                    ),
                )
                engine._require_board_debug_scope(moved, FakePort(moved))

            with (
                self.subTest(case="additional internal conductor layer"),
                self.assertRaises(PlainEDAError),
            ):
                expanded_technology = replace(
                    candidate,
                    technology=m.BoardTechnology(
                        layers=(m.Layer("TOP"), m.Layer("BOTTOM"), m.Layer("INNER"))
                    ),
                )
                expanded_port = FakePort(expanded_technology)
                expanded_port.profile = TASK138_PROFILE
                engine._require_board_debug_scope(expanded_technology, expanded_port)

    def test_debug_scope_accepts_two_distinct_real_package_masters_and_mixed_units(self):
        with temporary_directory() as root:
            candidate = real_component_region_board(root, routed=True)
            port = FakePort(candidate)
            port.profile = TASK138_PROFILE
            engine._require_board_debug_scope(candidate, port)

            crossed = replace(
                candidate,
                logical=replace(
                    candidate.logical,
                    nets=(
                        replace(candidate.logical.nets[0], pins=("R1.1", "C1.2")),
                        replace(candidate.logical.nets[1], pins=("R1.2", "C1.1")),
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                engine._require_board_debug_scope(crossed, FakePort(crossed))
            self.assertEqual(
                caught.exception.diagnostic.code,
                "BOARD_DEBUG_PROFILE_UNSUPPORTED",
            )

            disconnected_routes = list(candidate.routing.routes)
            second_net_route = disconnected_routes[-1]
            second_segment = second_net_route.segments[0]
            geometry = second_segment.geometry
            assert isinstance(geometry, Line)
            disconnected_routes[-1] = replace(
                second_net_route,
                segments=(
                    replace(
                        second_segment,
                        geometry=Line(
                            geometry.start,
                            Point(geometry.end.x, geometry.end.y + Decimal("0.0001")),
                        ),
                    ),
                ),
            )
            disconnected = replace(
                candidate,
                routing=replace(candidate.routing, routes=tuple(disconnected_routes)),
            )
            with self.assertRaises(PlainEDAError) as disconnected_caught:
                engine._require_board_debug_scope(disconnected, FakePort(disconnected))
            self.assertEqual(
                disconnected_caught.exception.diagnostic.code,
                "BOARD_DEBUG_PROFILE_UNSUPPORTED",
            )

            wrong_via_net = replace(
                candidate,
                routing=replace(
                    candidate.routing,
                    vias=(
                        replace(candidate.routing.vias[0], net="NET_B"),
                        candidate.routing.vias[1],
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as via_caught:
                engine._require_board_debug_scope(wrong_via_net, FakePort(wrong_via_net))
            self.assertEqual(
                via_caught.exception.diagnostic.code,
                "BOARD_DEBUG_PROFILE_UNSUPPORTED",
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
