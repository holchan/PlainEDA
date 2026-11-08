"""Plan source-isolated Boards and publish only independently verified materializations."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import uuid4

from plaineda.board import constraints as board_constraints
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.model import Board
from plaineda.board.ports import BoardBuildPlan, BoardObservation, BoardPort
from plaineda.board.source import load, required_features, write_source
from plaineda.board.unit_conversion import ConvertedBoard, convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.source_graph import Resolved, SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import Units, resolve_extraction_units
from plaineda.footprint.contacts import Pin

_INTERRUPTION_CODES = frozenset({"NATIVE_TIMEOUT", "CANCELLED"})
_CONVERSION_PROOF_STAGES = (
    "generation_1_source_write",
    "generation_1_materialize",
    "generation_1_reopen",
    "generation_1_semantic_compare",
    "generation_2_source_generation",
    "generation_2_materialize",
    "generation_2_reopen",
    "generation_2_semantic_compare",
    "source_publication",
)
_BOARD_DEBUG_PROFILE = "allegro-25.1-s010-board-simple-9"
_BOARD_DEBUG_FEATURES = frozenset(
    {
        Feature.BLANK,
        Feature.LOGICAL,
        Feature.CONSTRAINT_CSETS,
        Feature.NET_CLASSES,
        Feature.REGIONS,
    }
)
_BOARD_DEBUG_COMPONENT_FEATURES = _BOARD_DEBUG_FEATURES | {Feature.PLACEMENT}
_BOARD_DEBUG_STAGES = (
    "native_observation",
    "native_audit",
    "debug_profile_preflight",
    "unit_resolution_and_conversion",
    "canonical_source_serialization",
    "canonical_source_validation",
    "generation_1_source_write",
    "generation_1_materialize",
    "generation_1_reopen",
    "generation_1_semantic_compare",
    "generation_2_source_generation",
    "generation_2_materialize",
    "generation_2_reopen",
    "generation_2_semantic_compare",
    "input_integrity",
    "canonical_source_publication",
)


def _run_stage[T](
    name: str,
    operation: Callable[[], T],
    stages: list[dict[str, str]],
    report: _BoardExtractionReport | None = None,
) -> T:
    if report is not None:
        report.begin(name)
    try:
        result = operation()
    except PlainEDAError as error:
        status = "BLOCKED" if error.diagnostic.code in _INTERRUPTION_CODES else "FAIL"
        stages.append({"name": name, "status": status, "error_code": error.diagnostic.code})
        if report is not None:
            report.fail_stage(name, status, error_code=error.diagnostic.code)
        raise
    except KeyboardInterrupt:
        stages.append({"name": name, "status": "BLOCKED", "error_type": "KeyboardInterrupt"})
        if report is not None:
            report.fail_stage(name, "BLOCKED", error_type="KeyboardInterrupt")
        raise
    except Exception as error:
        stages.append({"name": name, "status": "FAIL", "error_type": type(error).__name__})
        if report is not None:
            report.fail_stage(name, "FAIL", error_type=type(error).__name__)
        raise
    stages.append({"name": name, "status": "PASS"})
    if report is not None:
        report.complete(name)
    return result


def _write_report(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(dumps(document))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class _BoardExtractionReport:
    """Durably distinguish completed debug proofs from skipped or failed stages."""

    def __init__(
        self,
        path: Path,
        native: Path,
        destination: Path,
        digest: str,
        mode: Literal["normal", "debug"],
    ):
        self.path = path.absolute()
        self.stages = [
            {
                "name": name,
                "status": "NOT_RUN",
                **(
                    {
                        "reason": (
                            "normal_mode_skips_debug_profile_gate"
                            if name == "debug_profile_preflight"
                            else "normal_mode_skips_debug_proof"
                        )
                    }
                    if mode == "normal"
                    and name
                    in {
                        "debug_profile_preflight",
                        "generation_1_source_write",
                        "generation_1_materialize",
                        "generation_1_reopen",
                        "generation_1_semantic_compare",
                        "generation_2_source_generation",
                        "generation_2_materialize",
                        "generation_2_reopen",
                        "generation_2_semantic_compare",
                    }
                    else {}
                ),
            }
            for name in _BOARD_DEBUG_STAGES
        ]
        self.fields: dict[str, object] = {
            "schema": "plaineda/board-extraction-report/1",
            "report_path": str(self.path),
            "source": str(native.resolve()),
            "destination": str(destination.absolute()),
            "mode": mode,
            **({"profile_required": _BOARD_DEBUG_PROFILE} if mode == "debug" else {}),
            "operation_status": "IN_PROGRESS",
            "publication_status": "NOT_ATTEMPTED",
            "canonical_source_published": False,
            "input_digest_before": digest,
            "input_digest_after": "",
            "input_unchanged": False,
            "stages": self.stages,
        }

    def write(self) -> None:
        _write_report(self.path, table(freeze(self.fields)))

    def value(self, key: str, value: object) -> None:
        self.fields[key] = value
        self.write()

    def begin(self, name: str) -> None:
        row = next(row for row in self.stages if row["name"] == name)
        row["status"] = "RUNNING"
        row.pop("reason", None)
        self.fields["stages"] = self.stages
        self.write()

    def complete(self, name: str) -> None:
        row = next(row for row in self.stages if row["name"] == name)
        row["status"] = "PASS"
        row.pop("error_code", None)
        self.fields["stages"] = self.stages
        self.write()

    def fail_stage(
        self, name: str, status: str, *, error_code: str = "", error_type: str = ""
    ) -> None:
        row = next(row for row in self.stages if row["name"] == name)
        row["status"] = status
        row.pop("reason", None)
        if error_code:
            row["error_code"] = error_code
        if error_type:
            row["error_type"] = error_type
        self.fields["failed_stage"] = name
        self.fields["stages"] = self.stages
        self.write()

    def fail_operation(
        self,
        error: BaseException,
        *,
        input_after: str,
        destination_before: str,
        destination_after: str,
    ) -> None:
        if self.fields.get("operation_status") == "COMPLETED":
            return
        diagnostic = error.diagnostic if isinstance(error, PlainEDAError) else None
        blocked = isinstance(error, KeyboardInterrupt) or (
            diagnostic is not None and diagnostic.code in _INTERRUPTION_CODES
        )
        current = next((row for row in self.stages if row["status"] == "RUNNING"), None)
        if current is not None:
            self.fail_stage(
                str(current["name"]),
                "BLOCKED" if blocked else "FAIL",
                error_code=diagnostic.code if diagnostic is not None else "",
                error_type="" if diagnostic is not None else type(error).__name__,
            )
        self.fields.update(
            {
                "operation_status": "INCONCLUSIVE" if blocked else "FAILED",
                "error_code": diagnostic.code if diagnostic is not None else type(error).__name__,
                "error_message": diagnostic.message if diagnostic is not None else str(error),
                "error_location": diagnostic.location if diagnostic is not None else "",
                "error_remedy": diagnostic.remedy if diagnostic is not None else "",
                "input_digest_after": input_after,
                "input_unchanged": input_after == self.fields.get("input_digest_before"),
                "canonical_source_published": False,
                "publication_status": (
                    "PREVIOUS_GENERATION_PRESERVED"
                    if destination_before != "unavailable"
                    and destination_after == destination_before
                    and destination_before != "absent"
                    else "NOT_PUBLISHED"
                    if destination_before != "unavailable"
                    and destination_after == destination_before
                    else "RECOVERY_REQUIRED"
                ),
                "stages": self.stages,
            }
        )
        for row in self.stages:
            if row["status"] == "NOT_RUN":
                row["reason"] = "operation_stopped_before_stage"
        self.write()

    def finish(self, *, input_after: str, destination: Path, source_digest: str) -> None:
        self.fields.update(
            {
                "operation_status": "COMPLETED",
                "publication_status": "PUBLISHED",
                "canonical_source_published": True,
                "input_digest_after": input_after,
                "input_unchanged": input_after == self.fields.get("input_digest_before"),
                "canonical_source_digest": source_digest,
                "destination": str(destination.resolve()),
                "stages": self.stages,
            }
        )
        self.write()


def _complete_unrun_conversion_stages(stages: list[dict[str, str]]) -> None:
    recorded = {stage["name"] for stage in stages}
    for name in _CONVERSION_PROOF_STAGES:
        if name not in recorded:
            stages.append({"name": name, "status": "NOT_RUN"})


def _timeout_report(
    converted: ConvertedBoard,
    observed_units: Units,
    target_units: Units,
    stages: list[dict[str, str]],
    error: PlainEDAError,
    report_path: Path,
    input_digest_before: str,
    input_digest_after: str,
) -> Table:
    failed_stage = next(
        (stage["name"] for stage in reversed(stages) if stage["status"] == "BLOCKED"), ""
    )
    diagnostic = error.diagnostic
    report = converted.report_document(observed_units, target_units)
    return (
        report.with_field("operation_status", "INCONCLUSIVE")
        .with_field("failed_stage", failed_stage)
        .with_field("error_code", diagnostic.code)
        .with_field("error_message", diagnostic.message)
        .with_field("error_location", diagnostic.location)
        .with_field("error_remedy", diagnostic.remedy)
        .with_field("report_path", str(report_path))
        .with_field("input_digest_before", input_digest_before)
        .with_field("input_digest_after", input_digest_after)
        .with_field("input_unchanged", input_digest_before == input_digest_after)
        .with_field("canonical_source_published", False)
        .with_field("publication_status", "NOT_PUBLISHED")
        .with_field("stages", freeze(stages))
    )


def audit(observed: BoardObservation, port: BoardPort) -> None:
    """An inspector may report unknowns; canonical publication must consume all of them."""
    if observed.profile != port.profile.name:
        raise PlainEDAError(
            "BOARD_NATIVE_PROFILE_MISMATCH", "The observation belongs to another native profile."
        )
    if observed.unknowns:
        unknown = observed.unknowns[0]
        code = {
            "property": "BOARD_UNKNOWN_PERSISTENT_PROPERTY",
            "attachment": "BOARD_UNKNOWN_PERSISTENT_ATTACHMENT",
        }.get(unknown.category, "BOARD_UNKNOWN_PERSISTENT_STATE")
        raise PlainEDAError(
            code,
            unknown.reason,
            unknown.location,
            "Classify and implement this persistent state before canonical extraction or build.",
        )
    port.profile.require(required_features(observed.board))


def _require_board_debug_scope(board: Board, port: BoardPort) -> None:
    """Keep Board debug inside characterized Region and integrated component profiles."""
    features = frozenset(required_features(board))
    regions = board.constraints.regions
    reasons: list[str] = []
    if port.profile.name != _BOARD_DEBUG_PROFILE:
        reasons.append(f"profile={port.profile.name}")
    component_profile = Feature.PLACEMENT in features
    allowed_features = (
        _BOARD_DEBUG_COMPONENT_FEATURES if component_profile else _BOARD_DEBUG_FEATURES
    )
    if not features <= allowed_features or Feature.REGIONS not in features:
        reasons.append("required_features=" + ",".join(sorted(str(item) for item in features)))
    if board.units.name != "mm" or board.units.accuracy != 4:
        reasons.append(f"units={board.units.name}/{board.units.accuracy}")
    try:
        board_constraints.require_supported_relations(board)
    except PlainEDAError as error:
        reasons.append(f"region_contract={error.diagnostic.code}")
    if not 1 <= len(regions) <= 2:
        reasons.append(f"region_count={len(regions)}")
    region_names = {region.name for region in regions}
    if len(region_names) != len(regions):
        reasons.append("region_names=ambiguous")
    relations = [rule for region in regions for rule in region.class_rules]
    expected_relation_counts = {1: (1,), 2: (0, 2)}
    if len(relations) not in expected_relation_counts.get(len(regions), ()):
        reasons.append("region_class_relations=outside_characterized_profiles")
    if len(relations) == 2 and (
        len({rule.class_name for rule in relations}) != 2
        or len({rule.cset for rule in relations}) != 2
        or {region.name for region in regions if region.class_rules} != region_names
    ):
        reasons.append("region_class_relations=not_distinct_and_one_per_region")
    for region in regions:
        if not board_constraints.characterized_region_rectangle(region.boundary):
            reasons.append("region_geometry=outside_characterized_rectangle")
        if region.layers != ("CONSTRAINT REGION/OUTER_LAYERS",):
            reasons.append("region_layers=outside_characterized_layer")
        if len(region.class_rules) > 1:
            reasons.append("region_class_rules=more_than_one_per_region")
        if any(rule.domain.value != "physical" for rule in region.class_rules):
            reasons.append("region_class_rules=non_physical")

    classes = {item.name: item for item in board.constraints.net_classes}
    class_names = {rule.class_name for rule in relations}
    if set(classes) != class_names or any(
        item.domain.value != "physical" or item.cset for item in classes.values()
    ):
        reasons.append("net_classes=outside_direct_physical_region_owners")
    csets = {item.name: item for item in board.constraints.csets}
    cset_names = {rule.cset for rule in relations}
    if set(csets) != cset_names or any(
        item.family != "physical"
        or len(item.rules) != 1
        or item.rules[0].name != "width_min"
        or item.rules[0].value != Decimal("0.20")
        or item.layers
        or item.locked
        for item in csets.values()
    ):
        reasons.append("region_csets=outside_task168_width_min_profile")
    nets = board.logical.nets
    net_classes = [net.classes.physical for net in nets]
    component_reasons = _task169_component_profile_reasons(board) if component_profile else ()
    reasons.extend(component_reasons)
    if (
        len(nets) != len(class_names)
        or set(net_classes) != class_names
        or len(net_classes) != len(set(net_classes))
        or any(
            net.classes.spacing
            or net.classes.electrical
            or net.csets.physical
            or net.csets.spacing
            or net.csets.same_net
            or net.properties
            or (net.pins and not component_profile)
            for net in nets
        )
        or board.logical.diff_pairs
        or board.logical.net_groups
        or board.logical.pin_pairs
        or board.logical.match_groups
        or board.logical.schedules
        or board.logical.buses
        or board.logical.xnets
    ):
        reasons.append("logical_state=outside_direct_physical_region_membership")
    if board.constraints.sets or board.constraints.assignments or board.constraints.overrides:
        reasons.append("legacy_constraint_owners=unsupported")
    if (
        board.constraints.modes
        or board.constraints.class_tables
        or board.constraints.class_pairs
        or board.constraints.design_values
    ):
        reasons.append("additional_constraint_owners=unsupported")
    if reasons:
        raise PlainEDAError(
            "BOARD_DEBUG_PROFILE_UNSUPPORTED",
            "Board debug is limited to the characterized rectangular Region ownership and "
            "Physical Region-Class profile.",
            "; ".join(reasons),
            "Use normal extraction for other Board profiles until they are characterized.",
        )


def _task169_component_profile_reasons(board: Board) -> tuple[str, ...]:
    """Describe the narrowly characterized two-occurrence, two-net integration slice."""
    components = board.placement.components
    definitions = board.footprints
    reasons: list[str] = []
    if len(components) != 2:
        reasons.append("components=requires_two_occurrences")
    if len(definitions) != 1 or any(
        component.footprint != definitions[0].id.value for component in components
    ):
        reasons.append("component_footprint=requires_one_shared_local_definition")
    if len({component.refdes.casefold() for component in components}) != len(components):
        reasons.append("component_refdes=ambiguous")
    if any(
        component.side.value != "top"
        or component.rotation != 0
        or component.fixed
        or component.properties
        or component.pin_overrides
        for component in components
    ):
        reasons.append("component_attributes=outside_characterized_profile")
    if len(definitions) == 1:
        pins = tuple(
            pin
            for pin in Pin.read_all(definitions[0].footprint.section("pins"))
            if pin.kind == "NUMBERED"
        )
        pin_numbers = {pin.number for pin in pins}
        if len(pins) != 2 or len(pin_numbers) != 2:
            reasons.append("footprint_pins=requires_two_distinct_numbered_pins")
        expected = {
            f"{component.refdes}.{pin.number}"
            for component in components
            for pin in pins
        }
        memberships = [selector for net in board.logical.nets for selector in net.pins]
        if len(memberships) != 4 or set(memberships) != expected:
            reasons.append("pin_membership=requires_each_physical_pin_once")
        if len(board.logical.nets) != 2:
            reasons.append("nets=requires_two")
        else:
            for net in board.logical.nets:
                numbers: list[str] = []
                for component in components:
                    prefix = component.refdes + "."
                    matches = [
                        selector[len(prefix) :]
                        for selector in net.pins
                        if selector.startswith(prefix)
                    ]
                    if len(matches) == 1:
                        numbers.append(matches[0])
                if len(numbers) != 2 or len(set(numbers)) != 1:
                    reasons.append("pin_membership=requires_same_pin_number_across_occurrences")
                    break
    return tuple(reasons)


def build(
    artifact: Path,
    destination: Path,
    state: Path,
    port: BoardPort,
    *,
    replace: bool = False,
    graph: SourceGraph | None = None,
) -> Path:
    if destination.suffix.lower() != ".brd":
        raise PlainEDAError("BOARD_NATIVE_TYPE", "Board build output must be a .brd file.")
    resolved = load(artifact, graph)
    # Refuse source relations without native transport before profile checks or
    # Publication creates any transaction state or output candidate.
    board_constraints.require_supported_relations(resolved.value)
    features = required_features(resolved.value)
    # Complete capability validation precedes locks, staging, and native mutation.
    port.profile.require(features)
    plan = BoardBuildPlan(resolved.value, resolved.semantic_digest, features)
    with Publication(
        destination, state, replace=replace, inputs=resolved.snapshot.publication_inputs
    ) as publication:
        staging = publication.directory / "materialize"
        staging.mkdir()
        native = port.materialize(plan, staging).resolve()
        if not native.is_relative_to(staging.resolve()) or not native.is_file():
            raise PlainEDAError(
                "BOARD_NATIVE_CANDIDATE_MISSING",
                "The adapter must produce an owned native candidate inside staging.",
                str(native),
            )
        built_digest = content_digest(native)
        observer = publication.directory / "reopen"
        observer.mkdir()
        observed = port.observe_reopened(native, observer)
        audit(observed, port)
        changes = compare(
            plan.board, observed.board, technology_defaults=observed.technology_defaults
        )
        if changes:
            raise PlainEDAError(
                "BOARD_NATIVE_SEMANTIC_MISMATCH",
                "Freshly reopened Board differs from requested source semantics.",
                changes[0].path,
                "Review the retained native candidate and independent observation.",
            )
        if content_digest(native) != built_digest:
            raise PlainEDAError("INPUT_CHANGED", "The native candidate changed during observation.")
        resolved.snapshot.verify()
        shutil.copyfile(native, publication.staged)
        publication.commit(lambda candidate: content_digest(candidate))
    return destination


def _observe_snapshot(
    native: Path, snapshot: Path, isolated: Path, port: BoardPort
) -> BoardObservation:
    shutil.copyfile(native, snapshot)
    return port.inspect_native(snapshot, isolated / "observation")


def _resolve_and_convert(
    board: Board,
    *,
    unit: str | None,
    accuracy: int | None,
    project_unit: str | None,
    project_accuracy: int | None,
) -> tuple[Units, ConvertedBoard]:
    target = resolve_extraction_units(
        board.units,
        unit=unit,
        accuracy=accuracy,
        project_unit=project_unit,
        project_accuracy=project_accuracy,
    )
    return target, convert_board_units(board, target)


def _write_candidate(board: Board, staging: Path) -> Path:
    staging.mkdir()
    return write_source(board, staging / "board.toml")


def _load_and_compare_source(path: Path, expected: Board) -> Resolved[Board]:
    restored = load(path)
    changes = compare(expected, restored.value)
    if changes:
        raise PlainEDAError(
            "BOARD_CANONICAL_ROUNDTRIP_MISMATCH",
            "Board source serialization changed state.",
            changes[0].path,
        )
    return restored


def _verify_unchanged_input(native: Path, expected: str) -> str:
    observed = content_digest(native)
    if observed != expected:
        raise PlainEDAError("INPUT_CHANGED", "Native source changed during Board extraction.")
    return observed


def extract(
    native: Path,
    destination: Path,
    state: Path,
    port: BoardPort,
    *,
    replace: bool = False,
    keep_previous: bool = False,
    unit: str | None = None,
    accuracy: int | None = None,
    project_unit: str | None = None,
    project_accuracy: int | None = None,
    report_output: Path | None = None,
    mode: Literal["normal", "debug"] = "normal",
    operation_report_output: Path | None = None,
) -> Path:
    native = native.resolve()
    if native.suffix.lower() != ".brd" or not native.is_file():
        raise PlainEDAError("BOARD_NATIVE_TYPE", "Select an existing .brd file.", str(native))
    input_digest_before = content_digest(native)
    if operation_report_output is None:
        operation_report_output = state / "extraction-reports" / f"{uuid4()}.toml"
    operation_report = _BoardExtractionReport(
        operation_report_output, native, destination, input_digest_before, mode
    )
    operation_report.write()
    converted: ConvertedBoard | None = None
    observed_units: Units | None = None
    target_units: Units | None = None
    stage_results: list[dict[str, str]] = []
    destination_digest_before = "unavailable"
    try:
        destination_digest_before = content_digest(destination)
        with Publication(
            destination,
            state,
            replace=replace,
            inputs=((native, input_digest_before),),
            keep_previous=keep_previous,
        ) as publication:
            isolated = publication.directory / "observe"
            isolated.mkdir()
            snapshot = isolated / "source.brd"
            observed = _run_stage(
                "native_observation",
                lambda: _observe_snapshot(native, snapshot, isolated, port),
                stage_results,
                operation_report,
            )
            _run_stage(
                "native_audit", lambda: audit(observed, port), stage_results, operation_report
            )
            if mode == "debug":
                _run_stage(
                    "debug_profile_preflight",
                    lambda: _require_board_debug_scope(observed.board, port),
                    stage_results,
                    operation_report,
                )
            observed_units = observed.board.units
            target_units, converted = _run_stage(
                "unit_resolution_and_conversion",
                lambda: _resolve_and_convert(
                    observed.board,
                    unit=unit,
                    accuracy=accuracy,
                    project_unit=project_unit,
                    project_accuracy=project_accuracy,
                ),
                stage_results,
                operation_report,
            )
            board = converted.board
            root = _run_stage(
                "canonical_source_serialization",
                lambda: _write_candidate(board, publication.staged),
                stage_results,
                operation_report,
            )
            restored = _run_stage(
                "canonical_source_validation",
                lambda: _load_and_compare_source(root, board),
                stage_results,
                operation_report,
            )
            operation_report.value(
                "canonical_source_staging_digest", content_digest(publication.staged)
            )

            if target_units != observed_units or mode == "debug":
                proof = publication.directory / "proof"
                operation_report.value("proof_directory", str(proof.resolve()))
                _verify_source_generations(
                    restored.value,
                    restored.semantic_digest,
                    port,
                    proof,
                    stage_results,
                    operation_report,
                    unit_conversion=target_units != observed_units,
                )
            if report_output is not None:
                _write_report(
                    report_output, converted.report_document(observed_units, target_units)
                )
            final_input_digest = _run_stage(
                "input_integrity",
                lambda: _verify_unchanged_input(native, input_digest_before),
                stage_results,
                operation_report,
            )
            operation_report.begin("canonical_source_publication")
            _run_stage(
                "source_publication",
                lambda: publication.commit(lambda candidate: load(candidate / "board.toml")),
                stage_results,
            )
            operation_report.complete("canonical_source_publication")
            operation_report.finish(
                input_after=final_input_digest,
                destination=destination,
                source_digest=content_digest(destination),
            )
    except BaseException as error:
        if isinstance(error, PlainEDAError) and (
            report_output is not None
            and converted is not None
            and observed_units is not None
            and target_units is not None
            and error.diagnostic.code in _INTERRUPTION_CODES
            and any(stage["status"] == "BLOCKED" for stage in stage_results)
        ):
            _complete_unrun_conversion_stages(stage_results)
            try:
                input_digest_after = content_digest(native)
                report = _timeout_report(
                    converted,
                    observed_units,
                    target_units,
                    stage_results,
                    error,
                    report_output,
                    input_digest_before,
                    input_digest_after,
                )
                report = report.with_field("operation_report_path", str(operation_report.path))
                _write_report(report_output, report)
            except OSError as report_error:
                diagnostic = error.diagnostic
                error = PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    diagnostic.location,
                    f"{diagnostic.remedy} The conversion report could not be written: "
                    f"{report_error}",
                )
            else:
                diagnostic = error.diagnostic
                error = PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    diagnostic.location,
                    diagnostic.remedy,
                    str(report_output),
                )
        try:
            input_digest_after = content_digest(native)
        except (OSError, PlainEDAError):
            input_digest_after = "unavailable"
        try:
            destination_digest_after = content_digest(destination)
        except (OSError, PlainEDAError):
            destination_digest_after = "unavailable"
        try:
            operation_report.fail_operation(
                error,
                input_after=input_digest_after,
                destination_before=destination_digest_before,
                destination_after=destination_digest_after,
            )
        except (OSError, PlainEDAError) as report_error:
            if isinstance(error, PlainEDAError):
                diagnostic = error.diagnostic
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    diagnostic.location,
                    f"{diagnostic.remedy} The Board operation report could not be written: "
                    f"{report_error}",
                ) from error
            raise
        if isinstance(error, PlainEDAError):
            diagnostic = error.diagnostic
            report_path = diagnostic.report_path or str(operation_report.path)
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                diagnostic.location,
                diagnostic.remedy,
                report_path,
            ) from error
        if isinstance(error, Exception):
            failed_stage = next(
                (
                    stage["name"]
                    for stage in reversed(stage_results)
                    if stage["status"] in {"FAIL", "BLOCKED"}
                ),
                "board_extraction",
            )
            raise PlainEDAError(
                "BOARD_EXTRACTION_FAILED",
                "Board extraction failed because an unexpected error interrupted the operation.",
                failed_stage,
                "Review the operation report for the original error and publication status.",
                str(operation_report.path),
            ) from error
        raise
    return destination / "board.toml"


def _verify_source_generations(
    board: Board,
    source_digest: str,
    port: BoardPort,
    proof: Path,
    stages: list[dict[str, str]],
    report: _BoardExtractionReport | None = None,
    *,
    unit_conversion: bool = False,
) -> None:
    """Prove canonical Board source can rebuild twice without the observed original."""
    from plaineda.board.source import load as load_source
    from plaineda.board.source import write_source as write_board_source

    proof.mkdir(parents=True)

    def build_and_observe(value: Board, digest: str, generation: int) -> BoardObservation:
        directory = proof / f"generation-{generation}"
        directory.mkdir()
        features = required_features(value)
        plan = BoardBuildPlan(value, digest, features)
        materialization = directory / "materialize"
        materialization.mkdir()
        native = _run_stage(
            f"generation_{generation}_materialize",
            lambda: _materialize_owned(plan, port, materialization),
            stages,
            report,
        )
        if report is not None:
            report.value(f"generation_{generation}_native_path", str(native.resolve()))
            report.value(f"generation_{generation}_native_digest", content_digest(native))
        reopened = _run_stage(
            f"generation_{generation}_reopen",
            lambda: port.observe_reopened(native, directory / "reopen"),
            stages,
            report,
        )
        if report is not None:
            report.value(
                f"generation_{generation}_reopen_path",
                str((directory / "reopen").resolve()),
            )

        def verify_reopened() -> BoardObservation:
            audit(reopened, port)
            changes = compare(
                value, reopened.board, technology_defaults=reopened.technology_defaults
            )
            if changes:
                mismatch_code = (
                    "BOARD_UNIT_CONVERSION_REOPEN_MISMATCH"
                    if unit_conversion
                    else "BOARD_SOURCE_REOPEN_MISMATCH"
                )
                mismatch_message = (
                    "Converted Board source differs from its independent native reopen."
                    if unit_conversion
                    else "Board source differs from its independent native reopen."
                )
                raise PlainEDAError(
                    mismatch_code,
                    mismatch_message,
                    changes[0].path,
                    (
                        "Review the retained conversion proof before publishing the source."
                        if unit_conversion
                        else "Review the retained source-only proof before publishing the source."
                    ),
                )
            return reopened

        return _run_stage(
            f"generation_{generation}_semantic_compare", verify_reopened, stages, report
        )

    first_source = proof / "generation-1-source"

    def generate_first_source():
        first_source.mkdir()
        first_root = write_board_source(board, first_source / "board.toml")
        first = load_source(first_root)
        if compare(board, first.value) or first.semantic_digest != source_digest:
            raise PlainEDAError(
                (
                    "BOARD_UNIT_CONVERSION_SOURCE_MISMATCH"
                    if unit_conversion
                    else "BOARD_SOURCE_GENERATION_MISMATCH"
                ),
                (
                    "Source-only generation one changed the converted Board state."
                    if unit_conversion
                    else "Source-only generation one changed the canonical Board state."
                ),
            )
        return first

    first_loaded = _run_stage(
        "generation_1_source_write",
        generate_first_source,
        stages,
        report,
    )
    if report is not None:
        report.value("generation_1_source_path", str(first_source.resolve()))
        report.value("generation_1_source_digest", content_digest(first_source))
    first = build_and_observe(first_loaded.value, first_loaded.semantic_digest, 1)

    def generate_second_source():
        second_source = proof / "generation-2-source"
        second_root = write_board_source(first.board, second_source / "board.toml")
        second = load_source(second_root)
        if compare(first.board, second.value):
            raise PlainEDAError(
                (
                    "BOARD_UNIT_CONVERSION_SOURCE_MISMATCH"
                    if unit_conversion
                    else "BOARD_SOURCE_GENERATION_MISMATCH"
                ),
                (
                    "Source-only generation two changed the converted Board state."
                    if unit_conversion
                    else "Source-only generation two changed the Board state."
                ),
            )
        return second

    second = _run_stage("generation_2_source_generation", generate_second_source, stages, report)
    if report is not None:
        report.value("generation_2_source_path", str((proof / "generation-2-source").resolve()))
        report.value(
            "generation_2_source_digest",
            content_digest(proof / "generation-2-source"),
        )
    build_and_observe(second.value, second.semantic_digest, 2)


def _materialize_owned(plan: BoardBuildPlan, port: BoardPort, staging: Path) -> Path:
    native = port.materialize(plan, staging).resolve()
    if not native.is_relative_to(staging.resolve()) or not native.is_file():
        raise PlainEDAError(
            "BOARD_NATIVE_CANDIDATE_MISSING",
            "The adapter must produce an owned native candidate inside proof staging.",
            str(native),
        )
    return native
