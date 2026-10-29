"""Plan source-isolated Boards and publish only independently verified materializations."""

from __future__ import annotations

import shutil
from pathlib import Path

from plaineda.board.comparison import compare
from plaineda.board.model import Board
from plaineda.board.ports import BoardBuildPlan, BoardObservation, BoardPort
from plaineda.board.source import load, required_features, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import resolve_extraction_units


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
    unit: str | None = None,
    accuracy: int | None = None,
    project_unit: str | None = None,
    project_accuracy: int | None = None,
    report_output: Path | None = None,
) -> Path:
    native = native.resolve()
    if native.suffix.lower() != ".brd" or not native.is_file():
        raise PlainEDAError("BOARD_NATIVE_TYPE", "Select an existing .brd file.", str(native))
    with Publication(
        destination, state, replace=replace, inputs=((native, content_digest(native)),)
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
                "BOARD_CANONICAL_ROUNDTRIP_MISMATCH", "Board source serialization changed state."
            )

        if target_units != observed_units:
            _verify_conversion_generations(
                restored.value,
                restored.semantic_digest,
                port,
                publication.directory / "proof",
            )
        if report_output is not None:
            report_output.parent.mkdir(parents=True, exist_ok=True)
            report_output.write_text(
                dumps(converted.report_document(observed_units, target_units)),
                encoding="utf-8",
                newline="\n",
            )
        publication.commit(lambda candidate: load(candidate / "board.toml"))
    return destination / "board.toml"


def _verify_conversion_generations(
    board: Board, source_digest: str, port: BoardPort, proof: Path
) -> None:
    """Prove converted Board source can rebuild twice without the observed original."""
    from plaineda.board.source import load as load_source
    from plaineda.board.source import write_source as write_board_source

    proof.mkdir(parents=True)

    def build_and_observe(
        value: Board, digest: str, generation: int
    ) -> BoardObservation:
        directory = proof / f"generation-{generation}"
        directory.mkdir()
        features = required_features(value)
        plan = BoardBuildPlan(value, digest, features)
        materialization = directory / "materialize"
        materialization.mkdir()
        native = port.materialize(plan, materialization)
        reopened = port.observe_reopened(native, directory / "reopen")
        audit(reopened, port)
        changes = compare(value, reopened.board, technology_defaults=reopened.technology_defaults)
        if changes:
            raise PlainEDAError(
                "BOARD_UNIT_CONVERSION_REOPEN_MISMATCH",
                "Converted Board source differs from its independent native reopen.",
                changes[0].path,
                "Review the retained conversion proof before publishing the source.",
            )
        return reopened

    first = build_and_observe(board, source_digest, 1)
    second_source = proof / "generation-2-source"
    second_root = write_board_source(first.board, second_source / "board.toml")
    second = load_source(second_root)
    if compare(first.board, second.value):
        raise PlainEDAError(
            "BOARD_UNIT_CONVERSION_SOURCE_MISMATCH",
            "Source-only generation two changed the converted Board state.",
        )
    build_and_observe(second.value, second.semantic_digest, 2)
