"""Resolve declared Symbol sources and atomically publish verified native libraries."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Literal

from plaineda.capture.defaults import effective as effective_defaults
from plaineda.capture.defaults import sparse as sparse_defaults
from plaineda.capture.ports import CapturePort, SymbolProjection
from plaineda.capture.report import CaptureExtractionReport
from plaineda.core.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.source_graph import Resolved, SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.symbol.comparison import collection as collection_state
from plaineda.symbol.model import (
    Library,
)
from plaineda.symbol.source import (
    COLLECTION_SCHEMA as COLLECTION_SCHEMA,
)
from plaineda.symbol.source import (
    collection_data as collection_data,
)
from plaineda.symbol.source import (
    layout as layout,
)
from plaineda.symbol.source import (
    load as load,
)
from plaineda.symbol.source import (
    load_collection as load_collection,
)
from plaineda.symbol.source import (
    resolve_document as resolve_document,
)
from plaineda.symbol.source import (
    resolve_unit as resolve_unit,
)
from plaineda.symbol.source import (
    source_data as source_data,
)
from plaineda.symbol.source import (
    unit_documents as unit_documents,
)
from plaineda.symbol.source import (
    unit_source_data as unit_source_data,
)
from plaineda.symbol.source import (
    write_collection as write_collection,
)
from plaineda.symbol.source import (
    write_source as write_source,
)


def semantic_state(
    value: Library,
    *,
    projection: SymbolProjection,
    expected: Library | None = None,
) -> Table:
    # Native collection ordering is not semantic; Unit and pin mappings preserve their order.
    defaults = sparse_defaults(effective_defaults(value.defaults, "symbol"), "symbol")
    expected_symbols = (
        {(str(symbol.role), symbol.name): symbol for symbol in expected.symbols}
        if expected is not None
        else {}
    )
    return Table(
        (
            ("defaults", defaults),
            (
                "symbols",
                tuple(
                    projection(
                        symbol,
                        expected=expected_symbols.get((str(symbol.role), symbol.name)),
                    )
                    for symbol in sorted(
                        value.symbols, key=lambda item: (str(item.role), item.name)
                    )
                ),
            ),
        )
    )


def extract(
    native: Path,
    destination: Path,
    state: Path,
    capture: CapturePort,
    projection: SymbolProjection,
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
        "symbol",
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
        if native.suffix.lower() != ".olb" or not native.is_file():
            raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an existing OLB.", str(native))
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
            copy = isolated / "source.olb"
            shutil.copyfile(native, copy)
            report.begin("native_observation")
            library = capture.observe_symbols(copy, isolated / "observation")
            report.value(
                "observed_counts",
                {
                    "symbols": len(library.symbols),
                    "units": sum(len(symbol.units) for symbol in library.symbols),
                    "views": sum(
                        len(unit.views) for symbol in library.symbols for unit in symbol.units
                    ),
                    "pins": sum(
                        len(view.pins)
                        for symbol in library.symbols
                        for unit in symbol.units
                        for view in unit.views
                    ),
                    "graphics": sum(
                        len(view.graphics)
                        for symbol in library.symbols
                        for unit in symbol.units
                        for view in unit.views
                    ),
                    "labels": sum(
                        len(view.labels)
                        for symbol in library.symbols
                        for unit in symbol.units
                        for view in unit.views
                    ),
                },
            )
            report.complete("native_observation")
            publication.staged.mkdir()
            report.begin("canonical_source_serialization")
            write_collection(library, publication.staged / "collection.toml")
            report.complete("canonical_source_serialization")
            report.begin("canonical_source_validation")
            _validate_sources(library, publication.staged / "collection.toml")
            report.complete("canonical_source_validation")

            if mode == "debug":
                proof = publication.directory / "debug-proof"
                proof.mkdir()
                source_0 = publication.staged / "collection.toml"
                generation_1 = proof / "generation-1.olb"
                report.begin("generation_1_source_only_build_reopen")
                _build_native(
                    load_collection(source_0),
                    generation_1,
                    proof / "generation-1-build",
                    capture,
                    projection,
                )
                report.complete("generation_1_source_only_build_reopen")

                report.begin("generation_1_independent_extract")
                library_1, source_1 = _extract_candidate(
                    generation_1,
                    proof / "generation-1-source",
                    proof / "generation-1-extract",
                    capture,
                )
                report.complete("generation_1_independent_extract")
                report.begin("generation_1_source_comparison")
                if semantic_state(
                    library_1, projection=projection, expected=library
                ) != semantic_state(library, projection=projection):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_1_MISMATCH",
                        "Generation one extracted source differs from the original observation.",
                    )
                report.complete("generation_1_source_comparison")

                generation_2 = proof / "generation-2.olb"
                report.begin("generation_2_source_only_build_reopen")
                _build_native(
                    load_collection(source_1),
                    generation_2,
                    proof / "generation-2-build",
                    capture,
                    projection,
                )
                report.complete("generation_2_source_only_build_reopen")
                report.begin("generation_2_independent_extract")
                library_2, _ = _extract_candidate(
                    generation_2,
                    proof / "generation-2-source",
                    proof / "generation-2-extract",
                    capture,
                )
                report.complete("generation_2_independent_extract")
                report.begin("generation_2_source_comparison")
                if semantic_state(
                    library_2, projection=projection, expected=library_1
                ) != semantic_state(library_1, projection=projection):
                    raise PlainEDAError(
                        "CAPTURE_GENERATION_2_MISMATCH",
                        "Generation two extracted source differs from generation one.",
                    )
                report.complete("generation_2_source_comparison")

            report.begin("input_integrity")
            input_after = _raw_file_sha256(native)
            if input_after != report.fields["input_sha256_before"]:
                raise PlainEDAError(
                    "INPUT_CHANGED", "The original OLB changed during extraction.", str(native)
                )
            report.complete("input_integrity")
            report.begin("canonical_source_publication")
            publication.commit(
                lambda candidate: _validate_sources(library, candidate / "collection.toml")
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
    return destination / "collection.toml"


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
    projection: SymbolProjection,
    *,
    replace: bool = False,
    graph: SourceGraph | None = None,
) -> Path:
    resolved = load_collection(artifact, graph)
    if destination.suffix.lower() != ".olb":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Symbol build output must be an .olb file.")
    with Publication(
        destination,
        state,
        replace=replace,
        inputs=resolved.snapshot.publication_inputs,
        input_guard=resolved.snapshot.verify_bindings,
    ) as publication:
        staging = publication.directory / "materialize"
        native = publication.directory / "library.olb"
        _build_native(resolved, native, staging, capture, projection)
        shutil.copyfile(native, publication.staged)
        publication.commit(lambda candidate: content_digest(candidate))
    return destination


def _build_native(
    resolved: Resolved[Library],
    destination: Path,
    staging: Path,
    capture: CapturePort,
    projection: SymbolProjection,
) -> None:
    """Run the production plan, materialize, independent reopen and semantic compare."""
    if destination.suffix.lower() != ".olb":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Symbol build output must be an .olb file.")
    staging.mkdir(parents=True, exist_ok=True)
    planned_xml = staging / "input.xml"
    native = staging / "library.olb"
    planned = capture.plan_symbols(resolved.value, planned_xml)
    planned_state = semantic_state(planned, projection=projection, expected=resolved.value)
    if planned_state != semantic_state(resolved.value, projection=projection):
        raise PlainEDAError("BUILD_PLAN_MISMATCH", "The native plan changed Symbol state.")
    capture.materialize_symbols(resolved.value, planned_xml, native, staging)
    observed = capture.observe_symbols(native, staging / "observer")
    if planned_state != semantic_state(observed, projection=projection, expected=resolved.value):
        raise PlainEDAError(
            "NATIVE_SEMANTIC_MISMATCH",
            "Reopened OLB differs from resolved Symbol semantics.",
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
) -> tuple[Library, Path]:
    """Observe a native generation and write/validate its canonical source package."""
    staging.mkdir(parents=True, exist_ok=True)
    isolated = staging / "observe"
    isolated.mkdir()
    copied = isolated / "source.olb"
    shutil.copyfile(native, copied)
    library = capture.observe_symbols(copied, isolated / "observation")
    destination.mkdir(parents=True, exist_ok=True)
    source_path = write_collection(library, destination / "collection.toml")
    _validate_sources(library, source_path)
    return library, source_path


def _validate_sources(expected: Library, source: Path) -> None:
    """Check authored selectors and the self-contained published source closure."""
    resolved = load_collection(source)
    reconstructed = resolved.value
    changes = compare(
        collection_state(expected.symbols, expected.defaults, published=True),
        collection_state(reconstructed.symbols, reconstructed.defaults, published=True),
    )
    if changes:
        change = changes[0]
        raise PlainEDAError(
            "CANONICAL_ROUNDTRIP_MISMATCH",
            f"Symbol source serialization changed {change.path}: "
            f"{change.before!r} -> {change.after!r}.",
            change.path,
        )
    for item in resolved.snapshot.inputs:
        if not item.path.resolve().is_relative_to(source.parent.resolve()):
            raise PlainEDAError(
                "CANONICAL_ROUNDTRIP_MISMATCH",
                "Extracted Symbol sources must include their dependencies within the package.",
                str(item.path),
            )
    resolved.snapshot.verify()
