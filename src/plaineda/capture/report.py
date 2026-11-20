"""Durable extraction-stage reports shared by the Capture source engines."""

from __future__ import annotations

import hashlib
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.transactions import content_digest

_DEBUG_STAGES = (
    "generation_1_source_only_build_reopen",
    "generation_1_independent_extract",
    "generation_1_source_comparison",
    "generation_2_source_only_build_reopen",
    "generation_2_independent_extract",
    "generation_2_source_comparison",
)


def _raw_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid4().hex}.new")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(dumps(document))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class CaptureExtractionReport:
    """Record measured input integrity and the stages an extraction really ran."""

    def __init__(
        self,
        path: Path,
        native: Path,
        destination: Path,
        domain: str,
        mode: str,
        *,
        replace: bool,
        keep_previous: bool,
    ) -> None:
        self.path = path.absolute()
        self.native = native.resolve()
        self.destination = destination.absolute()
        self.started = time.perf_counter()
        self.stage_rows: list[dict[str, str]] = [
            {"name": name, "status": "NOT_RUN"}
            for name in (
                "native_input_validation",
                "capture_runtime_resolution",
                "native_observation",
                *(
                    ("native_topology_verification", "native_flat_verification")
                    if domain == "schematic"
                    else ()
                ),
                "canonical_source_serialization",
                "canonical_source_validation",
                *_DEBUG_STAGES,
                "input_integrity",
                "canonical_source_publication",
            )
        ]
        if mode == "normal":
            for row in self.stage_rows:
                if row["name"] in _DEBUG_STAGES:
                    row["reason"] = "normal_mode_skips_debug_proof"
        try:
            before = _raw_sha256(self.native)
            input_bytes = self.native.stat().st_size
        except OSError:
            before = "unavailable"
            input_bytes = -1
        self.fields: dict[str, object] = {
            "schema": "plaineda/capture-extraction-report/1",
            "report_path": str(self.path),
            "input_path": str(self.native),
            "input_type": self.native.suffix.lower().lstrip("."),
            "domain": domain,
            "native_profile_version": "NOT_OBSERVED_BY_CAPTURE_PORT",
            "native_license": "NOT_OBSERVED_BY_CAPTURE_PORT",
            "mode": mode,
            "artifact_tier": "NOT_APPLICABLE_CAPTURE",
            "units_accuracy": "NOT_APPLICABLE_CAPTURE",
            "flags": Table((("keep_previous", keep_previous), ("replace", replace))),
            "destination": str(self.destination),
            "operation_status": "IN_PROGRESS",
            "publication_status": "NOT_ATTEMPTED",
            "canonical_source_published": False,
            "input_sha256_before": before,
            "input_sha256_after": "",
            "input_bytes": input_bytes,
            "input_unchanged": False,
            "warnings": "NOT_REPORTED_BY_CAPTURE_PORT",
            "stages": self.stage_rows,
            "started_utc": datetime.now(UTC).isoformat(),
        }

    @classmethod
    def path_for(cls, state: Path) -> Path:
        return state / "extraction-reports" / f"{uuid4()}.toml"

    def write(self) -> None:
        self.fields["stages"] = self.stage_rows
        _write(self.path, table(freeze(self.fields)))

    def value(self, key: str, value: object) -> None:
        self.fields[key] = value
        self.write()

    def begin(self, name: str) -> None:
        row = next(row for row in self.stage_rows if row["name"] == name)
        row["status"] = "RUNNING"
        row.pop("reason", None)
        self.write()

    def complete(self, name: str) -> None:
        row = next(row for row in self.stage_rows if row["name"] == name)
        row["status"] = "PASS"
        self.write()

    def fail(
        self,
        error: BaseException,
        *,
        input_after: str,
        destination_before: str,
        destination_after: str,
    ) -> None:
        diagnostic = error.diagnostic if isinstance(error, PlainEDAError) else None
        blocked = isinstance(error, KeyboardInterrupt) or (
            diagnostic is not None
            and diagnostic.code in {"NATIVE_TIMEOUT", "OPERATION_CANCELLED", "TIMEOUT"}
        )
        current = next((row for row in self.stage_rows if row["status"] == "RUNNING"), None)
        if current is not None:
            current["status"] = "BLOCKED" if blocked else "FAIL"
            current["error_code"] = (
                diagnostic.code if diagnostic is not None else type(error).__name__
            )
            self.fields["failed_stage"] = current["name"]
        for row in self.stage_rows:
            if row["status"] == "NOT_RUN" and "reason" not in row:
                row["reason"] = "operation_stopped_before_stage"
        unchanged = input_after != "unavailable" and input_after == self.fields.get(
            "input_sha256_before"
        )
        previous_preserved = (
            destination_before not in {"unavailable", "absent"}
            and destination_after == destination_before
        )
        self.fields.update(
            {
                "operation_status": "BLOCKED" if blocked else "FAILED",
                "publication_status": (
                    "PREVIOUS_GENERATION_PRESERVED"
                    if previous_preserved
                    else "NOT_PUBLISHED"
                    if destination_before == destination_after
                    else "RECOVERY_REQUIRED"
                ),
                "canonical_source_published": False,
                "input_sha256_after": input_after,
                "input_unchanged": unchanged,
                "error_code": diagnostic.code if diagnostic is not None else type(error).__name__,
                "error_message": diagnostic.message if diagnostic is not None else str(error),
                "error_location": diagnostic.location if diagnostic is not None else "",
                "error_remedy": diagnostic.remedy if diagnostic is not None else "",
                "destination_digest_before": destination_before,
                "destination_digest_after": destination_after,
                "elapsed_seconds": str(round(time.perf_counter() - self.started, 6)),
                "stages": self.stage_rows,
            }
        )
        self.write()

    def finish(self, *, input_after: str, destination_digest: str) -> None:
        self.fields.update(
            {
                "operation_status": "COMPLETED",
                "publication_status": "PUBLISHED",
                "canonical_source_published": True,
                "input_sha256_after": input_after,
                "input_unchanged": input_after == self.fields.get("input_sha256_before"),
                "canonical_source_digest": destination_digest,
                "destination": str(self.destination.resolve()),
                "elapsed_seconds": str(round(time.perf_counter() - self.started, 6)),
                "stages": self.stage_rows,
            }
        )
        self.write()


def record_runtime_failure(
    report_path: Path,
    native: Path,
    destination: Path,
    domain: str,
    mode: str,
    error: BaseException,
    *,
    replace: bool = False,
    keep_previous: bool = False,
) -> None:
    """Persist a truthful report when Capture runtime discovery fails pre-engine."""
    report = CaptureExtractionReport(
        report_path,
        native,
        destination,
        domain,
        mode,
        replace=replace,
        keep_previous=keep_previous,
    )
    report.write()
    input_stage = next(row for row in report.stage_rows if row["name"] == "native_input_validation")
    input_stage["reason"] = "runtime_resolution_failed_before_engine_validation"
    report.begin("capture_runtime_resolution")
    try:
        input_after = _raw_sha256(native)
    except OSError:
        input_after = "unavailable"
    try:
        destination_digest = content_digest(destination)
    except (OSError, PlainEDAError):
        destination_digest = "unavailable"
    report.fail(
        error,
        input_after=input_after,
        destination_before=destination_digest,
        destination_after=destination_digest,
    )
