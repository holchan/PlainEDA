"""The real, isolated Allegro Board port with an explicit bounded native profile."""

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Never

from plaineda.board import constraints as board_constraints
from plaineda.board import model as m
from plaineda.board.capabilities import Feature, Gate, Profile, Status
from plaineda.board.model import Board
from plaineda.board.ports import BoardBuildPlan, BoardObservation, BoardPort, UnknownPersistent
from plaineda.board.source import blank, from_data, required_features
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board import (
    components,
    connections,
    property_dictionary,
    route_assertions,
    stackups,
    technology,
)
from plaineda.native.allegro.board import constraints as native_constraints
from plaineda.native.allegro.board import (
    drawing as board_drawing,
)
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.routing import FUNCTIONS
from plaineda.native.allegro.board.routing import plan as routing_plan
from plaineda.native.allegro.board.routing import read as read_board
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import string
from plaineda.native.allegro.source_reader import read_units

SUPPORTED = {
    Feature.BLANK: "Fresh blank Board, profile defaults and independent reopened-state audit.",
    Feature.DEFINITIONS: (
        "Explicit primitive through-hole routing padstacks used by TOP-to-BOTTOM vias. "
        "Local two-pin SMD packages with compatible shared native resources; "
        "a four-definition, twelve-occurrence native gate covers shared and distinct pad recipes. "
        "One occurrence-local replacement is verified for an unfixed rectangular TOP SMD recipe "
        "on a numbered physical pin; the combined 4/12 closure fixture also includes that route "
        "alongside fixed state, typed occurrence properties, and pin-to-via/copper connectivity. "
        "Module and ViaStructure remain gated."
    ),
    Feature.PLACEMENT: (
        "Local two-pin SMD Footprint definitions and repeated fixed or unfixed components at "
        "TOP/BOTTOM poses. Quarter turns are exact; non-quarter angles are supported at "
        "0.001-degree increments, with pin origins projected to the Board unit grid and exact "
        "half-grid ties refused. Shared Footprint build/decoder, embedded extraction and isolated "
        "rebuild. One occurrence-local physical-pin padstack binding is verified for a rectangular "
        "TOP SMD recipe; an integrated four-definition/twelve-occurrence fixture combines it with "
        "fixed state, typed occurrence properties, nets and routing."
    ),
    Feature.PROPERTY_DICTIONARY: (
        "Visible, design-owned STRING/INTEGER declarations for placed symbols, physical pins, "
        "named nets, and static copper shapes. Unitless, unbounded scalar REAL assignments are "
        "characterized for named nets at 1.25, static copper shapes at 1.23457, and placed "
        "symbols at 1.23457. For a placed symbol, requesting 1.23456789 reopens as 1.23457 and "
        "fails semantic comparison before publication. No general REAL precision or rounding "
        "rule is established. Assignments are read from and written to the exact declared owner; "
        "units, ranges, REAL physical-pin owners, other values, and other options remain gated."
    ),
    Feature.TECHNOLOGY: (
        "Default TOP/BOTTOM signal layers and live thickness, width, conductivity, etch_factor and "
        "si_ignore overrides, compared by value against an independently observed fresh "
        "bootstrap; conductivity is integral, unit-independent mho/cm on the bounded "
        "signal layers. PRIMARY ordered TOP/BOTTOM with at most two named internal signal layers; "
        "internal dielectric entries use the characterized Allegro defaults. A two-layer PRIMARY "
        "may also have one named TOP-only secondary stackup. Other technology remains gated."
    ),
    Feature.CONSTRAINT_CSETS: (
        "Sparse Physical, Spacing and SameNet CSet definitions through Allegro's direct CSet APIs; "
        "native-profile defaults are canonicalized to absence. Generic Net-owned CSet assignments "
        "remain separately feature-gated; optional CSet/1 locks are supported for "
        "Physical, Spacing and SameNet definitions. "
        "Board CSet rules are admitted only when the rule profile verifies the Board context; "
        "Physical vias remains Footprint-only and is refused for Board. "
        "A locked Electrical CSet may be empty or contain only the characterized integer "
        "Maximum_Via_Count value, and may be assigned directly to a named Net. A class-owned "
        "Electrical CSet is limited to the bounded NetClass profiles documented for "
        "board.net-classes; mixed direct/class Electrical assignments remain gated. Other "
        "Electrical values, owners, and typed Board target overrides remain gated."
    ),
    Feature.CONSTRAINT_OVERRIDES: (
        "Distinct named Nets in one populated Physical NetClass inheriting one global "
        "width_min CSet "
        "may each own a local minimum_width property. The Product reader and writer impose no "
        "numeric owner-count ceiling; Allegro 25.1 S010 source-only G1/reopen/extract/G2 evidence "
        "covers exactly three Net owners at 0.2 mm (equal to inherited width_min), 0.35 mm, and "
        "0.4 mm. Existing single-Net routes separately cover maximum_width or combined "
        "minimum_width/maximum_width; maximum_width must exceed inherited width_min. Multi-Net "
        "maximum_width, other target owners, Region/CSet precedence, DRC effects and higher-"
        "cardinality stress remain gated or uncharacterized."
    ),
    Feature.CONSTRAINT_MODES: (
        "Global per-check on/off Analysis Modes for profile-enumerated Physical, Spacing and "
        "SameNet checks. The documented Electrical Impedance and Maximum_Via_Count checks accept "
        "on, off or batch through their native Electrical mode owner. Other Electrical checks and "
        "unrelated Board constraint owners remain gated."
    ),
    Feature.CONSTRAINT_ASSIGNMENTS: (
        "A Net owns at most one direct Physical, Spacing and SameNet CSet association per family, "
        "written to and independently read from the exact named native net. Other generic Board "
        "constraint targets remain gated."
    ),
    Feature.NET_CLASSES: (
        "Single-domain Physical or Spacing NetClasses with direct named-Net membership and an "
        "optional domain-compatible generic CSet. Native class membership is read directly, "
        "independently reopened and kept distinct from hierarchy-derived membership. Bounded "
        "Electrical support is limited to either one class with one or two direct Nets and a "
        "distinct locked class-owned CSet containing Maximum_Via_Count=2, or two classes with one "
        "distinct direct Net and one distinct locked class-owned CSet each containing "
        "Maximum_Via_Count=2 and 3. The existing one-Net-per-class routes prove persistence and "
        "reconstruction, not DRC behavior or precedence; the one-class/two-Net extension still "
        "requires its native roundtrip proof. "
        "Mixed class domains, more than two total members, empty classes, other Electrical values, "
        "and direct Net Electrical CSet assignments coexisting with class-owned Electrical Csets "
        "remain gated."
    ),
    Feature.CLASS_CLASS_SPACING: (
        "Offline ClassPair planning accepts one named Spacing or SameNet CSet for unordered "
        "endpoints between directly populated Spacing NetClasses. A self-pair is supported "
        "when its Spacing NetClass has a direct Net member; scope may be global or one named "
        "Region, and the same endpoints may have one owner in each scope. Allegro 25.1 S010 "
        "independent reopen, extraction and source-only generation two cover the Spacing CSet "
        "cases, including regional self-pairs and global/regional coexistence. SameNet CSet "
        "relations are admitted by offline planning but are not covered by that reopen evidence. "
        "Physical, Electrical, mixed-domain and other scope forms remain fail-closed."
    ),
    Feature.REGIONS: (
        "Bounded rectangular profiles include one Region with one to three disjoint child "
        "rectangles; two Regions with either one child each or exactly two disjoint rectangular "
        "children each; and three through five disjoint Regions with one child each. This includes "
        "the single-rectangle case. Multi-shape "
        "Regions require one direct Physical Region-Class relation; same-owner and cross-owner "
        "overlap is refused. Allegro 25.1 S010 has source-only G1/reopen/extract/G2 evidence for "
        "three child rectangles in one Region and for the two-Region 2-by-2 profile in normal "
        "mode; that exact 2-by-2 profile is refused in debug. The three-Region normal/debug "
        "proof and the five-Region normal-mode source-only G1/reopen/extract/G2 proof each "
        "cover one child per Region. The four-Region one-child profile is admitted by the "
        "typed gate but has no separate native roundtrip proof. Five-Region debug is not "
        "covered. One Region "
        "with one circle or one simple closed line-only polygon is a separate "
        "single-child profile. "
        "Other child-count combinations, more than five Regions, more than three children, three "
        "or more multi-shape Regions, other layers/class owners, arc-based paths, and general "
        "geometry in debug remain gated. Spatial DRC refresh remains characterized only for one "
        "Region."
    ),
    Feature.RIGID_FLEX: (
        "One explicitly named Zone with a simple closed straight-edge boundary of at most 512 "
        "segments, associated with PRIMARY or a named TOP-only secondary stackup; curves, "
        "self-intersections, bend radius and multiple Zones are refused."
    ),
    Feature.LOGICAL: (
        "Named nets, explicit component pin membership, visible STRING/INTEGER user properties "
        "and scalar REAL user properties owned by named nets, directed user-defined differential "
        "pairs with inherited "
        "gap, named user NetGroups of directly named nets, ordered Buses with direct net members, "
        "unordered direct-net physical PinPairs retained by membership-only MatchGroups, and "
        "complete ordered schedules on directly named nets. Each net may belong to only one "
        "NetGroup; overlapping Buses remain refused. Authored pair gaps, MatchGroup relative-delay "
        "overrides, XNet semantics, empty groups and other higher logical relationships remain "
        "refused."
    ),
    Feature.COPPER_STATIC: (
        "Static circles and closed line polygons on TOP/BOTTOM, with explicit circle/polygon "
        "voids, without policy or property overrides."
    ),
    Feature.DRAWING: (
        "Direct design-owned ordinary open Line drawings on BOARD GEOMETRY/OUTLINE with "
        "positive on-grid widths, no fixed state or Text. Allegro 25.1 S010 proves one path "
        "at 0.2 mm and two disjoint paths at independent 0.2/0.35 mm widths through save, "
        "independent reopen, extraction and source-only generation two in mm/4. Multi-segment "
        "chains use DRAWING_MULTI_SEGMENT; other roles/layers, touching or overlapping paths, "
        "broader multiplicity and Text remain outside this qualification."
    ),
    Feature.DRAWING_MULTI_SEGMENT: (
        "One direct design-owned ordinary Drawing path on BOARD GEOMETRY/OUTLINE may contain a "
        "continuous open chain of straight Line segments with one positive shared width, no fixed "
        "state or Text. Allegro 25.1 S010 proves the two-segment chain (10,10)->(12,10)->(14,12) "
        "at 0.2 mm through save, independent reopen, extraction and source-only generation two. "
        "Longer chains are implemented by the same path route but are not separately "
        "characterized. Other roles, layers, curved, closed or disconnected paths, multiple "
        "Drawing objects, fixed state and Text remain gated."
    ),
    Feature.ROUTING: (
        "Line/arc paths with mixed widths connected to explicitly authored same-net static copper "
        "or through vias, plus same-net component pin origins at exact quarter turns or the "
        "characterized non-quarter Board-grid projection on their side. Exact half-grid ties, "
        "floating routes and endpoint/managed controls are refused. "
        "Unfixed TOP-to-BOTTOM through vias use the shared explicit primitive recipes."
    ),
    Feature.REGION_GENERAL_GEOMETRY: (
        "One Region with one circle or one simple closed line-only polygon on "
        "CONSTRAINT REGION/OUTER_LAYERS is proven through Allegro 25.1 S010 build, independent "
        "reopen, normal extraction and source-only generation two. The isolated implementation "
        "also admits one exact circular arc sector closed by its two radial lines; its native "
        "G1/reopen/extract/source-only G2 oracle remains pending. Other arc-based Region paths, "
        "additional general-geometry children, and general geometry in rectangular debug "
        "profiles remain refused."
    ),
}
BLOCKED = {
    Feature.ROUTE_FIXED: (
        "Direct CLINE FIXED ownership has native G1/G2 and causal owner-removal evidence for one "
        "profile; the capability remains EXPERIMENTAL."
    ),
    Feature.CONSTRAINT_VIA_LIST: (
        "Physical Via List has native setter/getter and Product G1/G2/clear characterization for "
        "one global Physical CSet; the capability remains EXPERIMENTAL."
    ),
    Feature.VIA_STRUCTURE: "Development route needs a clean assertion-only certification gate.",
    Feature.MODULE: "Module occurrence placement and independent reopen remain unproved.",
    Feature.MODULE_DEFINITION: (
        "Module definition creation, owned content, extraction, and independent reopen remain "
        "unproved."
    ),
    Feature.DYNAMIC_FILLET: "Causal dynamic-fillet regeneration and reopen remain unproved.",
}

PROFILE = Profile(
    "allegro-25.1-s010-board-simple-9",
    tuple(
        Gate(
            feature,
            Status.SUPPORTED
            if feature in SUPPORTED
            else Status.EXPERIMENTAL
            if feature in {Feature.VIA_STRUCTURE, Feature.ROUTE_FIXED, Feature.CONSTRAINT_VIA_LIST}
            else Status.UNSUPPORTED,
            SUPPORTED.get(
                feature,
                BLOCKED.get(
                    feature,
                    "No certified construction/extraction route is registered in this profile.",
                ),
            ),
        )
        for feature in Feature
    ),
)

NATIVE_UNITS = {"mm": "millimeters", "mil": "mils", "in": "inches", "um": "microns"}


def preflight(board: Board) -> None:
    """Check this exact authored state without opening or mutating Allegro."""
    _preflight_board(board, PROFILE)


def _preflight_board(board: Board, profile: Profile) -> None:
    seen_nets: dict[str, str] = {}
    for net in board.logical.nets:
        folded = net.name.casefold()
        prev = seen_nets.get(folded)
        if prev is not None:
            raise PlainEDAError(
                "DUPLICATE_ID",
                f"Board net names collide case-insensitively in Allegro: {prev!r} vs {net.name!r}.",
                net.name,
            )
        seen_nets[folded] = net.name
    board_constraints.require_supported_relations(board)
    _require_supported_electrical_netclass_profile(board)
    profile.require(required_features(board))
    drawing_code = board_drawing.plan(
        board,
        allow_multisegment=(profile.gate(Feature.DRAWING_MULTI_SEGMENT).status is Status.SUPPORTED),
    )
    constraint_code = native_constraints.plan(
        board,
        allow_physical_via_lists=(
            profile.gate(Feature.CONSTRAINT_VIA_LIST).status is Status.SUPPORTED
        ),
    )
    tech_code = technology.plan(board.technology, geometry=False, units=board.units)
    stackup_code = stackups.plan(board.technology, board.units)
    bootstrap(
        board.units,
        (*tech_code, *stackup_code, *routing_plan(board), *drawing_code, *constraint_code),
    )


def _require_supported_electrical_netclass_profile(board: Board) -> None:
    """Admit the characterized Electrical NetClass owner shape and reject other owners."""
    all_classes = board.constraints.net_classes
    electrical_classes = tuple(
        net_class for net_class in all_classes if net_class.domain is m.NetClassDomain.ELECTRICAL
    )
    if not electrical_classes:
        return

    def refuse(reason: str) -> Never:
        raise PlainEDAError(
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
            "Electrical NetClass CSet construction requires nonempty classes with distinct, "
            "locked class-owned Maximum_Via_Count definitions.",
            reason,
            "Give each Electrical class at least one direct Net and one distinct locked "
            "class-owned CSet containing only a non-negative integer Maximum_Via_Count value, "
            "keep NetClass names unique across domains, do not assign an Electrical class "
            "under physical or spacing slots, and do not also assign an Electrical CSet "
            "directly to a Net.",
        )

    all_class_names = tuple(net_class.name for net_class in all_classes)
    if len(all_class_names) != len(set(all_class_names)):
        refuse("constraints.net_classes=duplicate_name")

    electrical_class_names = {net_class.name for net_class in electrical_classes}
    for net in board.logical.nets:
        if net.classes.physical in electrical_class_names:
            refuse(f"logical.nets[{net.name}].classes.physical={net.classes.physical}")
        if net.classes.spacing in electrical_class_names:
            refuse(f"logical.nets[{net.name}].classes.spacing={net.classes.spacing}")
        if net.classes.electrical and net.classes.electrical not in electrical_class_names:
            refuse(f"logical.nets[{net.name}].classes.electrical={net.classes.electrical}")

    members_by_class = {
        net_class.name: tuple(
            net.name for net in board.logical.nets if net.classes.electrical == net_class.name
        )
        for net_class in electrical_classes
    }
    if any(not members for members in members_by_class.values()):
        refuse("constraints.net_classes.electrical_members=empty_class")
    member_names = tuple(member for members in members_by_class.values() for member in members)
    if len(member_names) != len(set(member_names)):
        refuse("constraints.net_classes.electrical_members=duplicate_net_owner")

    cset_names = tuple(net_class.cset for net_class in electrical_classes)
    if any(not name for name in cset_names) or len(set(cset_names)) != len(cset_names):
        refuse("constraints.net_classes.electrical_csets=requires_distinct_class_owners")
    electrical_csets = tuple(
        cset for cset in board.constraints.csets if cset.family == "electrical"
    )
    if {cset.name for cset in electrical_csets} != set(cset_names):
        refuse("constraints.csets.electrical=requires_exact_class_owned_definitions")
    if any(net.csets.electrical for net in board.logical.nets):
        refuse("logical.nets.csets.electrical=direct_and_class_owners_coexist")

    for net_class in electrical_classes:
        cset = next((item for item in electrical_csets if item.name == net_class.cset), None)
        if cset is None or not cset.locked:
            refuse(f"constraints.net_classes[{net_class.name}].cset=requires_locked_owner")
        if not cset.rules:
            refuse(f"constraints.csets[{cset.name}].rules=requires_at_least_one_value")
        for rule in cset.rules:
            if rule.name != "Maximum_Via_Count" or type(rule.value) is not int:
                refuse(f"constraints.csets[{cset.name}].rules=Maximum_Via_Count_integer_only")


def bootstrap(units: Units, body: tuple[str, ...] = ()) -> str:
    """Create units and symmetric native work extents before authored Board geometry."""
    minimum = {"mm": 1, "mil": 0, "in": 2, "um": 0}[units.name]
    if not minimum <= units.accuracy <= 4:
        code = (
            "BOARD_ACCURACY_NOT_CERTIFIED"
            if units.name == "mil" and units.accuracy == 5
            else "BOARD_UNSUPPORTED_UNITS"
        )
        raise PlainEDAError(
            code,
            f"Allegro 25.1 Board geometry is not certified for "
            f"{units.name}/{units.accuracy}; the documented range is {minimum}–4.",
            f"design.units={units.name}, design.accuracy={units.accuracy}",
            "Keep the source unchanged and select a documented design grid. "
            "The build does not quantize or downgrade accuracy.",
        )
    return "\n".join(
        (
            f"(unless (axlDBChangeDesignUnits {string(NATIVE_UNITS[units.name])} "
            f'{units.accuracy} nil) (error "BOARD_UNITS_FAILED"))',
            (
                "(unless (axlDBChangeDesignExtents "
                "(list (list -10000 -10000) (list 10000 10000))) "
                '(error "BOARD_DESIGN_EXTENTS_FAILED"))'
            ),
            *body,
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "BOARD_SAVE_FAILED"))',
        )
    )


@dataclass(frozen=True)
class AllegroBoardPort:
    runtime: Runtime

    @property
    def profile(self) -> Profile:
        return PROFILE

    def preflight(self, board: Board) -> None:
        _preflight_board(board, self.profile)

    def materialize(self, plan: BoardBuildPlan, staging: Path) -> Path:
        board_constraints.require_supported_relations(plan.board)
        _require_supported_electrical_netclass_profile(plan.board)
        self.profile.require(plan.required)
        self.profile.require(required_features(plan.board))
        drawing_code = board_drawing.plan(
            plan.board,
            allow_multisegment=(
                self.profile.gate(Feature.DRAWING_MULTI_SEGMENT).status is Status.SUPPORTED
            ),
        )
        constraint_plan = native_constraints.plan(
            plan.board,
            allow_physical_via_lists=(
                self.profile.gate(Feature.CONSTRAINT_VIA_LIST).status is Status.SUPPORTED
            ),
        )
        code = bootstrap(
            plan.board.units,
            (
                *property_dictionary.plan(plan.board.properties.definitions),
                *technology.plan(
                    plan.board.technology,
                    geometry=bool(
                        plan.board.copper.shapes
                        or plan.board.routing.routes
                        or plan.board.routing.vias
                    ),
                    units=plan.board.units,
                ),
                *stackups.plan(plan.board.technology, plan.board.units),
                *constraint_plan,
                *routing_plan(plan.board, include_setup=False),
                *drawing_code,
            ),
        )
        resources = components.resources(plan.board, staging / "footprints", self.runtime)
        self.runtime.run(
            staging / "native",
            code,
            new_name="PlainEDABoard",
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlDBChangeDesignExtents",
                *FUNCTIONS,
                *(("axlDiffPair",) if plan.board.logical.diff_pairs else ()),
                *(
                    ("axlDBCreateGroup",)
                    if plan.board.logical.net_groups or plan.board.logical.buses
                    else ()
                ),
                *(("axlScheduleNet",) if plan.board.logical.schedules else ()),
                *(("axlPinPair",) if plan.board.logical.pin_pairs else ()),
                *(
                    ("axlMatchGroupCreate", "axlMatchGroupAdd")
                    if plan.board.logical.match_groups
                    else ()
                ),
                *(
                    ("axlDBGetPropDictEntry", "axlDBCreatePropDictEntry")
                    if plan.board.properties.definitions
                    else ()
                ),
                *(
                    ("axlDBAddProp",)
                    if any(
                        net.csets.physical
                        or net.csets.spacing
                        or net.csets.same_net
                        or net.csets.electrical
                        for net in plan.board.logical.nets
                    )
                    or any(value.cset for value in plan.board.constraints.net_classes)
                    or plan.board.constraints.overrides
                    or any(shape.properties for shape in plan.board.copper.shapes)
                    else ()
                ),
                *(
                    ("axlNetClassCreate", "axlNetClassAdd")
                    if plan.board.constraints.net_classes
                    else ()
                ),
                *(
                    ("axlCnsClassTableCreate", "axlCnsClassTableSeek")
                    if plan.board.constraints.class_pairs
                    or any(region.class_rules for region in plan.board.constraints.regions)
                    else ()
                ),
                *(
                    ("axlRegionCreate", "axlRegionAdd", "axlDBCreateRectangle")
                    if plan.board.constraints.regions
                    else ()
                ),
                *(
                    (
                        "axlCNSCreate",
                        "axlCNSSetPhysical",
                        "axlCNSSetSpacing",
                        "axlCNSSetSameNet",
                        "axlCNSGetPhysical",
                        "axlCnsGetViaList",
                        "axlCnsDeleteVia",
                        "axlCNSIsCsetLocked",
                        "axlCNSCsetLock",
                        "axlCnsList",
                    )
                    if plan.board.constraints.csets
                    else ()
                ),
                *(
                    ("axlCNSEcsetCreate",)
                    if any(cset.family == "electrical" for cset in plan.board.constraints.csets)
                    else ()
                ),
                *(
                    ("axlCNSEcsetValueSet",)
                    if any(
                        cset.family == "electrical" and cset.rules
                        for cset in plan.board.constraints.csets
                    )
                    else ()
                ),
                *(
                    ("axlGetAttachment", "axlSetAttachment")
                    if plan.board.technology.materials
                    else ()
                ),
                *(
                    ("axlShapeRaisePriority", "axlShapeDynamicUpdate")
                    if any(shape.kind == m.ShapeKind.DYNAMIC for shape in plan.board.copper.shapes)
                    else ()
                ),
                *native_constraints.required_mode_apis(plan.board.constraints.modes),
            ),
            resources=resources,
        )
        result = staging / "native/result.brd"
        if not result.is_file():
            raise PlainEDAError("BOARD_NATIVE_OUTPUT_MISSING", "The saved Board is absent.")
        if plan.board.footprints:
            components.verify_text(
                plan.board, observe(result, staging / "package-text-reopen", self.runtime)
            )
        return result

    def inspect_native(self, native: Path, staging: Path) -> BoardObservation:
        return self._observe(native, staging)

    def observe_reopened(self, native: Path, staging: Path) -> BoardObservation:
        return self._observe(native, staging)

    def _observe(self, native: Path, staging: Path) -> BoardObservation:
        if native.suffix.lower() != ".brd":
            raise PlainEDAError("BOARD_NATIVE_TYPE_MISMATCH", "Select an Allegro .brd file.")
        original_digest = content_digest(native)

        def complete(result: BoardObservation) -> BoardObservation:
            if content_digest(native) != original_digest:
                raise PlainEDAError(
                    "INPUT_CHANGED", "The native Board changed during observation.", str(native)
                )
            return result

        observed = observe(native, staging / "independent", self.runtime)
        if observed.design_type != ("LAYOUT", "BOARD"):
            raise PlainEDAError("BOARD_NATIVE_TYPE_MISMATCH", "The native design is not a Board.")
        units = read_units(observed)
        native_defaults: Observation | None = None

        def read_defaults() -> Observation:
            nonlocal native_defaults
            if native_defaults is None:
                native_defaults = self._reference(
                    from_data(blank(unit=units.name, accuracy=units.accuracy)),
                    staging / "technology-bootstrap",
                )
            return native_defaults

        try:
            board = read_board(
                observed,
                allow_multisegment_drawing=(
                    self.profile.gate(Feature.DRAWING_MULTI_SEGMENT).status is Status.SUPPORTED
                ),
            )
            definitions = components.read_definitions(
                observed, native, staging / "footprints", self.runtime, defaults=read_defaults
            )
            board = replace(board, footprints=definitions)
            property_definitions = property_dictionary.read(observed, board)
            # Property declarations are board-global, so read static copper a
            # second time only after package-owned dictionary names are known.
            board = read_board(
                observed,
                property_definitions,
                allow_multisegment_drawing=(
                    self.profile.gate(Feature.DRAWING_MULTI_SEGMENT).status is Status.SUPPORTED
                ),
            )
            board = replace(board, footprints=definitions)
            placement = components.read_placement(observed, property_definitions)
            board = replace(
                board,
                placement=placement,
                properties=replace(
                    board.properties,
                    definitions=property_definitions,
                ),
            )
            baseline = read_defaults()
            defaults = technology.layers(baseline)
            overrides = technology.read(observed, baseline)
            board = replace(
                board,
                technology=replace(
                    board.technology,
                    layers=overrides.layers,
                    materials=overrides.materials,
                    shape_static=overrides.shape_static,
                    shape_dynamic=overrides.shape_dynamic,
                    dynamic_fillet=overrides.dynamic_fillet,
                    custom_smooth=overrides.custom_smooth,
                ),
            )
            decoded_constraints = native_constraints.read_state(observed, units, board)
            observed_classes, class_memberships = connections.read_net_classes(observed)
            board = replace(
                board,
                constraints=replace(
                    board.constraints,
                    csets=decoded_constraints.csets,
                    modes=decoded_constraints.modes,
                    net_classes=observed_classes,
                ),
            )
            observed_nets = connections.read(observed, property_definitions, class_memberships)
            observed_overrides = connections.read_net_overrides(observed, units)
            board = replace(
                board,
                logical=replace(board.logical, nets=observed_nets),
                constraints=replace(board.constraints, overrides=observed_overrides),
            )
            regions = connections.read_regions(observed, units, board)
            board = replace(
                board,
                constraints=replace(board.constraints, regions=regions),
            )
            class_pairs = connections.read_class_pairs(observed, board)
            board = replace(
                board,
                constraints=replace(board.constraints, class_pairs=class_pairs),
            )
            observed_pin_pairs = connections.read_pin_pairs(observed)
            board = replace(
                board,
                logical=replace(
                    board.logical,
                    diff_pairs=connections.read_diff_pairs(observed),
                    net_groups=connections.read_net_groups(observed),
                    buses=connections.read_buses(observed),
                    pin_pairs=observed_pin_pairs,
                    match_groups=connections.read_match_groups(observed, observed_pin_pairs),
                    schedules=connections.read_schedules(observed, observed_nets),
                ),
            )
            routing_plan(board)
        except PlainEDAError as exc:
            if exc.diagnostic.code in {"NATIVE_TIMEOUT", "CANCELLED", "INPUT_CHANGED"}:
                raise
            board = from_data(blank(unit=units.name, accuracy=units.accuracy))
            category = (
                "property"
                if exc.diagnostic.code.startswith("BOARD_NATIVE_PROPERTIES")
                or exc.diagnostic.code == "BOARD_PROPERTY_DEFINITION_UNSUPPORTED"
                else "unclassified-native-state"
            )
            return complete(
                BoardObservation(
                    board,
                    self.profile.name,
                    (
                        UnknownPersistent(
                            exc.diagnostic.location or "native-observation",
                            category,
                            exc.diagnostic.message,
                        ),
                    ),
                )
            )
        # The reference is freshly constructed from independently decoded native
        # semantics. It is never the user's original or the builder's cached plan.
        factory = self._reference(board, staging / "profile-reference")
        return complete(
            BoardObservation(
                board,
                self.profile.name,
                differences(factory, observed),
                defaults,
                route_assertions.read(board, observed),
            )
        )

    def _reference(self, board: Board, staging: Path) -> Observation:
        native = self.materialize(
            BoardBuildPlan(board, "native-independent-reference", required_features(board)),
            staging / "materialized",
        )
        return observe(native, staging / "reopen", self.runtime)


def connect(root: Path | None = None, product: str | None = None, timeout: int = 120) -> BoardPort:
    return AllegroBoardPort(Runtime.discover(root, product, timeout))
