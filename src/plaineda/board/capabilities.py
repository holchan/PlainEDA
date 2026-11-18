"""Explicit implementation gates; source representability is not native certification."""

from dataclasses import dataclass
from enum import StrEnum

from plaineda.core.diagnostics import PlainEDAError


class Feature(StrEnum):
    BLANK = "board.blank-bootstrap"
    DESIGN = "board.design"
    DEFINITIONS = "board.definitions"
    TECHNOLOGY = "board.technology"
    CONSTRAINT_CSETS = "board.constraint-csets"
    CONSTRAINT_VIA_LIST = "board.constraint-via-list"
    CONSTRAINT_MODES = "board.constraint-check-modes"
    CONSTRAINT_ASSIGNMENTS = "board.constraint-assignments"
    CONSTRAINT_OVERRIDES = "board.constraint-overrides"
    NET_CLASSES = "board.net-classes"
    CLASS_CLASS_SPACING = "board.class-class-spacing"
    REGIONS = "board.constraint-regions"
    REGION_GENERAL_GEOMETRY = "board.constraint-region-general-geometry"
    CONSTRAINTS = "board.constraints"
    LOGICAL = "board.logical"
    PLACEMENT = "board.placement"
    ROUTING = "board.routing"
    ROUTE_FIXED = "board.route-fixed"
    COPPER_STATIC = "board.copper-static"
    COPPER_DYNAMIC = "board.copper-dynamic"
    RIGID_FLEX = "board.rigid-flex-zones"
    BACKDRILL = "board.backdrill-policy"
    TAPER = "board.taper"
    STATIC_FILLET = "board.static-fillet"
    DYNAMIC_FILLET = "board.dynamic-fillet-regeneration"
    ROUTE_TAB = "board.route-tab"
    VIA_ARRAY = "board.via-array"
    VIA_STRUCTURE = "board.via-structure"
    MODULE = "board.module-occurrence"
    MODULE_DEFINITION = "board.module-definition"
    ATTACHMENTS = "board.attachments"
    DRAWING = "board.drawing"
    DRAWING_MULTI_SEGMENT = "board.drawing-multi-segment"
    MANUFACTURING = "board.manufacturing"
    PROPERTY_DICTIONARY = "board.property-dictionary"
    PROPERTIES = "board.properties"


class Status(StrEnum):
    SUPPORTED = "supported"
    EXPERIMENTAL = "experimental"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class Gate:
    feature: Feature
    status: Status
    reason: str


@dataclass(frozen=True)
class Profile:
    name: str
    gates: tuple[Gate, ...]

    def __post_init__(self) -> None:
        if not self.name or len({gate.feature for gate in self.gates}) != len(self.gates):
            raise PlainEDAError(
                "BOARD_INVALID_PROFILE", "Capability gates must be unique and named."
            )

    def gate(self, feature: Feature) -> Gate:
        return next(
            (gate for gate in self.gates if gate.feature == feature),
            Gate(feature, Status.UNSUPPORTED, "No implementation is registered in this profile."),
        )

    def require(self, features: tuple[Feature, ...]) -> None:
        for feature in features:
            gate = self.gate(feature)
            if gate.status == Status.SUPPORTED:
                continue
            code = {
                Feature.MODULE: "BOARD_UNSUPPORTED_MODULE_OCCURRENCE",
                Feature.MODULE_DEFINITION: "BOARD_UNSUPPORTED_MODULE_DEFINITION",
                Feature.VIA_STRUCTURE: "BOARD_UNCERTIFIED_VIASTRUCTURE",
                Feature.REGION_GENERAL_GEOMETRY: "BOARD_REGION_GEOMETRY_UNVERIFIED",
                Feature.DYNAMIC_FILLET: "BOARD_UNSUPPORTED_DYNAMIC_FILLET_REGENERATION",
                Feature.CONSTRAINT_VIA_LIST: "BOARD_CSET_RULE_UNVERIFIED",
            }.get(feature, "BOARD_UNSUPPORTED_CAPABILITY")
            raise PlainEDAError(
                code,
                f"{feature}: {gate.status}. {gate.reason}",
                self.name,
                "Use a profile with proved support for the required semantics.",
            )
