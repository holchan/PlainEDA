"""Resolve typed scenes and publish independently observed Capture materializations."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Literal

from plaineda.capture.ports import CapturePort, SchematicProjection
from plaineda.capture.report import CaptureExtractionReport
from plaineda.core.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.source_graph import Resolved, SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.schematic.comparison import state as authoring_state
from plaineda.schematic.model import (
    Schematic,
)
from plaineda.schematic.source import (
    layout as layout,
)
from plaineda.schematic.source import (
    load as load,
)
from plaineda.schematic.source import (
    load_page as load_page,
)
from plaineda.schematic.source import (
    page_source_data as page_source_data,
)
from plaineda.schematic.source import (
    resolve_page as resolve_page,
)
from plaineda.schematic.source import (
    resolve_symbol as resolve_symbol,
)
from plaineda.schematic.source import (
    source_data as source_data,
)
from plaineda.schematic.source import (
    write_source as write_source,
)
from plaineda.schematic.source import (
    write_sources as write_sources,
)
from plaineda.symbol.source import resolve_document as resolve_document
from plaineda.symbol.source import resolve_unit as resolve_unit


def extract(
    native: Path,
    destination: Path,
    state: Path,
    capture: CapturePort,
    projection: SchematicProjection,
    *,
    replace: bool = False,
    keep_previous: bool = False,
    mode: Literal["normal", "debug"] = "normal",
    report_output: Path | None = None,
) -> Path:
    native = native.resolve()
    report = CaptureExtractionReport(
        report_output or CaptureExtractionReport.path_for(state),
        native,
        destination,
        "schematic",
        mode,
        replace=replace,
        keep_previous=keep_previous,
    )
    report.write()
    try:
        destination_before = content_digest(destination)
    except (OSError, PlainEDAError):
        destination_before = "unavailable"
    try:
        report.begin("capture_runtime_resolution")
        report.complete("capture_runtime_resolution")
        report.begin("native_input_validation")
        if native.suffix.lower() != ".dsn" or not native.is_file():
            raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an existing DSN.", str(native))
        input_digest = content_digest(native)
        report.complete("native_input_validation")
        with Publication(
            destination,
            state,
            replace=replace,
            inputs=((native, input_digest),),
            keep_previous=keep_previous,
        ) as publication:
            isolated = publication.directory / "observe"
            isolated.mkdir()
            copied = isolated / native.name
            shutil.copyfile(native, copied)
            report.begin("native_observation")
            observed = capture.observe_schematic(copied, isolated / "observation")
            value = observed.value
            report.value(
                "observed_counts",
                {
                    "pages": len(value.pages),
                    "symbol_definitions": len(value.definitions),
                    "instances": sum(len(page.instances) for page in value.pages),
                    "wires": sum(len(page.wires) for page in value.pages),
                    "connections": sum(len(page.connections) for page in value.pages),
                    "bus_entries": sum(len(page.bus_entries) for page in value.pages),
                },
            )
            report.complete("native_observation")
            report.begin("native_topology_verification")
            capture.verify_topology(value, observed)
            report.complete("native_topology_verification")
            report.begin("native_flat_verification")
            capture.verify_flat(value, copied, isolated / "flat")
            report.complete("native_flat_verification")
            report.begin("canonical_source_serialization")
            source = write_sources(value, publication.staged)
            report.complete("canonical_source_serialization")
            report.begin("canonical_source_validation")
            _validate_sources(value, source)
            report.complete("canonical_source_validation")

            if mode == "debug":
                proof = publication.directory / "debug-proof"
                proof.mkdir()
                source_0 = publication.staged / "schematic.toml"
                generation_1 = proof / "generation-1.dsn"
                report.begin("generation_1_source_only_build_reopen")
                _build_native(
                    load(source_0),
                    generation_1,
                    proof / "generation-1-build",
                    capture,
                    projection,
                )
                report.complete("generation_1_source_only_build_reopen")

                report.begin("generation_1_independent_extract")
                schematic_1, source_1 = _extract_candidate(
                    generation_1,
                    proof / "generation-1-source",
                    proof / "generation-1-extract",
                    capture,
                    projection,
                )
                report.complete("generation_1_independent_extract")
                report.begin("generation_1_source_comparison")
                if projection(schematic_1) != projection(value):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_1_MISMATCH",
                        "Generation one extracted source differs from the original observation.",
                    )
                report.complete("generation_1_source_comparison")

                generation_2 = proof / "generation-2.dsn"
                report.begin("generation_2_source_only_build_reopen")
                _build_native(
                    load(source_1),
                    generation_2,
                    proof / "generation-2-build",
                    capture,
                    projection,
                )
                report.complete("generation_2_source_only_build_reopen")
                report.begin("generation_2_independent_extract")
                schematic_2, _ = _extract_candidate(
                    generation_2,
                    proof / "generation-2-source",
                    proof / "generation-2-extract",
                    capture,
                    projection,
                )
                report.complete("generation_2_independent_extract")
                report.begin("generation_2_source_comparison")
                if projection(schematic_2) != projection(schematic_1):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_2_MISMATCH",
                        "Generation two extracted source differs from generation one.",
                    )
                report.complete("generation_2_source_comparison")

            report.begin("input_integrity")
            input_after = _raw_file_sha256(native)
            if input_after != report.fields["input_sha256_before"]:
                raise PlainEDAError(
                    "INPUT_CHANGED", "The original DSN changed during extraction.", str(native)
                )
            report.complete("input_integrity")
            report.begin("canonical_source_publication")
            publication.commit(
                lambda candidate: _validate_sources(value, candidate / "schematic.toml")
            )
            report.complete("canonical_source_publication")
        report.finish(
            input_after=_raw_file_sha256(native),
            destination_digest=content_digest(destination),
        )
    except BaseException as error:
        try:
            input_after = _raw_file_sha256(native)
        except OSError:
            input_after = "unavailable"
        try:
            destination_after = content_digest(destination)
        except (OSError, PlainEDAError):
            destination_after = "unavailable"
        report.fail(
            error,
            input_after=input_after,
            destination_before=destination_before,
            destination_after=destination_after,
        )
        if isinstance(error, PlainEDAError):
            diagnostic = error.diagnostic
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                diagnostic.location,
                diagnostic.remedy,
                str(report.path),
            ) from error
        raise
    return destination / "schematic.toml"


def _raw_file_sha256(path: Path) -> str:
    digest_value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest_value.update(chunk)
    return digest_value.hexdigest()


def build(
    artifact: Path,
    destination: Path,
    state: Path,
    capture: CapturePort,
    projection: SchematicProjection,
    *,
    replace: bool = False,
    graph: SourceGraph | None = None,
) -> Path:
    resolved = load(artifact, graph)
    if destination.suffix.lower() != ".dsn":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Schematic build output must be a DSN.")
    with Publication(
        destination,
        state,
        replace=replace,
        inputs=resolved.snapshot.publication_inputs,
        input_guard=resolved.snapshot.verify_bindings,
    ) as publication:
        staging = publication.directory / "materialize"
        native = publication.directory / "design.dsn"
        _build_native(resolved, native, staging, capture, projection)
        shutil.copyfile(native, publication.staged)
        publication.commit(lambda candidate: content_digest(candidate))
    return destination


def _build_native(
    resolved: Resolved[Schematic],
    destination: Path,
    staging: Path,
    capture: CapturePort,
    projection: SchematicProjection,
) -> None:
    """Run the production plan, materialize, independent reopen and topology checks."""
    if destination.suffix.lower() != ".dsn":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Schematic build output must be a DSN.")
    staging.mkdir(parents=True, exist_ok=True)
    planned_xml, native = staging / "plan.xml", staging / "design.dsn"
    planned = capture.plan_schematic(resolved.value, planned_xml)
    if projection(planned, expected=resolved.value) != projection(resolved.value):
        raise PlainEDAError(
            "BUILD_PLAN_MISMATCH", "The native plan changed authored Schematic state."
        )
    capture.materialize_schematic(resolved.value, planned_xml, native, staging)
    observed = capture.observe_schematic(native, staging / "observer")
    capture.verify_topology(resolved.value, observed)
    capture.verify_flat(resolved.value, native, staging / "flat")
    if projection(observed.value, expected=planned) != projection(planned):
        raise PlainEDAError(
            "NATIVE_SEMANTIC_MISMATCH",
            "Reopened DSN differs from authored Schematic state.",
            str(native),
        )
    resolved.snapshot.verify()
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(native, destination)


def _extract_candidate(
    native: Path,
    destination: Path,
    staging: Path,
    capture: CapturePort,
    projection: SchematicProjection,
) -> tuple[Schematic, Path]:
    """Observe native topology, serialize sources and validate their semantic fixed point."""
    staging.mkdir(parents=True, exist_ok=True)
    isolated = staging / "observe"
    isolated.mkdir()
    copied = isolated / native.name
    shutil.copyfile(native, copied)
    observed = capture.observe_schematic(copied, isolated / "observation")
    value = observed.value
    capture.verify_topology(value, observed)
    capture.verify_flat(value, copied, isolated / "flat")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_path = write_sources(value, destination)
    _validate_sources(value, source_path)
    return value, source_path


def _validate_sources(expected: Schematic, source: Path) -> None:
    """Check authored state and the self-contained published source closure."""
    resolved = load(source)
    changes = compare(
        authoring_state(expected, published=True),
        authoring_state(resolved.value, published=True),
    )
    if changes:
        change = changes[0]
        raise PlainEDAError(
            "CANONICAL_ROUNDTRIP_MISMATCH",
            f"Schematic source serialization changed {change.path}: "
            f"{change.before!r} -> {change.after!r}.",
            change.path,
        )
    for item in resolved.snapshot.inputs:
        if not item.path.resolve().is_relative_to(source.parent.resolve()):
            raise PlainEDAError(
                "CANONICAL_ROUNDTRIP_MISMATCH",
                "Extracted Schematic sources must include their dependencies within the package.",
                str(item.path),
            )
    resolved.snapshot.verify()
