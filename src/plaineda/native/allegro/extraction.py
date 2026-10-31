"""Publish readable native extraction only after closed, source-isolated proofs."""

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import (
    EntityId,
    QuantizationPolicy,
    Units,
    number,
    resolve_extraction_units,
)
from plaineda.footprint.artwork import Point
from plaineda.footprint.package import Footprint
from plaineda.footprint.unit_conversion import ConvertedFootprint, convert_sources_units
from plaineda.native.allegro import families, metadata, preservation, step, vias
from plaineda.native.allegro.artwork_plan import point
from plaineda.native.allegro.attachment_reader import capture
from plaineda.native.allegro.build import (
    NATIVE_UNITS,
    build,
    require_certified_accuracy,
    verification_report,
)
from plaineda.native.allegro.observation import Observation, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import string
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import Decoded, read, read_units

_EXTRACTION_STAGES = (
    "runtime_discovery",
    "input_fingerprint",
    "prepare_diagnostics",
    "native_observation",
    "source_decode",
    "unit_resolution_and_preflight",
    "unit_conversion",
    "factory_baseline",
    "preservation_audit",
    "preservation_requirement",
    "generation_1_source_write",
    "generation_1_build",
    "generation_1_reopen",
    "generation_1_comparison",
    "geometry_preservation_audit",
    "source_relocation",
    "generation_2_build",
    "generation_2_reopen",
    "generation_2_comparison",
    "input_integrity",
    "canonical_source_publication",
)

_DEBUG_STAGES = frozenset(
    {
        "generation_1_source_write",
        "generation_1_build",
        "generation_1_reopen",
        "generation_1_comparison",
        "geometry_preservation_audit",
        "source_relocation",
        "generation_2_build",
        "generation_2_reopen",
        "generation_2_comparison",
    }
)


class _ExtractionReport:
    """Durably record one extraction run without claiming work that did not run."""

    def __init__(self, path: Path, source: Path, destination: Path, mode: str) -> None:
        self.path = path
        self.source = source
        self.destination = destination.absolute()
        self.destination_preexisting = self.destination.exists()
        self.active_stage = ""
        self.stages: list[dict[str, str]] = [
            {
                "name": name,
                "status": "NOT_RUN",
                **(
                    {"reason": "normal_mode_skips_debug_proof"}
                    if mode == "normal" and name in _DEBUG_STAGES
                    else {}
                ),
            }
            for name in _EXTRACTION_STAGES
        ]
        self.fields: dict[str, object] = {
            "schema": "plaineda/footprint-extraction-report/1",
            "report_path": str(path),
            "source": str(source.absolute()),
            "destination": str(self.destination),
            "mode": mode,
            "operation_status": "IN_PROGRESS",
            "publication_status": "NOT_ATTEMPTED",
            "canonical_source_published": False,
            "stages": self.stages,
        }

    def write(self) -> None:
        from plaineda.core.document import dumps, freeze

        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(dumps(table(freeze(self.fields))))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def stage(self, name: str, status: str, *, error_code: str = "") -> None:
        row = next(row for row in self.stages if row["name"] == name)
        row["status"] = status
        row.pop("reason", None)
        if error_code:
            row["error_code"] = error_code
        else:
            row.pop("error_code", None)
        self.fields["stages"] = self.stages

    def begin(self, name: str) -> None:
        self.active_stage = name
        self.stage(name, "RUNNING")
        if name == "canonical_source_publication":
            self.fields["publication_status"] = "IN_PROGRESS"
        self.write()

    def complete(self, name: str) -> None:
        self.stage(name, "COMPLETED")
        self.active_stage = ""
        if name == "canonical_source_publication":
            self.fields["canonical_source_published"] = True
            self.fields["publication_status"] = "PUBLISHED"
        self.write()

    def value(self, name: str, value: object) -> None:
        self.fields[name] = value
        self.write()

    def values(self, selected: dict[str, object]) -> None:
        self.fields.update(selected)
        self.write()

    def conversion(self, document: object) -> None:
        from plaineda.core.document import Table

        if not isinstance(document, Table):
            raise TypeError("Footprint conversion report must be a TOML table.")
        for key, value in document.entries:
            if key != "schema":
                self.fields[key] = value
        self.write()

    def finish(self) -> None:
        try:
            self.fields["input_digest_after"] = content_digest(self.source.resolve())
            before = self.fields.get("input_digest_before")
            if isinstance(before, str):
                self.fields["input_unchanged"] = before == self.fields["input_digest_after"]
        except (OSError, ValueError):
            pass
        self.fields["operation_status"] = "SUCCEEDED"
        self.fields["finished_at"] = datetime.now().astimezone().isoformat()
        self.write()

    def fail(self, error: BaseException, *, interrupted: bool = False) -> None:
        from plaineda.core.diagnostics import PlainEDAError

        if isinstance(error, PlainEDAError):
            diagnostic = error.diagnostic
            code = diagnostic.code
            self.fields["error_code"] = code
            self.fields["error_message"] = diagnostic.message
            self.fields["error_location"] = diagnostic.location
            self.fields["error_remedy"] = diagnostic.remedy
            status = (
                "INCONCLUSIVE"
                if code == "NATIVE_TIMEOUT"
                else "INTERRUPTED"
                if code == "CANCELLED" or interrupted
                else "REFUSED"
            )
        else:
            code = "CANCELLED" if interrupted else type(error).__name__
            self.fields["error_code"] = code
            self.fields["error_message"] = str(error)
            status = "INTERRUPTED" if interrupted else "FAILED"
        self.fields["operation_status"] = status
        self.fields["failed_stage"] = self.active_stage
        self.fields["error_type"] = type(error).__name__
        if self.active_stage:
            self.stage(
                self.active_stage,
                "BLOCKED" if status in {"INCONCLUSIVE", "INTERRUPTED"} else "FAILED",
                error_code=code,
            )
        if self.active_stage == "canonical_source_publication":
            if not self.destination_preexisting and not self.destination.exists():
                self.fields["canonical_source_published"] = False
                self.fields["publication_status"] = "NOT_PUBLISHED"
            else:
                self.fields["canonical_source_published"] = "UNKNOWN"
                self.fields["publication_status"] = "UNKNOWN"
        elif self.fields.get("canonical_source_published") is not True:
            self.fields["canonical_source_published"] = False
            self.fields["publication_status"] = "NOT_PUBLISHED"
        try:
            self.fields["input_digest_after"] = content_digest(self.source.resolve())
            before = self.fields.get("input_digest_before")
            if isinstance(before, str):
                self.fields["input_unchanged"] = before == self.fields["input_digest_after"]
        except (OSError, ValueError):
            pass
        self.fields["finished_at"] = datetime.now().astimezone().isoformat()
        self.write()


def _decode(
    source: Path,
    observed: Observation,
    directory: Path,
    runtime: Runtime,
    artifact: EntityId,
    name: str,
) -> Decoded:
    frame = metadata.read(observed)
    recovered = step.recover(
        source,
        directory,
        runtime,
        observed,
        read_units(observed),
        frame.catalog.step_models if frame else (),
    )
    return read(observed, artifact, name, recovered_step=recovered)


def _require_certified_target(
    source: Path,
    observed_units: Units,
    target_units: Units,
    report_path: Path,
) -> None:
    try:
        require_certified_accuracy(target_units)
    except PlainEDAError as exc:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            dumps(
                table(
                    freeze(
                        {
                            "profile": "Allegro 25.1 Footprint",
                            "source": str(source),
                            "observed_units": observed_units.name,
                            "observed_accuracy": observed_units.accuracy,
                            "requested_target_units": target_units.name,
                            "requested_target_accuracy": target_units.accuracy,
                            "source_accuracy_preserved": True,
                            "silent_downgrade": False,
                            "reconstruction": "NOT_CERTIFIED",
                            "canonical_source_published": False,
                            "reason": (
                                "The original design grid is outside the documented "
                                "Footprint geometry-build profile. Setter persistence "
                                "does not certify geometric construction."
                            ),
                        }
                    )
                )
            ),
            encoding="utf-8",
            newline="\n",
        )
        raise PlainEDAError(
            "NATIVE_ACCURACY_NOT_CERTIFIED",
            f"Faithful Footprint reconstruction is not certified for "
            f"{target_units.name}/{target_units.accuracy}. The observed source "
            f"grid {observed_units.name}/{observed_units.accuracy} was retained; "
            "no downgrade or source publication occurred.",
            str(report_path),
            "Request an explicit documented extraction target and retain its "
            "Policy A quantization report.",
        ) from exc


def _require_complete_property_dictionary_discovery(
    source: Path,
    observed_units: Units,
    target_units: Units,
    observed: Observation,
    report_path: Path,
) -> None:
    """Refuse exact extraction when hidden unused STRING_ID names cannot be enumerated.

    Allegro 25.1 S010 omits hidden STRING_ID names from both the technology exchange
    and the public user-definition name list. The observer can reacquire known names,
    but an original native design without a complete source name list cannot prove that
    its property dictionary is complete. Source-authored builds remain verifiable by
    the explicit definitions in their readable package.
    """
    inventory = dict(observed.inventory)
    user_names = inventory.get("property_user")
    records = inventory.get("property_definitions")
    record_count = len(records) if isinstance(records, tuple) else 0
    user_name_count = len(user_names) if isinstance(user_names, tuple) else 0
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        dumps(
            table(
                freeze(
                    {
                        "profile": "Allegro 25.1 Footprint",
                        "source": str(source),
                        "property_definition_discovery": "NOT_CERTIFIED",
                        "hidden_string_id_discovery": "INCOMPLETE",
                        "enumerated_user_name_count": user_name_count,
                        "observed_property_dictionary_count": record_count,
                        "private_identity_catalog_present": metadata.read(observed) is not None,
                        "observed_units": observed_units.name,
                        "observed_accuracy": observed_units.accuracy,
                        "requested_target_units": target_units.name,
                        "requested_target_accuracy": target_units.accuracy,
                        "source_accuracy_preserved": True,
                        "quantization_applied": False,
                        "canonical_source_published": False,
                        "reason": (
                            "Allegro 25.1 does not provide an exhaustive name index for "
                            "unused hidden STRING_ID definitions. Exact native extraction "
                            "cannot prove the property dictionary complete."
                        ),
                    }
                )
            )
        ),
        encoding="utf-8",
        newline="\n",
    )
    raise PlainEDAError(
        "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED",
        "Allegro 25.1 cannot certify complete discovery of unused hidden STRING_ID "
        "definitions. Exact native extraction was refused before canonical source publication.",
        str(report_path),
        "Use a source package with explicitly authored property definitions for builds, "
        "or a native profile with exhaustive hidden dictionary discovery.",
    )


def _extract(
    source: Path,
    destination: Path,
    state: Path,
    runtime: Runtime,
    *,
    replace: bool = False,
    unit: str | None = None,
    accuracy: int | None = None,
    project_unit: str | None = None,
    project_accuracy: int | None = None,
    report_output: Path | None = None,
    mode: Literal["normal", "debug"] = "normal",
    reporter: _ExtractionReport,
) -> Footprint:
    if mode not in {"normal", "debug"}:
        raise PlainEDAError(
            "EXTRACTION_MODE_INVALID",
            "Select the normal or debug extraction mode.",
            str(mode),
        )
    reporter.begin("input_fingerprint")
    source = source.resolve()
    fingerprint = content_digest(source)
    reporter.fields["input_digest_before"] = fingerprint
    reporter.complete("input_fingerprint")
    reporter.begin("prepare_diagnostics")
    diagnostics = state.resolve() / "extractions" / str(uuid4())
    diagnostics.mkdir(parents=True)
    reporter.complete("prepare_diagnostics")
    # Diagnostic artifacts and their transaction journals must be disjoint.
    # The outer user state contains this run, so it cannot be the Publication
    # state for destinations below diagnostics.
    proof_state = diagnostics / "proof-state"
    reporter.begin("native_observation")
    observed = observe(source, diagnostics / "original", runtime)
    reporter.complete("native_observation")
    reporter.begin("source_decode")
    frame = metadata.read(observed)
    name = frame.catalog.name if frame else source.stem
    label = re.sub(r"[^a-z0-9_-]+", "-", source.stem.lower()).strip("-") or "imported"
    artifact = frame.catalog.artifact if frame else EntityId("footprint:" + label)
    decoded = _decode(source, observed, diagnostics / "original-step", runtime, artifact, name)
    units = decoded.sources.units
    reporter.complete("source_decode")
    reporter.begin("unit_resolution_and_preflight")
    target_units = resolve_extraction_units(
        units,
        unit=unit,
        accuracy=accuracy,
        project_unit=project_unit,
        project_accuracy=project_accuracy,
    )
    reporter.values(
        {
            "observed_units": units.name,
            "observed_accuracy": units.accuracy,
            "requested_target_units": target_units.name,
            "requested_target_accuracy": target_units.accuracy,
            "source_accuracy_preserved": True,
            "quantization_applied": False,
        }
    )
    _require_certified_target(
        source,
        units,
        target_units,
        diagnostics / "extraction-status.toml",
    )
    _require_complete_property_dictionary_discovery(
        source,
        units,
        target_units,
        observed,
        diagnostics / "extraction-status.toml",
    )
    if target_units != units and (decoded.sources.vias or decoded.sources.step.models):
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Cross-unit extraction for Footprints with placed vias or STEP mappings needs a "
            "cross-unit independent native geometry proof.",
            str(source),
        )
    reporter.complete("unit_resolution_and_preflight")
    reporter.begin("unit_conversion")
    conversion_policy = (
        QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        if target_units != units
        else None
    )
    converted: ConvertedFootprint = convert_sources_units(
        decoded.sources, target_units, default_quantization=conversion_policy
    )
    reporter.conversion(converted.report_document(units, target_units))
    reporter.value("quantization_applied", any(row.quantized for row in converted.report))
    reporter.complete("unit_conversion")
    authored = converted.sources
    extents = table(decoded.sources.design.require("extents"))
    low = Point(number(extents.require("min_x")), number(extents.require("min_y")))
    high = Point(number(extents.require("max_x")), number(extents.require("max_y")))
    factory = "\n".join(
        (
            *families.plan(decoded.sources.design),
            f"(axlDBChangeDesignUnits {string(NATIVE_UNITS[units.name])} {units.accuracy} nil)",
            f"(unless (axlDBChangeDesignExtents (list {point(low, units)} {point(high, units)})) "
            '(error "EXTENTS_FAILED"))',
            '(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
        )
    )
    reporter.begin("factory_baseline")
    runtime.run(
        diagnostics / "factory",
        factory,
        new_name="plaineda_extract_default",
        required=(
            "axlSetSymbolType",
            "axlDBChangeDesignUnits",
            "axlDBChangeDesignExtents",
            "axlSaveDesign",
        ),
    )
    native_default = diagnostics / "factory/result.dra"
    baseline = observe(native_default, diagnostics / "default-observation", runtime)
    reporter.complete("factory_baseline")
    reporter.begin("preservation_audit")
    attachments = capture(source, diagnostics / "original-attachments", runtime)
    defaults = capture(native_default, diagnostics / "default-attachments", runtime)
    audit = preservation.audit(observed, decoded, baseline, attachments, defaults)
    report = diagnostics / "preservation.toml"
    report.write_text(dumps(audit.document()), encoding="utf-8")
    reporter.complete("preservation_audit")
    if mode == "normal":
        # The normal route retains observation, a fresh native baseline and the
        # preservation audit, then publishes the decoded canonical source. It
        # does not claim either source-isolated rebuild comparison.
        reporter.begin("preservation_requirement")
        audit.require(str(report))
        reporter.complete("preservation_requirement")
        reporter.begin("input_integrity")
        if content_digest(source) != fingerprint:
            raise PlainEDAError("INPUT_CHANGED", "Native source changed during extraction.")
        reporter.complete("input_integrity")
        reporter.begin("canonical_source_publication")
        published = authored.write(
            destination, state, replace=replace, inputs=((source, fingerprint),)
        )
        reporter.complete("canonical_source_publication")
        return published
    if not decoded.sources.step.models and not decoded.sources.vias:
        reporter.begin("preservation_requirement")
        audit.require(str(report))
        reporter.complete("preservation_requirement")
    reporter.begin("generation_1_source_write")
    package = authored.write(diagnostics / "canonical", proof_state)
    reporter.complete("generation_1_source_write")
    reporter.begin("generation_1_build")
    first = build(package, diagnostics / "first.dra", proof_state, runtime)
    reporter.complete("generation_1_build")
    reporter.begin("generation_1_reopen")
    reopened = observe(first.output, diagnostics / "first-independent", runtime)
    actual = _decode(first.output, reopened, diagnostics / "first-step", runtime, artifact, name)
    reporter.complete("generation_1_reopen")
    reporter.begin("generation_1_comparison")
    first_notes = verify(authored, actual.sources, master_frames=actual.master_frames)
    via_proof = (
        vias.verify_geometry(
            observed,
            authored.vias,
            authored.padstacks,
            decoded.locators,
            reopened,
            actual.locators,
            target_units,
        )
        if authored.vias
        else None
    )
    if via_proof is not None:
        first_notes += via_proof.normalizations
    verification_report(
        diagnostics / "first-source-comparison.toml", package.semantic_digest, first_notes, ()
    )
    reporter.complete("generation_1_comparison")
    if decoded.sources.step.models or decoded.sources.vias:
        reporter.begin("geometry_preservation_audit")
        proof = (
            step.verify_assets(
                decoded.sources.step,
                decoded.sources.assets,
                actual.sources.step,
                actual.sources.assets,
            )
            if decoded.sources.step.models
            else None
        )
        audit = preservation.audit(
            observed,
            decoded,
            baseline,
            attachments,
            defaults,
            step_verification=proof,
            via_verification=via_proof,
        )
        report.write_text(dumps(audit.document()), encoding="utf-8")
        audit.require(str(report))
        reporter.complete("geometry_preservation_audit")
    reporter.begin("source_relocation")
    relocated = actual.sources.write(diagnostics / "relocated/canonical", proof_state)
    reporter.complete("source_relocation")
    reporter.begin("generation_2_build")
    second = build(relocated, diagnostics / "second.dra", proof_state, runtime)
    reporter.complete("generation_2_build")
    reporter.begin("generation_2_reopen")
    second_observed = observe(second.output, diagnostics / "second-independent", runtime)
    after = _decode(
        second.output,
        second_observed,
        diagnostics / "second-step",
        runtime,
        artifact,
        name,
    )
    reporter.complete("generation_2_reopen")
    reporter.begin("generation_2_comparison")
    second_notes = verify(actual.sources, after.sources, master_frames=after.master_frames)
    if actual.sources.vias:
        second_notes += vias.verify_geometry(
            reopened,
            actual.sources.vias,
            actual.sources.padstacks,
            actual.locators,
            second_observed,
            after.locators,
            target_units,
        ).normalizations
    verification_report(
        diagnostics / "second-source-comparison.toml", relocated.semantic_digest, second_notes, ()
    )
    reporter.complete("generation_2_comparison")
    reporter.begin("input_integrity")
    if content_digest(source) != fingerprint:
        raise PlainEDAError("INPUT_CHANGED", "Native source changed during closed extraction.")
    reporter.complete("input_integrity")
    reporter.begin("canonical_source_publication")
    published = authored.write(
        destination, state, replace=replace, inputs=((source, fingerprint),)
    )
    reporter.complete("canonical_source_publication")
    return published


def reported(error: PlainEDAError, report_path: Path) -> PlainEDAError:
    diagnostic = error.diagnostic
    return PlainEDAError(
        diagnostic.code,
        diagnostic.message,
        diagnostic.location,
        diagnostic.remedy,
        str(report_path),
    )


def record_runtime_failure(
    report_path: Path,
    source: Path,
    destination: Path,
    mode: str,
    error: BaseException,
    *,
    interrupted: bool = False,
) -> None:
    """Write the same durable report if CLI runtime discovery fails before extraction."""
    reporter = _ExtractionReport(report_path, source, destination, mode)
    reporter.write()
    reporter.begin("runtime_discovery")
    reporter.fail(error, interrupted=interrupted)


def extract(
    source: Path,
    destination: Path,
    state: Path,
    runtime: Runtime,
    *,
    replace: bool = False,
    unit: str | None = None,
    accuracy: int | None = None,
    project_unit: str | None = None,
    project_accuracy: int | None = None,
    report_output: Path | None = None,
    mode: Literal["normal", "debug"] = "normal",
) -> Footprint:
    selected_report = report_output or (
        state.resolve() / "extraction-reports" / f"{uuid4()}.toml"
    )
    selected_report = selected_report.absolute()
    reporter = _ExtractionReport(selected_report, source, destination, mode)
    reporter.write()
    reporter.begin("runtime_discovery")
    reporter.complete("runtime_discovery")
    try:
        result = _extract(
            source,
            destination,
            state,
            runtime,
            replace=replace,
            unit=unit,
            accuracy=accuracy,
            project_unit=project_unit,
            project_accuracy=project_accuracy,
            report_output=selected_report,
            mode=mode,
            reporter=reporter,
        )
        reporter.finish()
        return result
    except KeyboardInterrupt as error:
        reporter.fail(error, interrupted=True)
        error.__dict__["report_path"] = str(selected_report)
        raise
    except PlainEDAError as error:
        reporter.fail(error)
        raise reported(error, selected_report) from error
    except Exception as error:
        reporter.fail(error)
        raise PlainEDAError(
            "EXTRACTION_FAILED",
            "Footprint extraction failed; see the operation report for the original error.",
            str(source),
            "Read the error type, stage, and diagnostic in the report before retrying.",
            str(selected_report),
        ) from error
