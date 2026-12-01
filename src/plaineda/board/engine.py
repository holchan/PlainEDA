"""Plan source-isolated Boards and publish only independently verified materializations."""

from __future__ import annotations

import os
import shutil
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import uuid4

from plaineda.board import constraints as board_constraints
from plaineda.board import validation
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.model import Board, Net, NetClass, ShapePolicy
from plaineda.board.ports import BoardBuildPlan, BoardObservation, BoardPort
from plaineda.board.route_assertions import verified_board
from plaineda.board.source import load, required_features, write_source
from plaineda.board.unit_conversion import ConvertedBoard, convert_board_units
from plaineda.core.comparison import Change
from plaineda.core.comparison import compare as compare_documents
from plaineda.core.constraints import csets_document
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, sequence, table, text
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.source_graph import Resolved, Snapshot, SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import Units, resolve_extraction_units
from plaineda.core.values import number as exact_number
from plaineda.footprint.artwork import Kind
from plaineda.footprint.contacts import NamedFigure, Pin, PlainFigure
from plaineda.footprint.sources import Sources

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
_BOARD_DEBUG_ROUTED_FEATURES = _BOARD_DEBUG_COMPONENT_FEATURES | {
    Feature.DEFINITIONS,
    Feature.TECHNOLOGY,
    Feature.ROUTING,
    Feature.COPPER_STATIC,
    Feature.PROPERTY_DICTIONARY,
}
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


def _debug_profile_reasons(
    board: Board,
    port: BoardPort,
    features: frozenset[Feature],
    component_profile: bool,
    routed_profile: bool,
    thermal_profile: bool = False,
) -> list[str]:
    reasons: list[str] = []
    if port.profile.name != _BOARD_DEBUG_PROFILE:
        reasons.append(f"profile={port.profile.name}")
    allowed_features = (
        frozenset({Feature.BLANK, Feature.LOGICAL, Feature.PLACEMENT})
        if thermal_profile
        else _BOARD_DEBUG_ROUTED_FEATURES
        if routed_profile
        else _BOARD_DEBUG_COMPONENT_FEATURES
        if component_profile
        else _BOARD_DEBUG_FEATURES
    )
    if not features <= allowed_features or (
        not thermal_profile and Feature.REGIONS not in features
    ):
        reasons.append("required_features=outside_characterized_board_debug_owners")
    if board.units.name != "mm" or board.units.accuracy != 4:
        reasons.append(f"units={board.units.name}/{board.units.accuracy}")
    try:
        board_constraints.require_supported_relations(board)
    except PlainEDAError as error:
        reasons.append(f"region_contract={error.diagnostic.code}")
    return reasons


def _debug_regions_and_classes_reasons(
    board: Board, routed_profile: bool
) -> tuple[list[str], dict[str, NetClass], set[str]]:
    reasons: list[str] = []
    regions = board.constraints.regions
    if not regions:
        reasons.append("region_count=requires_at_least_one_disjoint_rectangle")
    region_names = [region.name.casefold() for region in regions]
    if len(region_names) != len(set(region_names)):
        reasons.append("region_names=ambiguous")
    relations = [rule for region in regions for rule in region.class_rules]
    if len({rule.class_name.casefold() for rule in relations}) != len(relations) or len(
        {rule.cset.casefold() for rule in relations}
    ) != len(relations):
        reasons.append("region_class_relations=owners_must_be_distinct_and_direct")
    for region in regions:
        if not region.shapes or any(
            not board_constraints.characterized_region_rectangle(shape.geometry)
            for shape in region.shapes
        ):
            reasons.append(f"region_geometry={region.name}:requires_axis_aligned_rectangles")
        if region.layers != ("CONSTRAINT REGION/OUTER_LAYERS",):
            reasons.append(f"region_layers={region.name}:outside_characterized_outer_layer")
        if len(region.class_rules) > 1:
            reasons.append(f"region_class_rules={region.name}:more_than_one_owner")
        if any(rule.domain.value not in {"physical", "spacing"} for rule in region.class_rules):
            reasons.append(f"region_class_rules={region.name}:unsupported_domain")

    classes = {item.name: item for item in board.constraints.net_classes}
    if len({name.casefold() for name in classes}) != len(classes):
        reasons.append("net_classes=ambiguous_names")
    relation_class_names = {rule.class_name for rule in relations}
    if not relation_class_names <= set(classes) or any(
        item.domain.value not in {"physical", "spacing"} for item in classes.values()
    ):
        reasons.append("net_classes=requires_declared_region_owners")
    if not routed_profile and set(classes) != relation_class_names:
        reasons.append("net_classes=region_only_profile_requires_direct_region_owners")
    for rule in relations:
        net_class = classes.get(rule.class_name)
        if net_class is not None and net_class.domain.value != rule.domain.value:
            reasons.append(f"region_class_rules={rule.class_name}:domain_mismatch")

    physical_classes = {
        name: item for name, item in classes.items() if item.domain.value == "physical"
    }
    global_physical_cset_names = {item.cset for item in physical_classes.values() if item.cset}
    if routed_profile and (
        not physical_classes
        or any(not item.cset for item in physical_classes.values())
        or not global_physical_cset_names
        or global_physical_cset_names & {rule.cset for rule in relations}
    ):
        reasons.append("global_physical_cset=requires_one_shared_class_owner")
    if not routed_profile and global_physical_cset_names:
        reasons.append("global_physical_cset=outside_region_only_profile")
    if any(item.cset for item in classes.values() if item.domain.value == "spacing"):
        reasons.append("net_classes=spacing_class_cset_unsupported")
    return reasons, classes, global_physical_cset_names


def _debug_csets_reasons(
    board: Board,
    global_physical_cset_names: set[str],
    routed_profile: bool,
) -> list[str]:
    reasons: list[str] = []
    relations = [rule for region in board.constraints.regions for rule in region.class_rules]
    csets = {item.name: item for item in board.constraints.csets}
    if len({name.casefold() for name in csets}) != len(csets):
        reasons.append("csets=ambiguous_names")
    expected_cset_names = {rule.cset for rule in relations} | global_physical_cset_names
    if set(csets) != expected_cset_names:
        reasons.append("csets=requires_declared_region_and_global_csets")
    for item in csets.values():
        if (
            not item.rules
            or any(not isinstance(rule.value, Decimal) or rule.value <= 0 for rule in item.rules)
            or item.layers
            or item.locked
        ):
            reasons.append(f"cset={item.name}:outside_characterized_cset_profile")
            continue
        if item.family == "physical":
            if any(
                rule.name not in {"width_min", "width_max", "neckwidth_min", "necklength_max"}
                for rule in item.rules
            ):
                reasons.append(f"cset={item.name}:physical_requires_characterized_rule")
        elif item.family == "spacing":
            if any(
                rule.name not in {"shape_shape", "line_line", "bbvia_gap"} for rule in item.rules
            ):
                reasons.append(f"cset={item.name}:spacing_requires_characterized_rule")
        elif item.family == "same_net":
            if any(rule.name != "shape_shape" for rule in item.rules):
                reasons.append(f"cset={item.name}:same_net_requires_shape_shape")
        else:
            reasons.append(f"cset={item.name}:unsupported_family")

    for rule in relations:
        cset = csets.get(rule.cset)
        if cset is None:
            reasons.append(f"region_cset={rule.cset}:missing_declaration")
        elif rule.domain.value == "physical" and cset.family != "physical":
            reasons.append(f"region_cset={rule.cset}:requires_physical_family")
        elif rule.domain.value == "spacing" and cset.family not in {"spacing", "same_net"}:
            reasons.append(f"region_cset={rule.cset}:requires_spacing_or_same_net_family")

    physical_region_cset_names = {
        rule.cset for rule in relations if rule.domain.value == "physical"
    }
    if routed_profile and global_physical_cset_names and physical_region_cset_names:
        global_values = {
            rule.value
            for name in global_physical_cset_names
            if name in csets
            for rule in csets[name].rules
            if rule.name == "width_min"
        }
        regional_values = [
            rule.value
            for name in physical_region_cset_names
            if name in csets
            for rule in csets[name].rules
            if rule.name == "width_min"
        ]
        if (
            global_values
            and regional_values
            and not any(value not in global_values for value in regional_values)
        ):
            reasons.append("regional_width_override=requires_a_value_distinct_from_global")
    return reasons


def _debug_nets_and_owners_reasons(
    board: Board, classes: dict[str, NetClass], thermal_profile: bool = False
) -> tuple[list[str], dict[str, Net]]:
    reasons: list[str] = []
    nets = board.logical.nets
    net_by_name = {net.name: net for net in nets}
    if len({name.casefold() for name in net_by_name}) != len(net_by_name):
        reasons.append("nets=ambiguous_names")
    for net in nets:
        if not thermal_profile and not net.classes.physical and not net.classes.spacing:
            reasons.append(f"net_class={net.name}:missing_owner")
        if net.classes.physical:
            owner = classes.get(net.classes.physical)
            if owner is None or owner.domain.value != "physical":
                reasons.append(f"net_class={net.name}:missing_physical_owner")
        if net.classes.spacing:
            owner = classes.get(net.classes.spacing)
            if owner is None or owner.domain.value != "spacing":
                reasons.append(f"net_class={net.name}:missing_spacing_owner")
        if (
            net.classes.electrical
            or net.csets.physical
            or net.csets.spacing
            or net.csets.same_net
            or net.properties
        ):
            reasons.append(f"net_owners={net.name}:outside_direct_membership_profile")
    if (
        board.logical.diff_pairs
        or board.logical.net_groups
        or board.logical.pin_pairs
        or board.logical.match_groups
        or board.logical.schedules
        or board.logical.buses
        or board.logical.xnets
    ):
        reasons.append("logical_state=outside_characterized_debug_owners")
    if board.constraints.sets or board.constraints.assignments or board.constraints.overrides:
        reasons.append("legacy_constraint_owners=unsupported")
    if (
        board.constraints.modes
        or board.constraints.class_tables
        or board.constraints.class_pairs
        or board.constraints.design_values
    ):
        reasons.append("additional_constraint_owners=unsupported")
    return reasons, net_by_name


def _debug_thermal_reasons(board: Board, port: BoardPort) -> list[str]:
    reasons: list[str] = []
    has_flash = any(
        master.kind == "FLASH"
        for definition in board.footprints
        for master in Sources.resolved(definition.footprint).masters
    )
    if has_flash:
        if len(board.footprints) != 1 or len(board.placement.components) != 1:
            reasons.append("thermal_placement=requires_one_component_and_one_local_footprint")
    elif len(board.footprints) != 1 or not (1 <= len(board.placement.components) <= 2):
        reasons.append("thermal_placement=requires_one_local_footprint_and_one_or_two_components")
    if board.constraints != type(board.constraints)() or any(
        net.classes != type(net.classes)() or net.csets != type(net.csets)()
        for net in board.logical.nets
    ):
        reasons.append("thermal_owners=constraint_and_class_owners_unsupported")
    for component in board.placement.components:
        if has_flash:
            if component.rotation != 0 or component.pin_overrides:
                reasons.append("thermal_pose=requires_zero_rotation_without_pin_overrides")
        elif component.rotation not in {Decimal(0), Decimal(90)} or component.pin_overrides:
            reasons.append("thermal_pose=requires_zero_or_ninety_rotation_without_pin_overrides")
    for definition in board.footprints:
        sources = Sources.resolved(definition.footprint)
        flash_masters = {master.name for master in sources.masters if master.kind == "FLASH"}
        shape_masters = {master.name for master in sources.masters if master.kind == "SHAPE"}
        flash_references = {
            pad.detail.master
            for recipe in sources.padstacks
            for pad in recipe.pads
            if pad.selector == "TOP"
            and pad.category == "THERMAL"
            and pad.shape == "FLASH"
            and isinstance(pad.detail, NamedFigure)
        }
        shape_references = {
            pad.detail.master
            for recipe in sources.padstacks
            for pad in recipe.pads
            if pad.selector == "TOP"
            and pad.category == "REGULAR"
            and pad.shape == "SHAPE"
            and isinstance(pad.detail, NamedFigure)
        }
        invalid_shape = any(
            len(master.artwork.entities) != 1
            or any(
                entity.kind is not Kind.SHAPE or entity.layer != "ETCH/TOP" or not entity.filled
                for entity in master.artwork.entities
            )
            for master in sources.masters
            if master.kind == "SHAPE"
        )
        if (
            not sources.masters
            or invalid_shape
            or len(flash_masters) + len(shape_masters) != len(sources.masters)
            or flash_references != flash_masters
            or shape_references != shape_masters
        ):
            reasons.append("thermal_masters=requires_resolved_TOP_THERMAL_FLASH_relationship")
    try:
        port.preflight(board)
    except PlainEDAError as error:
        reasons.append(f"thermal_preflight={error.diagnostic.code}:{error.diagnostic.location}")
    return reasons


def _debug_placement_and_routing_reasons(
    board: Board,
    net_by_name: dict[str, Net],
    routed_profile: bool,
) -> list[str]:
    reasons: list[str] = []
    definitions = {item.id.value: item.footprint for item in board.footprints}
    if len(definitions) != len(board.footprints):
        reasons.append("footprint_masters=ambiguous_identity")
    components = board.placement.components
    if routed_profile and not components:
        reasons.append("routed_profile=requires_component_placement")
    components_by_refdes = {item.refdes.casefold(): item for item in components}
    if len(components_by_refdes) != len(components):
        reasons.append("component_refdes=ambiguous")
    authored_pin_overrides = tuple(
        (component, override) for component in components for override in component.pin_overrides
    )
    local_padstack_overrides = tuple(
        (component, override)
        for component, override in authored_pin_overrides
        if override.padstack is not None
    )
    local_padstack_recipe_names = {
        override.padstack
        for _component, override in local_padstack_overrides
        if override.padstack is not None
    }
    local_overrides_by_component: dict[str, int] = {}
    local_override_targets: list[tuple[str, str]] = []
    for component, override in authored_pin_overrides:
        if override.padstack is not None:
            component_key = component.refdes.casefold()
            local_overrides_by_component[component_key] = (
                local_overrides_by_component.get(component_key, 0) + 1
            )
            local_override_targets.append((component_key, override.pin))
    local_padstack_profile = (
        len(authored_pin_overrides) == len(local_padstack_overrides)
        and all(count == 1 for count in local_overrides_by_component.values())
        and len(local_override_targets) == len(set(local_override_targets))
        and all(
            override.properties == () and override.no_connect is None
            for _component, override in local_padstack_overrides
        )
    )
    if authored_pin_overrides and not local_padstack_profile:
        reasons.append("pin_overrides=outside_bounded_one_per_occurrence_TOP_SMD_profile")
    numbered_pins: dict[str, set[str]] = {}
    for component in components:
        if component.footprint not in definitions:
            reasons.append(f"component_master={component.refdes}:missing_reference")
            continue
        if (
            component.side.value != "top"
            or component.rotation not in {Decimal(0), Decimal(90), Decimal(180), Decimal(270)}
            or component.fixed
        ):
            reasons.append(f"component_pose={component.refdes}:outside_top_quarter_turn_profile")
        footprint = definitions[component.footprint]
        pins = {
            pin.number for pin in Pin.read_all(footprint.section("pins")) if pin.kind == "NUMBERED"
        }
        numbered_pins[component.refdes.casefold()] = pins

    declarations = {item.name.casefold(): item for item in board.properties.definitions}
    for component in components:
        for prop in component.properties:
            declaration = declarations.get(prop.name.casefold())
            if (
                declaration is None
                or declaration.objects != ("symbols",)
                or declaration.data_type not in {"STRING", "INTEGER"}
            ):
                reasons.append(f"component_properties={component.refdes}:undeclared_or_unsupported")
                break

    for shape in board.copper.shapes:
        for prop in shape.properties:
            declaration = declarations.get(prop.name.casefold())
            if declaration is None or declaration.objects != ("shapes",):
                reasons.append(
                    f"copper_shape_properties={shape.net}/{shape.layer}:undeclared_or_wrong_owner"
                )
                break
            if (
                declaration.hidden
                or declaration.units
                or declaration.minimum is not None
                or declaration.maximum is not None
            ):
                reasons.append(
                    f"copper_shape_properties={shape.net}/{shape.layer}:uncharacterized_declaration"
                )
                break
            if declaration.data_type == "STRING":
                valid_value = isinstance(prop.value, str)
            elif declaration.data_type == "INTEGER":
                valid_value = isinstance(prop.value, int) and not isinstance(prop.value, bool)
            elif declaration.data_type == "REAL" and isinstance(prop.value, Decimal):
                try:
                    valid_value = exact_number(prop.value) == prop.value
                except PlainEDAError:
                    valid_value = False
            else:
                valid_value = False
            if not valid_value:
                reasons.append(
                    f"copper_shape_properties={shape.net}/{shape.layer}:uncharacterized_value"
                )
                break

    assigned_pins: set[tuple[str, str]] = set()
    pin_map = validation.pin_selector_map(board)
    for net in board.logical.nets:
        for selector in net.pins:
            resolved = pin_map.get(selector)
            if resolved is None:
                reasons.append(f"pin_membership={net.name}:{selector}:unresolved")
                continue
            refdes, number = resolved
            refdes_key = refdes.casefold()
            if refdes_key not in components_by_refdes or number not in numbered_pins.get(
                refdes_key, set()
            ):
                reasons.append(f"pin_membership={net.name}:{selector}:unresolved")
                continue
            pin_key = (refdes_key, number)
            if pin_key in assigned_pins:
                reasons.append(f"pin_membership={selector}:assigned_more_than_once")
            assigned_pins.add(pin_key)
    if routed_profile and any(not net.classes.physical for net in board.logical.nets):
        reasons.append("net_classes=every_net_requires_a_physical_owner")

    if not routed_profile:
        return reasons

    layer_names = {layer.name for layer in board.technology.layers} or {"TOP", "BOTTOM"}
    if layer_names != {"TOP", "BOTTOM"} or any(
        layer != type(layer)(layer.name) for layer in board.technology.layers
    ):
        reasons.append("routing_technology=requires_default_TOP_BOTTOM_layers")
    if (
        board.technology.materials
        or board.technology.stackups
        or board.technology.zones
        or board.technology.shape_dynamic
        or (
            board.technology.shape_static is not None
            and (
                board.technology.shape_static.minimum_island_area is None
                or board.technology.shape_static
                != ShapePolicy(
                    minimum_island_area=board.technology.shape_static.minimum_island_area
                )
            )
        )
        or board.technology.dynamic_fillet
        or board.technology.custom_smooth
    ):
        reasons.append("routing_technology=additional_technology_owners_unsupported")

    if board.routing.routes and not components:
        reasons.append("routing=requires_component_pin_owners")
    for route in board.routing.routes:
        if (
            route.net not in net_by_name
            or route.layer not in layer_names
            or route.width <= 0
            or not route.segments
            or route.start_pin
            or route.end_pin
            or route.start_via is not None
            or route.end_via is not None
            or route.fixed
            or route.dynamic_fillet is not None
        ):
            reasons.append(f"route={route.net}:invalid_owner_or_outside_line_profile")
            continue
        previous_end: Point | None = None
        for segment in route.segments:
            geometry = segment.geometry
            if (
                not isinstance(geometry, Line)
                or segment.width is not None
                or segment.taper is not None
                or segment.static_fillet is not None
                or segment.route_tab is not None
                or segment.fixed
                or (previous_end is not None and geometry.start != previous_end)
            ):
                reasons.append(f"route={route.net}:segments_outside_continuous_plain_line_profile")
                break
            previous_end = geometry.end

    if board.routing.vias:
        padstacks_by_name = {item.name: item for item in board.padstacks}
        via_padstack_names = {via.padstack for via in board.routing.vias}
        unique_padstacks = len(padstacks_by_name) == len(board.padstacks)
        for via_padstack_name in sorted(via_padstack_names):
            padstack = padstacks_by_name.get(via_padstack_name) if unique_padstacks else None
            if (
                padstack is None
                or padstack.usage != "THROUGH_VIA"
                or padstack.fixed
                or padstack.span_locked
                or padstack.plural_via
                or {pad.selector for pad in padstack.pads} != {"TOP", "BOTTOM"}
                or len(padstack.pads)
                != len({(pad.selector, pad.category) for pad in padstack.pads})
                or padstack.drill.kind != "CIRCLE_DRILL"
                or padstack.drill.width <= 0
                or padstack.drill.height <= 0
                or padstack.drill.width != padstack.drill.height
                or padstack.drill.plating != "PLATED"
                or padstack.drill.offset != Point(Decimal(0), Decimal(0))
                or padstack.drill.manufacturing != type(padstack.drill.manufacturing)()
                or any(
                    pad.category != "REGULAR"
                    or pad.shape not in {"CIRCLE", "RECTANGLE", "SQUARE", "OBLONG"}
                    or pad.width <= 0
                    or pad.height <= 0
                    or not isinstance(pad.detail, PlainFigure)
                    or pad.flash is not None
                    for pad in padstack.pads
                )
            ):
                reasons.append("routing_padstack=outside_characterized_through_via_recipe")
                break

        if local_padstack_overrides:
            allowed_local_pads = {
                ("TOP", "REGULAR"),
                ("TOP", "ANTIPAD"),
                ("PASTEMASK_TOP", "PASTEMASK"),
                ("SOLDERMASK_TOP", "SOLDERMASK"),
            }
            local_recipes = [
                padstacks_by_name.get(override.padstack or "")
                for _component, override in local_padstack_overrides
            ]
            recipes_supported = all(
                local_recipe is not None
                and local_recipe.usage == "SMD"
                and not local_recipe.fixed
                and not local_recipe.span_locked
                and not local_recipe.plural_via
                and local_recipe.drill.kind == "NONE"
                and any(
                    pad.selector == "TOP" and pad.category == "REGULAR" for pad in local_recipe.pads
                )
                and {pad.shape for pad in local_recipe.pads} == {"CIRCLE"}
                and all(
                    (pad.selector, pad.category) in allowed_local_pads for pad in local_recipe.pads
                )
                and all(pad.flash is None for pad in local_recipe.pads)
                for local_recipe in local_recipes
            )
            if (
                not local_padstack_profile
                or not recipes_supported
                or local_padstack_recipe_names & via_padstack_names
                or set(padstacks_by_name) != via_padstack_names | local_padstack_recipe_names
            ):
                reasons.append("pin_padstack=outside_bounded_board_owned_circular_TOP_SMD_recipes")
    elif local_padstack_overrides:
        reasons.append("pin_padstack=requires_the_integrated_routed_profile")

    via_locators: set[tuple[object, ...]] = set()
    padstack_names = {item.name for item in board.padstacks}
    for via in board.routing.vias:
        locator = (via.net, via.at, via.padstack, via.from_layer, via.to_layer)
        if locator in via_locators:
            reasons.append("route_vias=ambiguous_native_locator")
        via_locators.add(locator)
        if (
            via.net not in net_by_name
            or via.padstack not in padstack_names
            or via.from_layer != "TOP"
            or via.to_layer != "BOTTOM"
            or via.fixed
            or via.properties
        ):
            reasons.append("route_vias=outside_named_TOP_BOTTOM_through_via_profile")

    if board.copper.shapes or board.routing.vias:
        actual_anchors: Counter[tuple[object, ...]] = Counter()
        for shape in board.copper.shapes:
            if (
                not isinstance(shape.boundary, Circle)
                or shape.voids
                or shape.kind.value != "static"
                or shape.priority is not None
                or shape.parameters is not None
            ):
                reasons.append("static_copper=outside_via_anchor_circle_profile")
                continue
            actual_anchors[
                (shape.net, shape.layer, shape.boundary.center, shape.boundary.radius)
            ] += 1
        expected_anchors = Counter(
            (via.net, "TOP", via.at, Decimal("0.15")) for via in board.routing.vias
        )
        if actual_anchors != expected_anchors:
            reasons.append("static_copper=requires_one_TOP_circle_anchor_per_via")
    return reasons


def _require_board_debug_scope(board: Board, port: BoardPort) -> None:
    """Admit typed Board states whose owners and geometry have a source-only oracle."""
    features = frozenset(required_features(board))
    component_profile = Feature.PLACEMENT in features
    routed_profile = bool(
        features & {Feature.DEFINITIONS, Feature.TECHNOLOGY, Feature.ROUTING, Feature.COPPER_STATIC}
    )
    thermal_profile = any(definition.footprint.masters for definition in board.footprints)
    reasons = _debug_profile_reasons(
        board, port, features, component_profile, routed_profile, thermal_profile
    )
    if thermal_profile:
        reasons.extend(_debug_thermal_reasons(board, port))
        classes: dict[str, NetClass] = {}
    else:
        region_reasons, classes, global_physical_cset_names = _debug_regions_and_classes_reasons(
            board, routed_profile
        )
        reasons.extend(region_reasons)
        reasons.extend(_debug_csets_reasons(board, global_physical_cset_names, routed_profile))
    net_reasons, net_by_name = _debug_nets_and_owners_reasons(board, classes, thermal_profile)
    reasons.extend(net_reasons)
    reasons.extend(_debug_placement_and_routing_reasons(board, net_by_name, routed_profile))
    if reasons:
        raise PlainEDAError(
            "BOARD_DEBUG_PROFILE_UNSUPPORTED",
            (
                "Board debug is limited to observed typed owners with a characterized "
                "source-only oracle."
            ),
            "; ".join(dict.fromkeys(reasons)),
            (
                "Use normal extraction for other Board profiles until their owners and "
                "comparisons are characterized."
            ),
        )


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
    # Source-level relation and zero-value guards remain independent of the adapter.
    board_constraints.require_supported_relations(resolved.value)
    board_constraints.validate_zero_special_values(resolved.value)
    features = required_features(resolved.value)
    # The adapter's complete owner/profile preflight must precede publication state,
    # destination locks, staging, and native mutation.
    port.preflight(resolved.value)
    port.profile.require(features)
    plan = BoardBuildPlan(resolved.value, resolved.semantic_digest, features)
    with Publication(
        destination,
        state,
        replace=replace,
        inputs=resolved.snapshot.publication_inputs,
        input_guard=resolved.snapshot.verify_bindings,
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
            plan.board,
            verified_board(plan.board, observed),
            technology_defaults=observed.technology_defaults,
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
    changes = _source_roundtrip_changes(expected, restored.value)
    if changes:
        raise PlainEDAError(
            "BOARD_CANONICAL_ROUNDTRIP_MISMATCH",
            "Board source serialization changed state.",
            changes[0].path,
        )
    return restored


def _source_cset_state(board: Board) -> Table:
    """Index canonical CSet declarations by their family and natural name."""
    declarations = csets_document(validation.normalized_csets(board))
    families: dict[str, list[tuple[str, Table]]] = {}
    for raw in sequence(declarations.require("csets")):
        declaration = table(raw)
        family = text(declaration.require("family"))
        name = text(declaration.require("name"))
        families.setdefault(family, []).append((name, declaration))
    return Table(
        (
            (
                "csets",
                Table(
                    tuple(
                        (family, Table(tuple(sorted(named))))
                        for family, named in sorted(families.items())
                    )
                ),
            ),
        )
    )


def _source_roundtrip_changes(expected: Board, actual: Board) -> tuple[Change, ...]:
    """Compare native semantics and the authored CSet declarations independently."""
    cset_changes = compare_documents(_source_cset_state(expected), _source_cset_state(actual))
    return (*cset_changes, *compare(expected, actual))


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
    project_snapshot: Snapshot | None = None,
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
            inputs=(
                (native, input_digest_before),
                *(project_snapshot.publication_inputs if project_snapshot is not None else ()),
            ),
            input_guard=(
                project_snapshot.verify_bindings if project_snapshot is not None else None
            ),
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
            operation_report.value(
                "grid_conversion_status",
                "COMPUTED" if target_units != observed_units else "UNCHANGED",
            )
            operation_report.value("grid_conversion_target_units", target_units.name)
            operation_report.value("grid_conversion_target_accuracy", target_units.accuracy)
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
        changes = _source_roundtrip_changes(board, first.value)
        if changes or first.semantic_digest != source_digest:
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
                changes[0].path if changes else "",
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
        changes = _source_roundtrip_changes(first.board, second.value)
        if changes:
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
                changes[0].path,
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
