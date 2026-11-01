"""Plan source-isolated Boards and publish only independently verified materializations."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from plaineda.board import constraints as board_constraints
from plaineda.board.comparison import compare
from plaineda.board.model import Board
from plaineda.board.ports import BoardBuildPlan, BoardObservation, BoardPort
from plaineda.board.source import load, required_features, write_source
from plaineda.board.unit_conversion import ConvertedBoard, convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import Units, resolve_extraction_units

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


def _run_stage[T](
    name: str,
    operation: Callable[[], T],
    stages: list[dict[str, str]],
) -> T:
    try:
        result = operation()
    except PlainEDAError as error:
        status = "BLOCKED" if error.diagnostic.code in _INTERRUPTION_CODES else "FAIL"
        stages.append({"name": name, "status": status, "error_code": error.diagnostic.code})
        raise
    except Exception as error:
        stages.append({"name": name, "status": "FAIL", "error_type": type(error).__name__})
        raise
    stages.append({"name": name, "status": "PASS"})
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
) -> Path:
    native = native.resolve()
    if native.suffix.lower() != ".brd" or not native.is_file():
        raise PlainEDAError("BOARD_NATIVE_TYPE", "Select an existing .brd file.", str(native))
    input_digest_before = content_digest(native)
    converted: ConvertedBoard | None = None
    observed_units: Units | None = None
    target_units: Units | None = None
    stage_results: list[dict[str, str]] = []
    try:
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
            shutil.copyfile(native, snapshot)
            observed = port.inspect_native(snapshot, isolated / "observation")
            audit(observed, port)
            observed_units = observed.board.units
            target_units = resolve_extraction_units(
                observed_units,
                unit=unit,
                accuracy=accuracy,
                project_unit=project_unit,
                project_accuracy=project_accuracy,
            )
            converted = convert_board_units(observed.board, target_units)
            board = converted.board
            publication.staged.mkdir()
            root = write_source(board, publication.staged / "board.toml")
            restored = load(root)
            if compare(board, restored.value):
                raise PlainEDAError(
                    "BOARD_CANONICAL_ROUNDTRIP_MISMATCH",
                    "Board source serialization changed state.",
                )

            if target_units != observed_units:
                stage_results.extend(
                    (
                        {"name": "native_observation", "status": "PASS"},
                        {"name": "native_audit", "status": "PASS"},
                        {"name": "unit_resolution_and_conversion", "status": "PASS"},
                        {"name": "canonical_source_roundtrip", "status": "PASS"},
                    )
                )
                _verify_conversion_generations(
                    restored.value,
                    restored.semantic_digest,
                    port,
                    publication.directory / "proof",
                    stage_results,
                )
            if report_output is not None:
                _write_report(
                    report_output, converted.report_document(observed_units, target_units)
                )
            publication.commit(lambda candidate: load(candidate / "board.toml"))
    except PlainEDAError as error:
        if (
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
                _write_report(report_output, report)
            except OSError as report_error:
                diagnostic = error.diagnostic
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    diagnostic.location,
                    f"{diagnostic.remedy} The conversion report could not be written: "
                    f"{report_error}",
                ) from error
            diagnostic = error.diagnostic
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                diagnostic.location,
                diagnostic.remedy,
                str(report_output),
            ) from error
        raise
    return destination / "board.toml"


def _verify_conversion_generations(
    board: Board,
    source_digest: str,
    port: BoardPort,
    proof: Path,
    stages: list[dict[str, str]],
) -> None:
    """Prove converted Board source can rebuild twice without the observed original."""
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
            lambda: port.materialize(plan, materialization),
            stages,
        )
        reopened = _run_stage(
            f"generation_{generation}_reopen",
            lambda: port.observe_reopened(native, directory / "reopen"),
            stages,
        )

        def verify_reopened() -> BoardObservation:
            audit(reopened, port)
            changes = compare(
                value, reopened.board, technology_defaults=reopened.technology_defaults
            )
            if changes:
                raise PlainEDAError(
                    "BOARD_UNIT_CONVERSION_REOPEN_MISMATCH",
                    "Converted Board source differs from its independent native reopen.",
                    changes[0].path,
                    "Review the retained conversion proof before publishing the source.",
                )
            return reopened

        return _run_stage(f"generation_{generation}_semantic_compare", verify_reopened, stages)

    first_source = proof / "generation-1-source"
    first_source.mkdir()
    first_root = _run_stage(
        "generation_1_source_write",
        lambda: write_board_source(board, first_source / "board.toml"),
        stages,
    )
    first = build_and_observe(load_source(first_root).value, source_digest, 1)

    def generate_second_source():
        second_source = proof / "generation-2-source"
        second_root = write_board_source(first.board, second_source / "board.toml")
        second = load_source(second_root)
        if compare(first.board, second.value):
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_SOURCE_MISMATCH",
                "Source-only generation two changed the converted Board state.",
            )
        return second

    second = _run_stage("generation_2_source_generation", generate_second_source, stages)
    build_and_observe(second.value, second.semantic_digest, 2)
