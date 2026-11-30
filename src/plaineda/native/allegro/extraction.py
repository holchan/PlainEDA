"""Publish readable native extraction only after closed, source-isolated proofs."""

import hashlib
import os
import re
from contextlib import suppress
from dataclasses import dataclass
from dataclasses import replace as dataclass_replace
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.source_graph import Snapshot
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
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import ConvertedFootprint, convert_sources_units
from plaineda.native.allegro import (
    families,
    foreign_attachments,
    preservation,
    step,
    vias,
)
from plaineda.native.allegro.artwork_plan import point
from plaineda.native.allegro.attachment_reader import Attachment, capture
from plaineda.native.allegro.attachment_reader import read as read_attachments
from plaineda.native.allegro.build import (
    NATIVE_UNITS,
    BuildResult,
    build,
    require_certified_accuracy,
    verification_report,
)
from plaineda.native.allegro.observation import Observation, observe
from plaineda.native.allegro.runtime import (
    NATIVE_MATERIALIZATION_SUFFIXES,
    ArtifactTier,
    Runtime,
)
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
    "via_geometry_verification",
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
    "artifact_retention",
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


@dataclass(frozen=True)
class QuickViewJsonProof:
    """Evidence that an input QuickView payload came from a rebuilt source closure."""

    source_digest: str
    source_id: EntityId
    source_name: str
    source_units: Units
    design_type: tuple[str, str]
    input_sha256: str
    candidate_sha256: str
    revision: int
    protected: bool
    save: str

    def applies(
        self,
        source_digest: str | None,
        original: Observation,
        decoded: Decoded,
        attachment: Attachment,
    ) -> bool:
        """Keep a proof tied to the source and attachment it actually checked."""
        return bool(
            attachment.name == "_QuickViewJson"
            and attachment.file is not None
            and (source_digest is None or source_digest == self.source_digest)
            and decoded.sources.id == self.source_id
            and decoded.sources.name == self.source_name
            and decoded.sources.units == self.source_units
            and original.design_type == self.design_type
            and attachment.revision == self.revision
            and attachment.protected == self.protected
            and attachment.materialized_sha256 == self.input_sha256
            and self.input_sha256 == self.candidate_sha256
        )


def _quickview_attachment(attachments: tuple[Attachment, ...]) -> Attachment | None:
    return next((item for item in attachments if item.name == "_QuickViewJson"), None)


def _quickview_payload(attachment: Attachment) -> bytes | None:
    """Read bounded comparison bytes from the exact captured attachment snapshot."""
    if attachment.file is None:
        return None
    try:
        payload = attachment.file.read_bytes()
    except OSError:
        return None
    if (
        len(payload) != attachment.materialized_size
        or hashlib.sha256(payload).hexdigest() != attachment.materialized_sha256
    ):
        raise PlainEDAError(
            "INPUT_CHANGED",
            "Materialized QuickViewJson payload changed after attachment capture.",
            str(attachment.file),
        )
    return payload if foreign_attachments.quickview_json_within_limits(payload) else None


def _quickview_candidate(
    candidate: Path,
    original: Observation,
    decoded: Decoded,
    input_attachment: Attachment,
    directory: Path,
    runtime: Runtime,
    artifact: EntityId,
    name: str,
) -> tuple[bool, str, Attachment | None, str | None]:
    """Independently reopen a candidate and compare its complete preview payload."""
    input_payload = _quickview_payload(input_attachment)
    if input_payload is None:
        return (
            False,
            "UNPROVEN: input QuickViewJson payload is unavailable or exceeds preview bounds",
            None,
            None,
        )
    try:
        candidate_observation = observe(
            candidate,
            directory / "observation",
            runtime,
            supplement_string_property_ranges=True,
        )
        candidate_decoded = _decode(
            candidate,
            candidate_observation,
            directory / "source",
            runtime,
            artifact,
            name,
        )
        normalizations = verify(
            decoded.sources,
            candidate_decoded.sources,
            master_frames=candidate_decoded.master_frames,
        )
    except PlainEDAError as error:
        return (
            False,
            f"UNPROVEN: candidate source comparison failed: {error.diagnostic.message}",
            None,
            None,
        )
    if (
        candidate_observation.design_type != original.design_type
        or len(candidate_observation.objects) != len(original.objects)
        or normalizations
    ):
        return (
            False,
            "UNPROVEN: candidate changed design facts or canonical source values",
            None,
            None,
        )

    candidate_attachments = capture(candidate, directory / "attachments", runtime)
    candidate_attachment = _quickview_attachment(candidate_attachments)
    if candidate_attachment is None or candidate_attachment.file is None:
        return (
            False,
            "UNPROVEN: candidate did not materialize _QuickViewJson",
            candidate_attachment,
            None,
        )
    if (
        candidate_attachment.revision != input_attachment.revision
        or candidate_attachment.protected != input_attachment.protected
    ):
        return (
            False,
            "UNPROVEN: candidate QuickViewJson metadata differs from input",
            candidate_attachment,
            None,
        )
    candidate_payload = _quickview_payload(candidate_attachment)
    if candidate_payload is None:
        return (
            False,
            "UNPROVEN: candidate QuickViewJson payload is unavailable or exceeds preview bounds",
            candidate_attachment,
            None,
        )
    if input_payload != candidate_payload:
        return (
            False,
            "UNPROVEN: candidate QuickViewJson bytes differ from input",
            candidate_attachment,
            candidate_payload.hex(),
        )
    return (
        True,
        "VERIFIED: source reconstruction reproduced the complete QuickViewJson payload",
        candidate_attachment,
        candidate_payload.hex(),
    )


def _reconstruct_quickview_json(
    source: Path,
    authored: Sources,
    original: Observation,
    decoded: Decoded,
    attachments: tuple[Attachment, ...],
    directory: Path,
    runtime: Runtime,
    artifact: EntityId,
    name: str,
    *,
    first_destination: Path | None = None,
) -> tuple[QuickViewJsonProof | None, BuildResult | None, str]:
    """Use only the decoded source closure to prove a moved QuickView payload."""
    input_attachment = _quickview_attachment(attachments)
    if input_attachment is None:
        return None, None, "NOT_REQUIRED: source has no _QuickViewJson attachment"
    if input_attachment.file is None:
        return None, None, "UNPROVEN: Allegro did not materialize the input _QuickViewJson payload"
    if _quickview_payload(input_attachment) is None:
        return (
            None,
            None,
            "UNPROVEN: input QuickViewJson payload is unavailable or exceeds preview bounds",
        )
    if original.design_type != ("SYMBOL", "PACKAGE"):
        return None, None, "UNPROVEN: QuickView reconstruction is limited to Package symbols"
    if authored.units != decoded.sources.units:
        return None, None, "UNPROVEN: QuickView reconstruction requires the observed source grid"

    source_digest = content_digest(source)
    reconstruction = directory / "quickview-reconstruction"
    reconstruction.mkdir(parents=True, exist_ok=True)
    try:
        package = authored.write(reconstruction / "canonical", reconstruction / "source-state")
        built = build(
            package,
            first_destination or reconstruction / "source.dra",
            reconstruction / "build-state",
            runtime,
        )
    except (OSError, PlainEDAError) as error:
        reason = error.diagnostic.message if isinstance(error, PlainEDAError) else str(error)
        return None, None, f"UNPROVEN: source-only QuickView reconstruction failed: {reason}"

    candidate_ok, reason, candidate_attachment, candidate_hex = _quickview_candidate(
        built.output,
        original,
        decoded,
        input_attachment,
        reconstruction / "source-candidate",
        runtime,
        artifact,
        name,
    )
    if candidate_ok and candidate_attachment is not None and candidate_hex is not None:
        if content_digest(source) != source_digest:
            raise PlainEDAError(
                "INPUT_CHANGED", "Native QuickView reconstruction changed its input DRA."
            )
        return (
            QuickViewJsonProof(
                source_digest,
                decoded.sources.id,
                decoded.sources.name,
                decoded.sources.units,
                original.design_type,
                input_attachment.materialized_sha256 or "",
                candidate_attachment.materialized_sha256 or "",
                input_attachment.revision,
                input_attachment.protected,
                "source-build",
            ),
            built,
            reason,
        )

    # Allegro's fresh build uses the fixed plaineda_build name. An ordinary
    # save of input.dra is the only characterized route that can retain an
    # existing QuickView label and row order.
    save_code = (
        '(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t) '
        '(error "QUICKVIEW_RECONSTRUCTION_SAVE_FAILED"))\n'
        + (Path(__file__).parent / "resources/attachments.il").read_text(encoding="utf-8")
    )
    save_directory = reconstruction / "ordinary-save"
    try:
        save_runtime = dataclass_replace(runtime, artifact_tier="full")
        run = save_runtime.run(
            save_directory,
            save_code,
            source=built.output,
            required=(
                "axlSaveDesign",
                "axlGetAllAttachmentNames",
                "axlGetAttachment",
                "axlOSFileCopy",
            ),
        )
    except (OSError, PlainEDAError) as error:
        detail = error.diagnostic.message if isinstance(error, PlainEDAError) else str(error)
        return None, built, f"{reason}; UNPROVEN: ordinary reconstruction save failed: {detail}"
    saved = run.directory / "result.dra"
    if not saved.is_file():
        return (
            None,
            built,
            f"{reason}; UNPROVEN: ordinary reconstruction save produced no result.dra",
        )
    candidate_ok, saved_reason, candidate_attachment, candidate_hex = _quickview_candidate(
        saved,
        original,
        decoded,
        input_attachment,
        reconstruction / "saved-candidate",
        save_runtime,
        artifact,
        name,
    )
    if not candidate_ok or candidate_attachment is None or candidate_hex is None:
        return None, built, f"{reason}; {saved_reason}"
    if content_digest(source) != source_digest:
        raise PlainEDAError(
            "INPUT_CHANGED", "Native QuickView reconstruction changed its input DRA."
        )
    return (
        QuickViewJsonProof(
            source_digest,
            decoded.sources.id,
            decoded.sources.name,
            decoded.sources.units,
            original.design_type,
            input_attachment.materialized_sha256 or "",
            candidate_attachment.materialized_sha256 or "",
            input_attachment.revision,
            input_attachment.protected,
            "ordinary-save",
        ),
        built,
        saved_reason,
    )


class _ExtractionReport:
    """Durably record one extraction run without claiming work that did not run."""

    def __init__(
        self,
        path: Path,
        source: Path,
        destination: Path,
        mode: str,
        artifact_tier: ArtifactTier,
    ) -> None:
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
                    else (
                        {"reason": "debug_mode_proves_via_geometry_during_generation_1_comparison"}
                        if mode == "debug" and name == "via_geometry_verification"
                        else {}
                    )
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
            "artifact_tier": artifact_tier,
            "artifact_retention_status": "NOT_STARTED",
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
                else "FAILED"
                if code == "POST_COMMIT_PREVIOUS_CLEANUP_FAILED"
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
            if code == "POST_COMMIT_PREVIOUS_CLEANUP_FAILED":
                self.fields["canonical_source_published"] = True
                self.fields["publication_status"] = "PUBLISHED"
                self.fields["previous_source_cleanup_status"] = "FAILED"
                self.fields["previous_source_path"] = self.fields["error_location"]
            elif not self.destination_preexisting and not self.destination.exists():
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
    recovered = step.recover(
        source,
        directory,
        runtime,
        observed,
        read_units(observed),
        (),
    )
    return read(observed, artifact, name, recovered_step=recovered)


def _verify_normal_via_geometry(
    authored: Sources,
    decoded: Decoded,
    original: Observation,
    diagnostics: Path,
    proof_state: Path,
    runtime: Runtime,
    artifact: EntityId,
    name: str,
    units: Units,
    reporter: _ExtractionReport,
) -> vias.Verified | None:
    """Prove placed Via geometry before publishing normal extraction sources."""
    if not authored.vias:
        reporter.value("via_geometry_proof_status", "NOT_REQUIRED")
        return None

    reporter.begin("via_geometry_verification")
    package = authored.write(diagnostics / "via-proof-canonical", proof_state)
    first = build(package, diagnostics / "via-proof.dra", proof_state, runtime)
    reopened = observe(
        first.output,
        diagnostics / "via-proof-independent",
        runtime,
        supplement_string_property_ranges=True,
    )
    actual = _decode(
        first.output,
        reopened,
        diagnostics / "via-proof-step",
        runtime,
        artifact,
        name,
    )
    proof = vias.verify_geometry(
        original,
        authored.vias,
        authored.padstacks,
        decoded.locators,
        reopened,
        actual.locators,
        actual.sources.vias,
        units,
    )
    verification_report(
        diagnostics / "via-geometry-comparison.toml",
        package.semantic_digest,
        proof.normalizations,
        (),
    )
    reporter.values(
        {
            "via_geometry_proof_status": "TARGETED_SOURCE_ONLY_REOPEN_VERIFIED",
            "via_geometry_semantic_digest": package.semantic_digest,
            "via_geometry_occurrence_count": len(authored.vias),
        }
    )
    reporter.complete("via_geometry_verification")
    return proof


def _regenerate_quickview_graph(
    source: Path,
    original: Observation,
    decoded: Decoded,
    attachments: tuple[object, ...],
    directory: Path,
    runtime: Runtime,
    artifact: EntityId,
    name: str,
) -> tuple[bool, str, str | None]:
    """Prove a legacy graph attachment is replaceable by a matching native preview."""
    original_graph = next(
        (item for item in attachments if getattr(item, "name", None) == "_QuickViewGraph"),
        None,
    )
    if original_graph is None:
        return False, "NOT_REQUIRED: source has no _QuickViewGraph attachment", None
    if getattr(original_graph, "file", None) is None:
        return False, "UNPROVEN: Allegro did not materialize the source graph payload", None

    fingerprint = content_digest(source)
    save = (
        '(unless (axlSaveDesign ?design "plaineda_build.dra" ?noMru t ?noConfirm t) '
        '(error "QUICKVIEW_REGENERATION_SAVE_FAILED"))\n'
        + (Path(__file__).parent / "resources/attachments.il").read_text(encoding="utf-8")
    )
    output = directory / "quickview-regeneration"
    run = dataclass_replace(runtime, artifact_tier="full").run(
        output,
        save,
        source=source,
        required=(
            "axlSaveDesign",
            "axlGetAllAttachmentNames",
            "axlGetAttachment",
            "axlOSFileCopy",
        ),
    )
    saved = run.directory / "plaineda_build.dra"
    if not saved.is_file():
        return False, "UNPROVEN: no-op Allegro save did not retain its output DRA", None
    saved_attachments = read_attachments(run.directory)
    by_attachment = {item.name: item for item in saved_attachments}
    regenerated = by_attachment.get("_QuickViewJson")
    if "_QuickViewGraph" in by_attachment:
        return False, "UNPROVEN: native save retained the legacy graph attachment", None
    if regenerated is None or regenerated.file is None:
        return False, "UNPROVEN: native save did not materialize _QuickViewJson", None

    saved_observation = observe(
        saved,
        directory / "quickview-regeneration-observation",
        runtime,
        supplement_string_property_ranges=True,
    )
    saved_decoded = _decode(
        saved,
        saved_observation,
        directory / "quickview-regeneration-source",
        runtime,
        artifact,
        name,
    )
    normalizations = verify(
        decoded.sources,
        saved_decoded.sources,
        master_frames=saved_decoded.master_frames,
    )
    if (
        saved_observation.design_type != original.design_type
        or len(saved_observation.objects) != len(original.objects)
        or normalizations
    ):
        return (
            False,
            "UNPROVEN: no-op save changed design identity, object count, or canonical source facts",
            regenerated.materialized_sha256,
        )
    if not foreign_attachments.generated_preview(
        "_QuickViewJson",
        regenerated.file.read_bytes(),
        saved_observation,
        saved_decoded,
        design_name="input",
        # Across the characterized Allegro 25.1 no-op-save corpus, generated
        # pin outlines use one of these two layer colors. Match the whole preview
        # against either exact palette-backed representation; accept no other color.
        pin_outline_layers=("PACKAGE GEOMETRY/PLACE_BOUND_TOP", "PIN/TOP"),
    ):
        return (
            False,
            "UNPROVEN: regenerated QuickViewJson does not match independently decoded source facts",
            regenerated.materialized_sha256,
        )
    if content_digest(source) != fingerprint:
        raise PlainEDAError("INPUT_CHANGED", "Native preview regeneration changed its input DRA.")
    return (
        True,
        "VERIFIED: no-op save regenerated a matching QuickViewJson and preserved canonical sources",
        regenerated.materialized_sha256,
    )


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


def _property_dictionary_completeness_fields(observed: Observation) -> dict[str, object]:
    """Describe the accepted Property Dictionary discovery gap without blocking extraction."""
    inventory = dict(observed.inventory)
    user_names = inventory.get("property_user")
    records = inventory.get("property_definitions")
    return {
        "property_definition_discovery": "PARTIAL",
        "hidden_unused_property_dictionary_completeness": "NOT_GUARANTEED",
        "enumerated_user_name_count": len(user_names) if isinstance(user_names, tuple) else 0,
        "observed_property_dictionary_count": len(records) if isinstance(records, tuple) else 0,
        "extraction_fidelity_scope": "OBSERVABLE_AND_REPRESENTABLE_FACTS",
        "full_fidelity_claimed": False,
        "known_gap": (
            "Allegro may omit hidden unused user-property definitions, including STRING_ID, "
            "from name enumeration."
        ),
    }


def _record_property_dictionary_completeness(
    observed: Observation, reporter: _ExtractionReport
) -> None:
    """Persist the accepted gap in the operation report without blocking extraction."""
    reporter.values(_property_dictionary_completeness_fields(observed))


def resolve_artifact_tier(mode: str, requested: str | None) -> ArtifactTier:
    """Choose retention independently from extraction passes, with documented defaults."""
    if mode not in {"normal", "debug"}:
        raise PlainEDAError(
            "EXTRACTION_MODE_INVALID",
            "Select the normal or debug extraction mode.",
            str(mode),
        )
    if requested is None:
        return "minimal" if mode == "normal" else "diagnostics"
    if requested not in {"minimal", "diagnostics", "full"}:
        raise PlainEDAError(
            "EXTRACTION_ARTIFACT_TIER_INVALID",
            "Choose minimal, diagnostics, or full artifact retention.",
            str(requested),
        )
    return requested  # type: ignore[return-value]


_MINIMAL_REPORTS = frozenset(
    {
        "extraction-status.toml",
        "preservation.toml",
        "first-source-comparison.toml",
        "second-source-comparison.toml",
        "via-geometry-comparison.toml",
    }
)


def _initial_canonical_source_path(relative: Path) -> bool:
    parts = tuple(part.casefold() for part in relative.parts)
    return bool(parts) and parts[0] == "canonical"


def _canonical_proof_path(relative: Path) -> bool:
    parts = tuple(part.casefold() for part in relative.parts)
    return _initial_canonical_source_path(relative) or parts[:2] == ("relocated", "canonical")


def _active_recovery_path(relative: Path) -> bool:
    return any(part.casefold() in {"proof-state", ".plaineda"} for part in relative.parts)


def _retained_in_tier(relative: Path, artifact_tier: ArtifactTier) -> bool:
    suffix = relative.suffix.casefold()
    if artifact_tier == "full":
        return True
    if _active_recovery_path(relative):
        return True
    if artifact_tier == "minimal":
        return _initial_canonical_source_path(relative) or relative.as_posix().casefold() in (
            _MINIMAL_REPORTS
        )
    if _canonical_proof_path(relative):
        return True
    return suffix not in NATIVE_MATERIALIZATION_SUFFIXES


def retain_extraction_artifacts(diagnostics: Path, artifact_tier: ArtifactTier) -> None:
    """Prune only generated files under this operation's unique extraction tree."""
    if artifact_tier == "full" or not diagnostics.exists():
        return
    if diagnostics.is_symlink() or diagnostics.is_junction():
        raise PlainEDAError(
            "EXTRACTION_RETENTION_UNSAFE",
            "Refusing to prune a linked extraction diagnostics directory.",
            str(diagnostics),
        )
    parent = diagnostics.parent
    if parent.is_symlink() or parent.is_junction() or parent.name.casefold() != "extractions":
        raise PlainEDAError(
            "EXTRACTION_RETENTION_UNSAFE",
            "Refusing to prune outside a direct operation-owned extraction tree.",
            str(diagnostics),
        )
    if parent.resolve(strict=True) != parent.absolute():
        raise PlainEDAError(
            "EXTRACTION_RETENTION_UNSAFE",
            "Refusing to prune through a redirected extraction root.",
            str(parent),
        )
    try:
        UUID(diagnostics.name)
    except ValueError as error:
        raise PlainEDAError(
            "EXTRACTION_RETENTION_UNSAFE",
            "Refusing to prune a tree without an operation-generated identifier.",
            str(diagnostics),
        ) from error
    root = diagnostics.resolve(strict=True)
    if root.parent != parent.resolve(strict=True):
        raise PlainEDAError(
            "EXTRACTION_RETENTION_UNSAFE",
            "Refusing to prune a redirected operation tree.",
            str(diagnostics),
        )
    files: list[Path] = []
    for current, directories, filenames in os.walk(root, topdown=True, followlinks=False):
        directory = Path(current)
        for name in directories:
            linked = directory / name
            if linked.is_symlink() or linked.is_junction():
                raise PlainEDAError(
                    "EXTRACTION_RETENTION_UNSAFE",
                    "Refusing to prune through a linked path in extraction diagnostics.",
                    str(linked),
                )
        for name in filenames:
            item = directory / name
            if item.is_symlink() or item.is_junction():
                raise PlainEDAError(
                    "EXTRACTION_RETENTION_UNSAFE",
                    "Refusing to prune a linked file in extraction diagnostics.",
                    str(item),
                )
            if not item.resolve(strict=True).is_relative_to(root):
                raise PlainEDAError(
                    "EXTRACTION_RETENTION_UNSAFE",
                    "Refusing to remove a path outside extraction diagnostics.",
                    str(item),
                )
            files.append(item)
    for item in files:
        relative = item.relative_to(root)
        if _retained_in_tier(relative, artifact_tier):
            continue
        if not item.resolve(strict=True).is_relative_to(root):
            raise PlainEDAError(
                "EXTRACTION_RETENTION_UNSAFE",
                "Refusing to remove a path outside extraction diagnostics.",
                str(item),
            )
        try:
            item.unlink()
        except OSError as error:
            raise PlainEDAError(
                "EXTRACTION_RETENTION_FAILED",
                "Could not apply the requested extraction artifact tier.",
                str(item),
                str(error),
            ) from error
    for current, _directories, _ in os.walk(root, topdown=False, followlinks=False):
        directory = Path(current)
        if directory != root and not _active_recovery_path(directory.relative_to(root)):
            with suppress(OSError):
                directory.rmdir()


def _extract(
    source: Path,
    destination: Path,
    state: Path,
    runtime: Runtime,
    *,
    unit: str | None = None,
    accuracy: int | None = None,
    project_unit: str | None = None,
    project_accuracy: int | None = None,
    project_snapshot: Snapshot | None = None,
    report_output: Path | None = None,
    mode: Literal["normal", "debug"] = "normal",
    keep_previous: bool = False,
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
    extraction_root = state.resolve() / "extractions"
    extraction_root.mkdir(parents=True, exist_ok=True)
    if extraction_root.is_symlink() or extraction_root.is_junction():
        raise PlainEDAError(
            "EXTRACTION_RETENTION_UNSAFE",
            "Refusing to create operation evidence under a linked extraction root.",
            str(extraction_root),
        )
    diagnostics = extraction_root / str(uuid4())
    diagnostics.mkdir()
    if diagnostics.resolve(strict=True).parent != extraction_root.resolve(strict=True):
        raise PlainEDAError(
            "EXTRACTION_RETENTION_UNSAFE",
            "Operation evidence escaped its owned extraction root.",
            str(diagnostics),
        )
    reporter.value("diagnostics_path", str(diagnostics))
    reporter.complete("prepare_diagnostics")
    # Diagnostic artifacts and their transaction journals must be disjoint.
    # The outer user state contains this run, so it cannot be the Publication
    # state for destinations below diagnostics.
    proof_state = diagnostics / "proof-state"
    reporter.begin("native_observation")
    observed = observe(
        source,
        diagnostics / "original",
        runtime,
        supplement_string_property_ranges=True,
    )
    _record_property_dictionary_completeness(observed, reporter)
    reporter.complete("native_observation")
    reporter.begin("source_decode")
    name = source.stem
    label = re.sub(r"[^a-z0-9_-]+", "-", source.stem.lower()).strip("-") or "imported"
    artifact = EntityId("footprint:" + label)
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
    input_quickview = _quickview_attachment(attachments)
    quickview_json_proof: QuickViewJsonProof | None = None
    quickview_first_build: BuildResult | None = None
    if input_quickview is not None and input_quickview.file is not None:
        direct_quickview = foreign_attachments.generated_preview(
            "_QuickViewJson",
            input_quickview.file.read_bytes(),
            observed,
            decoded,
        )
        if direct_quickview:
            quickview_json_reason = "DIRECT: input QuickViewJson matches the decoded source"
        else:
            quickview_json_proof, quickview_first_build, quickview_json_reason = (
                _reconstruct_quickview_json(
                    source,
                    authored,
                    observed,
                    decoded,
                    attachments,
                    diagnostics,
                    runtime,
                    artifact,
                    name,
                    first_destination=(diagnostics / "first.dra" if mode == "debug" else None),
                )
            )
    else:
        quickview_json_reason = (
            "NOT_REQUIRED: source has no materialized _QuickViewJson attachment"
            if input_quickview is None
            else "UNPROVEN: Allegro did not materialize the input _QuickViewJson payload"
        )
    quickview_verified, quickview_reason, quickview_sha256 = _regenerate_quickview_graph(
        source,
        observed,
        decoded,
        attachments,
        diagnostics,
        runtime,
        artifact,
        name,
    )
    reporter.values(
        {
            "quickview_json_reconstruction": quickview_json_reason,
            "quickview_json_reconstruction_candidate": (
                quickview_json_proof.save if quickview_json_proof is not None else ""
            ),
            "quickview_json_reconstruction_preview_sha256": (
                quickview_json_proof.candidate_sha256 if quickview_json_proof is not None else ""
            ),
            "quickview_graph_regeneration": quickview_reason,
            "quickview_graph_regenerated_preview_sha256": quickview_sha256 or "",
        }
    )
    via_verification = (
        _verify_normal_via_geometry(
            authored,
            decoded,
            observed,
            diagnostics,
            proof_state,
            runtime,
            artifact,
            name,
            target_units,
            reporter,
        )
        if mode == "normal"
        else None
    )
    audit = preservation.audit(
        observed,
        decoded,
        baseline,
        attachments,
        defaults,
        via_verification=via_verification,
        quickview_graph_regenerated=quickview_verified,
        quickview_json_reconstruction=quickview_json_proof,
        source_digest=fingerprint,
    )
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
        published = authored.write_extracted(
            destination,
            state,
            inputs=((source, fingerprint),),
            project_snapshot=project_snapshot,
            keep_previous=keep_previous,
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
    first = quickview_first_build or build(package, diagnostics / "first.dra", proof_state, runtime)
    reporter.complete("generation_1_build")
    reporter.begin("generation_1_reopen")
    reopened = observe(
        first.output,
        diagnostics / "first-independent",
        runtime,
        supplement_string_property_ranges=True,
    )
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
            actual.sources.vias,
            target_units,
        )
        if authored.vias
        else None
    )
    reporter.value(
        "via_geometry_proof_status",
        "GENERATION_1_COMPARISON_VERIFIED" if via_proof is not None else "NOT_REQUIRED",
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
            quickview_graph_regenerated=quickview_verified,
            quickview_json_reconstruction=quickview_json_proof,
            source_digest=fingerprint,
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
    second_observed = observe(
        second.output,
        diagnostics / "second-independent",
        runtime,
        supplement_string_property_ranges=True,
    )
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
            after.sources.vias,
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
    published = authored.write_extracted(
        destination,
        state,
        inputs=((source, fingerprint),),
        project_snapshot=project_snapshot,
        keep_previous=keep_previous,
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
    artifact_tier: ArtifactTier,
    interrupted: bool = False,
) -> None:
    """Write the same durable report if CLI runtime discovery fails before extraction."""
    reporter = _ExtractionReport(report_path, source, destination, mode, artifact_tier)
    reporter.write()
    reporter.begin("runtime_discovery")
    reporter.fail(error, interrupted=interrupted)
    reporter.value("artifact_retention_status", "NOT_REQUIRED")


def extract(
    source: Path,
    destination: Path,
    state: Path,
    runtime: Runtime,
    *,
    unit: str | None = None,
    accuracy: int | None = None,
    project_unit: str | None = None,
    project_accuracy: int | None = None,
    project_snapshot: Snapshot | None = None,
    report_output: Path | None = None,
    mode: Literal["normal", "debug"] = "normal",
    artifact_tier: str | None = None,
    keep_previous: bool = False,
) -> Footprint:
    selected_tier = resolve_artifact_tier(mode, artifact_tier)
    selected_report = report_output or (state.resolve() / "extraction-reports" / f"{uuid4()}.toml")
    selected_report = selected_report.absolute()
    reporter = _ExtractionReport(selected_report, source, destination, mode, selected_tier)
    reporter.write()
    reporter.begin("runtime_discovery")
    reporter.complete("runtime_discovery")
    selected_runtime = (
        dataclass_replace(runtime, artifact_tier=selected_tier)
        if type(runtime) is Runtime
        else runtime
    )
    try:
        result = _extract(
            source,
            destination,
            state,
            selected_runtime,
            unit=unit,
            accuracy=accuracy,
            project_unit=project_unit,
            project_accuracy=project_accuracy,
            project_snapshot=project_snapshot,
            report_output=selected_report,
            mode=mode,
            keep_previous=keep_previous,
            reporter=reporter,
        )
        diagnostics_value = reporter.fields.get("diagnostics_path")
        if isinstance(diagnostics_value, str):
            reporter.begin("artifact_retention")
            retain_extraction_artifacts(Path(diagnostics_value), selected_tier)
            reporter.fields["artifact_retention_status"] = "COMPLETED"
            reporter.complete("artifact_retention")
        else:
            reporter.fields["artifact_retention_status"] = "NOT_REQUIRED"
        reporter.finish()
        return result
    except KeyboardInterrupt as error:
        reporter.fail(error, interrupted=True)
        _retain_after_failure(reporter, selected_tier)
        error.__dict__["report_path"] = str(selected_report)
        raise
    except PlainEDAError as error:
        reporter.fail(error)
        _retain_after_failure(reporter, selected_tier)
        raise reported(error, selected_report) from error
    except Exception as error:
        reporter.fail(error)
        _retain_after_failure(reporter, selected_tier)
        raise PlainEDAError(
            "EXTRACTION_FAILED",
            "Footprint extraction failed; see the operation report for the original error.",
            str(source),
            "Read the error type, stage, and diagnostic in the report before retrying.",
            str(selected_report),
        ) from error


def _retain_after_failure(reporter: _ExtractionReport, artifact_tier: ArtifactTier) -> None:
    diagnostics = reporter.fields.get("diagnostics_path")
    if not isinstance(diagnostics, str):
        reporter.fields["artifact_retention_status"] = "NOT_REQUIRED"
        reporter.write()
        return
    if reporter.fields.get("failed_stage") == "artifact_retention":
        reporter.fields["artifact_retention_status"] = "FAILED"
        reporter.write()
        return
    try:
        reporter.begin("artifact_retention")
        retain_extraction_artifacts(Path(diagnostics), artifact_tier)
    except Exception as error:
        reporter.fields["artifact_retention_status"] = "FAILED"
        reporter.fields["artifact_retention_error"] = str(error)
        reporter.stage("artifact_retention", "FAILED", error_code=type(error).__name__)
        reporter.active_stage = ""
        reporter.write()
    else:
        reporter.fields["artifact_retention_status"] = "COMPLETED"
        reporter.complete("artifact_retention")
