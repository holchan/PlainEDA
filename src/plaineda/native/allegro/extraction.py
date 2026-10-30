"""Publish readable native extraction only after closed, source-isolated proofs."""

import re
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
    if mode not in {"normal", "debug"}:
        raise PlainEDAError(
            "EXTRACTION_MODE_INVALID",
            "Select the normal or debug extraction mode.",
            str(mode),
        )
    source = source.resolve()
    fingerprint = content_digest(source)
    diagnostics = state.resolve() / "extractions" / str(uuid4())
    diagnostics.mkdir(parents=True)
    # Diagnostic artifacts and their transaction journals must be disjoint.
    # The outer user state contains this run, so it cannot be the Publication
    # state for destinations below diagnostics.
    proof_state = diagnostics / "proof-state"
    observed = observe(source, diagnostics / "original", runtime)
    frame = metadata.read(observed)
    name = frame.catalog.name if frame else source.stem
    label = re.sub(r"[^a-z0-9_-]+", "-", source.stem.lower()).strip("-") or "imported"
    artifact = frame.catalog.artifact if frame else EntityId("footprint:" + label)
    decoded = _decode(source, observed, diagnostics / "original-step", runtime, artifact, name)
    units = decoded.sources.units
    target_units = resolve_extraction_units(
        units,
        unit=unit,
        accuracy=accuracy,
        project_unit=project_unit,
        project_accuracy=project_accuracy,
    )
    _require_certified_target(
        source,
        units,
        target_units,
        report_output or diagnostics / "extraction-status.toml",
    )
    _require_complete_property_dictionary_discovery(
        source,
        units,
        target_units,
        observed,
        report_output or diagnostics / "extraction-status.toml",
    )
    if target_units != units and (decoded.sources.vias or decoded.sources.step.models):
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Cross-unit extraction for Footprints with placed vias or STEP mappings needs a "
            "cross-unit independent native geometry proof.",
            str(source),
        )
    conversion_policy = (
        QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        if target_units != units
        else None
    )
    converted: ConvertedFootprint = convert_sources_units(
        decoded.sources, target_units, default_quantization=conversion_policy
    )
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
    attachments = capture(source, diagnostics / "original-attachments", runtime)
    defaults = capture(native_default, diagnostics / "default-attachments", runtime)
    audit = preservation.audit(observed, decoded, baseline, attachments, defaults)
    report = diagnostics / "preservation.toml"
    report.write_text(dumps(audit.document()), encoding="utf-8")
    if mode == "normal":
        # The normal route retains observation, a fresh native baseline and the
        # preservation audit, then publishes the decoded canonical source. It
        # does not claim either source-isolated rebuild comparison.
        audit.require(str(report))
        if content_digest(source) != fingerprint:
            raise PlainEDAError("INPUT_CHANGED", "Native source changed during extraction.")
        if report_output is not None:
            report_output.parent.mkdir(parents=True, exist_ok=True)
            report_output.write_text(
                dumps(converted.report_document(units, target_units)),
                encoding="utf-8",
                newline="\n",
            )
        return authored.write(destination, state, replace=replace, inputs=((source, fingerprint),))
    if not decoded.sources.step.models and not decoded.sources.vias:
        audit.require(str(report))
    package = authored.write(diagnostics / "canonical", proof_state)
    first = build(package, diagnostics / "first.dra", proof_state, runtime)
    reopened = observe(first.output, diagnostics / "first-independent", runtime)
    actual = _decode(first.output, reopened, diagnostics / "first-step", runtime, artifact, name)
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
    if decoded.sources.step.models or decoded.sources.vias:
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
    relocated = actual.sources.write(diagnostics / "relocated/canonical", proof_state)
    second = build(relocated, diagnostics / "second.dra", proof_state, runtime)
    second_observed = observe(second.output, diagnostics / "second-independent", runtime)
    after = _decode(
        second.output,
        second_observed,
        diagnostics / "second-step",
        runtime,
        artifact,
        name,
    )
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
    if content_digest(source) != fingerprint:
        raise PlainEDAError("INPUT_CHANGED", "Native source changed during closed extraction.")
    if report_output is not None:
        report_output.parent.mkdir(parents=True, exist_ok=True)
        report_output.write_text(
            dumps(converted.report_document(units, target_units)), encoding="utf-8", newline="\n"
        )
    return authored.write(
        destination, state, replace=replace, inputs=((source, fingerprint),)
    )
