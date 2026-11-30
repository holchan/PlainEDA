"""Sparse owned constraint tables, fixed defaults and independent native readback."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from functools import lru_cache
from pathlib import Path

from plaineda.core.constraints import (
    ConstraintRule,
    CSet,
    CSetLayerGroup,
    NormalizedCSet,
    RuleScope,
    RuleType,
    normalize_cset,
)
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Scalar, Table, load, sequence, table, text
from plaineda.core.values import EntityId, Units
from plaineda.footprint.constraints import (
    CONSTRAINTS_SCHEMA,
    Assignment,
    Constraints,
    Definition,
    Mode,
    Value,
)
from plaineda.native.allegro.constraint_profile import NativeRuleSpec as ConstraintRuleSpec
from plaineda.native.allegro.constraint_profile import cset_catalog
from plaineda.native.allegro.contacts import numeric, related
from plaineda.native.allegro.observation import Foreign, NativeValue, Observation
from plaineda.native.allegro.skill import literal, string

# Observed defaults of the attested 25.1 S010 fresh symbol profile. Presence of
# an explicit equal-to-default request is carried separately, never inferred.
DEFAULT_MODES = {
    "Minimum_Line_Width": "on",
    "Maximum_Line_Width": "on",
    **{
        name: "off"
        for name in (
            "Relative_Propagation_Delay",
            "Propagation_Delay",
            "Maximum_Via_Count",
            "Match_Via_Count",
            "Maximum_Via_Stub_Length",
            "Maximum_Layer_Transition_Count",
            "Maximum_Stub_Length",
            "Parallelism",
            "Impedance",
            "Maximum_Crosstalk",
            "Maximum_Peak_Crosstalk",
            "Maximum_Exposed_Length",
            "Total_Etch_Length",
            "Differential_Pair_Primary_Gap",
            "LayerSet_group",
            "Impedance_Fanout_Max_Length",
            "Max_Ignored_Reference_Path_Deviation_Length",
            "Maximum_RSS_Fiber_Weave_Length",
        )
    },
}
GENERIC_FAMILIES = {
    "Physical": ("physical", "axlCNSSetPhysical", "axlCNSPhysicalModeSet"),
    "Spacing": ("spacing", "axlCNSSetSpacing", "axlCNSSpacingModeSet"),
    "SameNet": ("sameNet", "axlCNSSetSameNet", "axlCNSSameNetModeSet"),
}
CSET_FAMILIES = {
    "physical": "Physical",
    "spacing": "Spacing",
    "same_net": "SameNet",
}
DEFAULT_UNITS = Units("mm", 4)
FOOTPRINT_CSET_CONTEXT = "footprint_dra_25.1_s010"
ASSIGNMENT_PROPERTIES = {
    "Electrical": "ELECTRICAL_CONSTRAINT_SET",
    "Physical": "PHYSICAL_CONSTRAINT_SET",
    "Spacing": "SPACING_CONSTRAINT_SET",
    "SameNet": "SAME_NET_SPACING_CONSTRAINT_SET",
}


@lru_cache(maxsize=1)
def profile() -> Table:
    document = load(Path(__file__).parent / "profiles/constraints-25.1-s010.toml")
    if (
        document.get("schema") != "plaineda/allegro-constraint-defaults/1"
        or document.get("profile") != "25.1-2025-s010"
        or document.get("unit") != "mm"
    ):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE", "Unknown constraint profile defaults."
        )
    return document


def default_values(family: str, layer: str, units: Units) -> dict[str, Scalar]:
    owner = next(
        (
            table(row)
            for row in sequence(profile().require("families"))
            if table(row).get("family") == family
        ),
        None,
    )
    if owner is None:
        raise PlainEDAError("NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE", "Unknown constraint family.")
    top_only = {text(name) for name in sequence(owner.require("top_only"))}
    result: dict[str, Scalar] = {}
    for raw in sequence(owner.require("values")):
        row = table(raw)
        name = text(row.require("name"))
        value = row.require("value")
        if name in top_only and layer != "TOP":
            continue
        if isinstance(value, int | Decimal) and not isinstance(value, bool):
            from decimal import ROUND_HALF_EVEN, Inexact, Rounded

            with localcontext() as ctx:
                ctx.prec = 100
                ctx.rounding = ROUND_HALF_EVEN
                ctx.traps[Inexact] = False
                ctx.traps[Rounded] = False
                value = Units("mm", 4).convert(Decimal(value), units).quantize(units.quantum)
        if isinstance(value, Table | tuple):
            raise PlainEDAError("INVALID_NATIVE_CONSTRAINT_PROFILE", "Invalid profile coefficient.")
        result[name] = value
    return result


def generic_modes() -> dict[tuple[str, str], Scalar]:
    result: dict[tuple[str, str], Scalar] = {}
    for raw in sequence(profile().require("modes")):
        row = table(raw)
        value = row.require("value")
        if isinstance(value, Table | tuple):
            raise PlainEDAError("INVALID_NATIVE_CONSTRAINT_PROFILE", "Invalid mode default.")
        result[(text(row.require("family")), text(row.require("name")))] = value
    return result


@dataclass(frozen=True)
class Decoded:
    state: Constraints
    locators: tuple[tuple[EntityId, str], ...] = ()


def _normalized_csets(
    state: Constraints,
    units: Units,
    layers: tuple[str, ...],
    eligible_layers: tuple[str, ...],
) -> tuple[NormalizedCSet, ...]:
    ordered = tuple(dict.fromkeys(layers))
    if len(ordered) != len(layers):
        raise PlainEDAError("DUPLICATE_STACKUP_LAYER", "Stackup layer names must be unique.")
    eligible = set(eligible_layers)
    order = {name: index for index, name in enumerate(ordered)}
    if not eligible <= set(ordered):
        raise PlainEDAError(
            "INVALID_CONSTRAINT_PROFILE", "Eligible layers are outside the stackup."
        )
    catalog = cset_catalog()
    normalized: list[NormalizedCSet] = []
    for index, cset in enumerate(state.csets):
        if cset.family == "electrical":
            if cset.locked:
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "Electrical CSet locks are not characterized for this Allegro slice.",
                    f"csets[{index}].locked",
                )
            if cset.rules or cset.layers:
                location = f"csets[{index}].layers" if cset.layers else f"csets[{index}].rules"
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "Only an empty Electrical CSet is characterized for this Allegro slice.",
                    location,
                )
            continue
        if cset.family not in CSET_FAMILIES:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "This Allegro slice supports Physical, Spacing, and SameNet CSet values only.",
                f"csets[{index}].family",
            )
        selected = normalize_cset(
            cset,
            catalog,
            layers=ordered,
            eligible_layers=eligible,
            layer_order=order,
            cset_index=index,
        )
        selected_rules = (
            *selected.global_rules,
            *selected.common_rules,
            *(rule for _, rules in selected.layer_rules for rule in rules),
        )
        for rule in selected_rules:
            if cset.family == "physical" and rule.name == "vias" and isinstance(rule.value, tuple):
                for member_index, member in enumerate(rule.value):
                    if ":" in member:
                        raise PlainEDAError(
                            "NATIVE_CAPABILITY_UNAVAILABLE",
                            f"Physical Via List member {member!r} contains Allegro's ':' "
                            "delimiter; the DRA would interpret it as multiple padstack names.",
                            f"csets[{index}].rules.vias[{member_index}]",
                            "Use a padstack name without ':' for this DRA route; the authored "
                            "list is left unchanged.",
                        )
            if (
                cset.family == "physical"
                and rule.name == "vias"
                and isinstance(rule.value, tuple)
                and len(rule.value) != len(set(rule.value))
            ):
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "Allegro 25.1 S010 removes repeated identical Physical Via List entries; "
                    "this authored list cannot be round-tripped.",
                    f"csets[{index}].vias",
                    "Remove repeated padstack names from the authored CSet; "
                    "the source is left unchanged.",
                )
            _validate_grid_value(catalog.find(cset.family, rule.name), rule.value, units, index)
        normalized.append(selected)
    return tuple(normalized)


def _validate_grid_value(
    spec: ConstraintRuleSpec, value: Scalar | tuple[str, ...], units: Units, index: int
) -> None:
    if spec.value_type is not RuleType.LENGTH:
        return
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise PlainEDAError("INVALID_RULE_TYPE", "A length rule needs an exact number.", spec.name)
    with localcontext() as context:
        context.prec = 160
        if Decimal(value) % units.quantum:
            raise PlainEDAError(
                "VALUE_OFF_GRID",
                "Constraint value is not representable at the design accuracy.",
                f"csets[{index}].{spec.name}={value} {units.name}",
                "Change the authored value or extract at a grid that represents it.",
            )


def _native_rule_value(name: str, value: Scalar | tuple[str, ...]) -> Scalar:
    if name == "vias":
        if not isinstance(value, tuple):
            raise PlainEDAError("INVALID_RULE_TYPE", "The via rule must be an ordered name list.")
        return "VIA:" + ":".join(value) + ":" if value else ""
    if isinstance(value, tuple):
        raise PlainEDAError(
            "INVALID_RULE_TYPE", "Only the via rule accepts an ordered name list.", name
        )
    return value


def _footprint_via_names(value: Scalar, location: str) -> tuple[str, ...]:
    """Decode the characterized Footprint API representation of a global via list."""
    if value == "":
        return ()
    if not isinstance(value, str) or not value.startswith("VIA:") or not value.endswith(":"):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_UNCLASSIFIED",
            "The native Footprint via list has an unclassified encoding.",
            location,
        )
    names = tuple(value[4:-1].split(":"))
    if not names or any(not name.strip() for name in names):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_UNCLASSIFIED",
            "The native Footprint via list contains an empty member.",
            location,
        )
    return names


def migrate_footprint_generic_readback_to_cset_v1(
    state: Constraints,
    units: Units,
    *,
    layers: tuple[str, ...],
    eligible_layers: tuple[str, ...],
) -> Constraints:
    """Convert extracted legacy generic constraints using the Footprint native profile.

    Allegro reports global rules through their profiled API layer. This adapter
    removes that transport layer marker and decodes the characterized ordered
    ``vias`` token before applying the source model's ordinary CSet validation.
    The generic legacy migration remains unaware of native transport strings.
    """
    if state.source_schema == CONSTRAINTS_SCHEMA:
        return state
    if state.assignments or state.modes:
        return state.to_cset_v1(layers=layers, eligible_layers=eligible_layers)

    source_families = {name.casefold(): source for source, name in CSET_FAMILIES.items()}
    catalog = cset_catalog()
    csets: list[CSet] = []
    for index, definition in enumerate(state.definitions):
        raw_value_keys = {
            (value.layer.casefold(), value.name.casefold()) for value in definition.values
        }
        if len(raw_value_keys) != len(definition.values):
            raise PlainEDAError(
                "NATIVE_CONSTRAINT_UNCLASSIFIED",
                "The extracted Footprint CSet contains duplicate raw rule values.",
                f"sets[{index}].values",
            )
        family = source_families.get(definition.family.casefold())
        if family is None:
            raise PlainEDAError(
                "NATIVE_CONSTRAINT_UNCLASSIFIED",
                "The extracted Footprint CSet family is outside "
                "the supported generic readback slice.",
                f"sets[{index}].family",
            )
        common_rules: list[ConstraintRule] = []
        layer_rules: dict[str, list[ConstraintRule]] = {}
        for value in definition.values:
            spec = catalog.find(family, value.name)
            location = f"sets[{index}].values.{value.name}"
            rule_value: Scalar | tuple[str, ...] = value.value
            if spec.scope is RuleScope.GLOBAL_CSET:
                if FOOTPRINT_CSET_CONTEXT not in spec.verified_contexts:
                    raise PlainEDAError(
                        "NATIVE_CONSTRAINT_UNCLASSIFIED",
                        "The global rule lacks a verified Footprint API route.",
                        value.name,
                    )
                if value.layer != spec.api_layer:
                    raise PlainEDAError(
                        "NATIVE_CONSTRAINT_UNCLASSIFIED",
                        "The global rule was not observed on its profiled API layer.",
                        f"{location}.layer={value.layer}",
                    )
                if spec.value_type is RuleType.ORDERED_PADSTACK_LIST:
                    if (
                        value.name != "vias"
                        or spec.special_values_status != "characterized"
                        or "empty_ordered_list" not in spec.special_values
                    ):
                        raise PlainEDAError(
                            "NATIVE_CONSTRAINT_UNCLASSIFIED",
                            "The global ordered list has no characterized Footprint encoding.",
                            value.name,
                        )
                    rule_value = _footprint_via_names(rule_value, location)
                common_rules.append(ConstraintRule(value.name, rule_value))
                continue

            rule = ConstraintRule(value.name, rule_value)
            if value.layer:
                layer_rules.setdefault(value.layer, []).append(rule)
            else:
                common_rules.append(rule)
        csets.append(
            CSet(
                definition.name,
                family,
                tuple(common_rules),
                tuple(
                    CSetLayerGroup((layer,), tuple(rules)) for layer, rules in layer_rules.items()
                ),
                definition.locked,
            )
        )

    candidate = Constraints(
        csets=tuple(csets),
        source_schema=CONSTRAINTS_SCHEMA,
    )
    normalized = _normalized_csets(candidate, units, layers, eligible_layers)
    return Constraints(
        csets=tuple(item.source for item in normalized),
        source_schema=CONSTRAINTS_SCHEMA,
    )


def clear_via_list_plan(cset_name: str, spec: ConstraintRuleSpec) -> tuple[str, ...]:
    """Delete the authored members and verify the exact native empty value."""
    cset = string(cset_name)
    return (
        f"(foreach pedaViaName ({spec.member_list_api} {cset})",
        f"(unless ({spec.member_delete_api} {cset} pedaViaName) "
        '(error "CONSTRAINT_VIA_DELETE_FAILED")))',
        f"(unless (equal ({spec.query_api} {cset} "
        f'{string(spec.api_layer)} \'{spec.native_name}) "") '
        '(error "CONSTRAINT_VIA_CLEAR_FAILED"))',
    )


def _generic_cset_plan(
    state: Constraints,
    units: Units,
    layers: tuple[str, ...],
    eligible_layers: tuple[str, ...],
) -> tuple[str, ...]:
    normalized = _normalized_csets(state, units, layers, eligible_layers)
    catalog = cset_catalog()
    result: list[str] = []
    for cset in state.csets:
        if cset.family == "electrical":
            result.extend(
                (
                    f"(setq pedaConstraint (axlCNSEcsetCreate {string(cset.name)}))",
                    '(unless pedaConstraint (error "CONSTRAINT_CREATE_FAILED"))',
                )
            )
    for value in normalized:
        family = CSET_FAMILIES[value.source.family]
        native_family = GENERIC_FAMILIES[family][0]
        if value.source.name != "DEFAULT":
            result.append(
                f"(unless (axlCNSCreate '{native_family} {string(value.source.name)} nil) "
                '(error "CONSTRAINT_CREATE_FAILED"))'
            )
    for normalized_cset in normalized:
        family = CSET_FAMILIES[normalized_cset.source.family]
        native_family, _, _ = GENERIC_FAMILIES[family]
        cset_name = string(normalized_cset.source.name)
        for rule in normalized_cset.global_rules:
            spec = catalog.find(normalized_cset.source.family, rule.name)
            value = _native_rule_value(rule.name, rule.value)
            if spec.empty_list_strategy == "delete_members_then_verify" and value == "":
                result.extend(clear_via_list_plan(normalized_cset.source.name, spec))
            else:
                result.append(
                    f"(unless ({spec.setter_api} {cset_name} "
                    f'"{spec.api_layer}" \'{spec.native_name} '
                    f'{literal(value)}) (error "CONSTRAINT_VALUE_FAILED"))'
                )
        for layer in layers:
            for rule in normalized_cset.values_for(layer):
                spec = catalog.find(normalized_cset.source.family, rule.name)
                result.append(
                    f"(unless ({spec.setter_api} {cset_name} {string(layer)} "
                    f"'{spec.native_name} "
                    f"{literal(_native_rule_value(rule.name, rule.value))}) "
                    '(error "CONSTRAINT_VALUE_FAILED"))'
                )
        if normalized_cset.source.locked:
            result.append(
                f"(unless (axlCNSCsetLock '{native_family} {cset_name} t) "
                '(error "CONSTRAINT_LOCK_FAILED"))'
            )
    return tuple(result)


def plan(
    state: Constraints,
    *,
    units: Units = DEFAULT_UNITS,
    layers: tuple[str, ...] = ("TOP", "BOTTOM"),
    eligible_layers: tuple[str, ...] = ("TOP", "BOTTOM"),
) -> tuple[str, ...]:
    if state.source_schema == "plaineda/constraints/1":
        return _generic_cset_plan(state, units, layers, eligible_layers)
    if any(
        item.family not in {"Electrical", *GENERIC_FAMILIES}
        for item in state.definitions + state.modes
    ):
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "This constraint family needs its authored inheritance reader.",
        )
    result: list[str] = []
    # Physical/Spacing/SameNet creation copies DEFAULT as an independent table
    # snapshot. Create all named definitions before changing authored DEFAULT.
    for definition in state.definitions:
        if definition.family in GENERIC_FAMILIES and definition.name != "DEFAULT":
            family = GENERIC_FAMILIES[definition.family][0]
            result.append(
                f"(unless (axlCNSCreate '{family} {string(definition.name)} nil) "
                '(error "CONSTRAINT_CREATE_FAILED"))'
            )
    for definition in state.definitions:
        if definition.family in GENERIC_FAMILIES:
            family, setter, _ = GENERIC_FAMILIES[definition.family]
            for value in definition.values:
                if not value.layer or value.name not in default_values(
                    definition.family, value.layer, Units("mm", 4)
                ):
                    raise PlainEDAError(
                        "NATIVE_CAPABILITY_UNAVAILABLE",
                        "Generic constraints need a known explicit layer and constraint key.",
                        value.name,
                    )
                if definition.family == "Physical" and value.name == "vias" and value.value == "":
                    # The public setter rejects an empty colon-separated list.
                    # Delete its current members through the dedicated API and
                    # require exact readback, including an already-empty list.
                    name = string(definition.name)
                    result.extend(
                        (
                            f"(foreach pedaViaName (axlCnsGetViaList {name}) "
                            f"(unless (axlCnsDeleteVia {name} pedaViaName) "
                            '(error "CONSTRAINT_VIA_DELETE_FAILED")))',
                            f"(unless (equal (axlCNSGetPhysical {name} "
                            f'{string(value.layer)} \'vias) "") '
                            '(error "CONSTRAINT_VIA_CLEAR_FAILED"))',
                        )
                    )
                    continue
                result.append(
                    f"(unless ({setter} {string(definition.name)} {string(value.layer)} "
                    f"'{value.name} {literal(value.value)}) "
                    '(error "CONSTRAINT_VALUE_FAILED"))'
                )
            if definition.locked:
                result.append(
                    f"(unless (axlCNSCsetLock '{family} {string(definition.name)} t) "
                    '(error "CONSTRAINT_LOCK_FAILED"))'
                )
            continue
        if any(value.layer for value in definition.values):
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "Electrical CSet values are not generic layer controls.",
            )
        result.extend(
            (
                f"(setq pedaConstraint (axlCNSEcsetCreate {string(definition.name)}))",
                '(unless pedaConstraint (error "CONSTRAINT_CREATE_FAILED"))',
            )
        )
        result.append(f"(setarray pedaEntities {string(definition.id.value)} pedaConstraint)")
        for value in definition.values:
            result.append(
                f"(unless (axlCNSEcsetValueSet pedaConstraint {string(value.name)} "
                f'{literal(value.value)}) (error "CONSTRAINT_VALUE_FAILED"))'
            )
        if definition.locked:
            result.append(
                f"(unless (axlCNSCsetLock 'electrical {string(definition.name)} t) "
                '(error "CONSTRAINT_LOCK_FAILED"))'
            )
    for mode in state.modes:
        if mode.family in GENERIC_FAMILIES:
            if (mode.family, mode.name) not in generic_modes() or mode.value not in {
                "on",
                "off",
                "batch",
            }:
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE", "Unknown generic constraint mode.", mode.name
                )
            setter = GENERIC_FAMILIES[mode.family][2]
            result.append(
                f"(unless ({setter} {string(mode.name)} {literal(mode.value)}) "
                '(error "CONSTRAINT_MODE_FAILED"))'
            )
            continue
        if mode.name not in DEFAULT_MODES or mode.value not in {"on", "off", "batch"}:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE", "Uncharacterized Electrical mode.", mode.name
            )
        result.append(
            f"(unless (axlCNSEcsetModeSet {string(mode.name)} {literal(mode.value)}) "
            '(error "CONSTRAINT_MODE_FAILED"))'
        )
    return tuple(result)


def assignments_plan(state: Constraints) -> tuple[str, ...]:
    if state.source_schema == "plaineda/constraints/1":
        return ()
    definitions = {definition.id: definition for definition in state.definitions}
    result: list[str] = []
    for assignment in state.assignments:
        definition = definitions[assignment.definition]
        property_name = ASSIGNMENT_PROPERTIES.get(definition.family)
        if property_name is None:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE", "Unknown constraint assignment family."
            )
        target = (
            "nil"
            if assignment.target == "design"
            else f"(arrayref pedaEntities {string(assignment.target)})"
        )
        result.append(
            f"(unless (axlDBAddProp (list {target}) "
            f"(list (list {string(property_name)} {string(definition.name)}))) "
            '(error "CONSTRAINT_ASSIGNMENT_FAILED"))'
        )
    return tuple(result)


def read_generic(
    observed: Observation, units: Units
) -> tuple[tuple[Definition, ...], tuple[Mode, ...]]:
    inventory = dict(observed.inventory)
    raw = inventory.get("generic_constraints")
    if raw is None:
        return (), ()
    if (
        not isinstance(raw, tuple)
        or len(raw) != 3
        or inventory.get("generic_cset_names") is not None
    ):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_UNCLASSIFIED",
            "Generic constraint inventory is incomplete or contains an unmodeled domain.",
        )
    catalog_sets: set[tuple[str, str]] = set()
    presence: set[tuple[str, str, str, str]] = set()
    consumed: set[tuple[str, str, str, str]] = set()
    definitions: list[Definition] = []
    seen: set[tuple[str, str]] = set()
    seen_families: set[str] = set()
    for family_row in raw:
        if (
            not isinstance(family_row, tuple)
            or len(family_row) != 2
            or not isinstance(family_row[0], str)
            or not isinstance(family_row[1], tuple)
        ):
            raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Invalid generic family record.")
        family = next(
            (name for name, entry in GENERIC_FAMILIES.items() if entry[0] == family_row[0]), ""
        )
        if not family or family in seen_families:
            raise PlainEDAError(
                "INVALID_NATIVE_CONSTRAINT", "Duplicated or unknown generic family."
            )
        seen_families.add(family)
        for cset in family_row[1]:
            if (
                not isinstance(cset, tuple)
                or len(cset) != 3
                or not isinstance(cset[0], str)
                or cset[1] not in (True, None)
                or not isinstance(cset[2], tuple)
            ):
                raise PlainEDAError(
                    "INVALID_NATIVE_CONSTRAINT", "Invalid generic definition record."
                )
            name, locked, layers = cset
            assert isinstance(name, str) and isinstance(layers, tuple)
            if (family, name) in seen:
                raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Duplicate generic definition.")
            seen.add((family, name))
            values: list[Value] = []
            layer_names: set[str] = set()
            for scope in layers:
                if (
                    not isinstance(scope, tuple)
                    or len(scope) != 2
                    or not isinstance(scope[0], str)
                    or not isinstance(scope[1], tuple)
                    or scope[0] in layer_names
                ):
                    raise PlainEDAError(
                        "INVALID_NATIVE_CONSTRAINT", "Invalid generic layer record."
                    )
                layer, rows = scope
                assert isinstance(layer, str) and isinstance(rows, tuple)
                layer_names.add(layer)
                expected = default_values(family, layer, units)
                observed_keys: set[str] = set()
                for row in rows:
                    if (
                        not isinstance(row, tuple)
                        or len(row) != 2
                        or not isinstance(row[0], str)
                        or row[0] in observed_keys
                        or row[0] not in expected
                    ):
                        raise PlainEDAError(
                            "NATIVE_CONSTRAINT_UNCLASSIFIED",
                            "Unknown or duplicated generic constraint key.",
                        )
                    key, value = row
                    assert isinstance(key, str)
                    observed_keys.add(key)
                    if value is None and isinstance(expected[key], bool):
                        value = False
                    elif (
                        isinstance(value, int | Decimal)
                        and not isinstance(value, bool)
                        and isinstance(expected[key], Decimal)
                    ):
                        value = numeric(value, units)
                    if not isinstance(value, str | int | Decimal | bool) or type(value) is not type(
                        expected[key]
                    ):
                        raise PlainEDAError(
                            "NATIVE_CONSTRAINT_UNCLASSIFIED",
                            "Unknown generic constraint value type.",
                            key,
                        )
                    witness = (family, name, layer, key)
                    if value != expected[key] or witness in presence:
                        values.append(Value(key, value, layer))
                    if witness in presence:
                        consumed.add(witness)
                if observed_keys != set(expected):
                    raise PlainEDAError(
                        "NATIVE_CONSTRAINT_UNCLASSIFIED", "Incomplete generic constraint key set."
                    )
            if values or locked is True or name != "DEFAULT" or (family, name) in catalog_sets:
                definitions.append(
                    Definition(
                        EntityId("constraint:" + family.lower() + ":" + name),
                        family,
                        name,
                        tuple(values),
                        locked is True,
                    )
                )
    if consumed != presence or not catalog_sets <= seen:
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_PRESENCE_MISMATCH",
            "Generic presence or identity witnesses have missing native targets.",
        )
    modes: list[Mode] = []
    raw_modes = inventory.get("generic_constraint_modes")
    if not isinstance(raw_modes, tuple):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_INVENTORY_MISSING", "Generic mode inventory is incomplete."
        )
    defaults = generic_modes()
    explicit_modes: set[tuple[str, str]] = set()
    seen_modes: set[tuple[str, str]] = set()
    for owner in raw_modes:
        if (
            not isinstance(owner, tuple)
            or len(owner) != 2
            or not isinstance(owner[0], str)
            or not isinstance(owner[1], tuple)
        ):
            raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Invalid generic mode family.")
        family, rows = owner
        assert isinstance(family, str) and isinstance(rows, tuple)
        for row in rows:
            if (
                not isinstance(row, tuple)
                or len(row) != 2
                or not isinstance(row[0], str)
                or row[1] not in {"on", "off", "batch"}
            ):
                raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Invalid generic mode.")
            key = family, row[0]
            if key not in defaults or key in seen_modes:
                raise PlainEDAError(
                    "NATIVE_CONSTRAINT_UNCLASSIFIED", "Unknown or repeated generic mode."
                )
            seen_modes.add(key)
            value = row[1]
            assert isinstance(value, str)
            if value != defaults[key] or key in explicit_modes:
                modes.append(Mode(family, row[0], value))
    if seen_modes != set(defaults):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_UNCLASSIFIED", "Generic mode set differs from the profile."
        )
    return tuple(definitions), tuple(modes)


def read_electrical_modes(observed: Observation) -> tuple[Mode, ...]:
    """Decode the design-wide Electrical check modes from their native owner."""
    inventory = dict(observed.inventory)
    raw_modes = inventory.get("electrical_constraint_modes")
    if raw_modes is None:
        return ()
    modes: list[Mode] = []
    explicit: set[tuple[str, str]] = set()
    seen: set[str] = set()
    for row in raw_modes if isinstance(raw_modes, tuple) else ():
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or not isinstance(row[0], str)
            or row[0] in seen
        ):
            raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Invalid mode record.")
        name, value = row
        assert isinstance(name, str)
        if (
            name not in DEFAULT_MODES
            or not isinstance(value, str)
            or value not in {"on", "off", "batch"}
        ):
            raise PlainEDAError("NATIVE_CONSTRAINT_UNCLASSIFIED", "Unknown Electrical mode.", name)
        seen.add(name)
        if value != DEFAULT_MODES[name] or ("Electrical", name) in explicit:
            modes.append(Mode("Electrical", name, value))
    if seen != set(DEFAULT_MODES):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_UNCLASSIFIED", "Electrical mode set differs from the profile."
        )
    return tuple(sorted(modes, key=lambda item: item.name))


def read(
    observed: Observation,
    units: Units,
    owner_locators: tuple[tuple[EntityId, str], ...] = (),
    *,
    net_class_owner_locators: tuple[str, ...] = (),
) -> Decoded:
    inventory = dict(observed.inventory)
    records = inventory.get("electrical_constraints")
    owners = related(observed.object(observed.root).attributes.get("ecsets"), observed)
    if records is None and not owners:
        records = ()
    if not isinstance(records, tuple) or len(records) != len(owners):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_INVENTORY_MISSING", "Electrical CSet inventory is incomplete."
        )
    definitions: list[Definition] = []
    locators: list[tuple[EntityId, str]] = []
    names: set[str] = set()
    for record in records:
        if not isinstance(record, tuple) or len(record) != 4 or not isinstance(record[0], Foreign):
            raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Invalid Electrical CSet record.")
        locator, name, locked, raw_values = record
        assert isinstance(locator, Foreign)
        if not isinstance(name, str) or name.casefold() in names or locked not in (True, None):
            raise PlainEDAError(
                "INVALID_NATIVE_CONSTRAINT", "Invalid Electrical CSet identity or lock."
            )
        native = observed.object(locator.representation)
        if native not in owners or native.attributes.get("name") != name:
            raise PlainEDAError(
                "NATIVE_CONSTRAINT_OWNER_MISMATCH", "Electrical CSet owner differs."
            )
        # CSet names are the native key. Keep their old private IDs out of
        # canonical source while preserving the legacy reader's value data.
        identity = EntityId("constraint:" + name)
        values: list[Value] = []
        for row in raw_values if isinstance(raw_values, tuple) else ():
            if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
                raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Invalid Electrical CSet value.")
            value: NativeValue = row[1]
            if isinstance(value, int | Decimal) and not isinstance(value, bool):
                try:
                    spec = cset_catalog().find("electrical", row[0])
                except PlainEDAError:
                    spec = None
                if spec is not None and spec.value_type is RuleType.LENGTH:
                    value = numeric(value, units)
            if not isinstance(value, str | int | Decimal | bool):
                raise PlainEDAError(
                    "NATIVE_CONSTRAINT_UNCLASSIFIED", "Non-scalar constraint state.", row[0]
                )
            values.append(Value(row[0], value))
        if raw_values is not None and not isinstance(raw_values, tuple):
            raise PlainEDAError("INVALID_NATIVE_CONSTRAINT", "Invalid constraint value membership.")
        definitions.append(
            Definition(
                identity,
                "Electrical",
                name,
                tuple(sorted(values, key=lambda item: item.name)),
                locked is True,
            )
        )
        locators.append((identity, locator.representation))
        names.add(name.casefold())
    modes = list(read_electrical_modes(observed))
    definitions.sort(key=lambda item: item.name)
    generic_definitions, generic_mode_values = read_generic(observed, units)
    all_definitions = [*definitions, *generic_definitions]
    owners = {locator: identity for identity, locator in owner_locators}
    if observed.root in owners and owners[observed.root] != EntityId("design"):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_OWNER_MISMATCH",
            "The observed design root conflicts with another typed constraint owner.",
        )
    # The root design is a semantic owner for its own generic CSet assignments.
    # Its observed locator is ephemeral and never escapes into canonical source.
    owners[observed.root] = EntityId("design")
    assignments: list[Assignment] = []
    net_class_owners = frozenset(net_class_owner_locators)
    for item in observed.objects:
        if item.properties is not None and not isinstance(item.properties, tuple):
            raise PlainEDAError(
                "INVALID_NATIVE_CONSTRAINT", "Constraint properties must be associations."
            )
        for row in item.properties or ():
            if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
                raise PlainEDAError(
                    "INVALID_NATIVE_CONSTRAINT", "Invalid constraint property record."
                )
            family = next(
                (
                    family
                    for family, name in ASSIGNMENT_PROPERTIES.items()
                    if name == row[0].upper()
                ),
                "",
            )
            if not family:
                continue
            # Board NetClass CSet links are read by the typed NetClass reader.
            # They are not generic design- or Net-owned assignments.
            if item.locator in net_class_owners:
                continue
            is_design_owner = (
                item.locator == observed.root
                and item.attributes.get("objType") == "design"
                and owners.get(item.locator) == EntityId("design")
            )
            is_typed_net_owner = (
                item.attributes.get("objType") == "net"
                and item.locator in owners
                and owners[item.locator].value != "design"
            )
            if not (is_design_owner or is_typed_net_owner) or not isinstance(row[1], str):
                raise PlainEDAError(
                    "NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED",
                    "A CSet assignment needs a design owner or a typed logical net owner.",
                )
            name = row[1]
            definition = next(
                (
                    definition
                    for definition in all_definitions
                    if definition.family == family and definition.name == name
                ),
                None,
            )
            if definition is None and name == "DEFAULT" and family in GENERIC_FAMILIES:
                definition = Definition(
                    EntityId("constraint:" + family.lower() + ":DEFAULT"), family, "DEFAULT"
                )
                all_definitions.append(definition)
            if definition is None:
                raise PlainEDAError(
                    "NATIVE_CONSTRAINT_REFERENCE_MISSING", "Assigned native CSet is absent.", name
                )
            assignments.append(Assignment(owners[item.locator].value, definition.id))
    return Decoded(
        Constraints(tuple(all_definitions), tuple(assignments), (*modes, *generic_mode_values)),
        tuple(locators),
    )


def _generic_signature(
    definitions: tuple[Definition, ...], units: Units
) -> tuple[tuple[object, ...], ...]:
    """Compare the native CSet values that can be observed after reopen.

    Allegro's inventory reports effective per-layer values. It does not expose
    whether a value equal to its native default was explicitly authored, so
    that distinction cannot be required by a source-to-native verifier.
    """
    result: list[tuple[object, ...]] = []
    for definition in definitions:
        if definition.family not in GENERIC_FAMILIES:
            continue
        values: list[tuple[str, str, Scalar]] = []
        for value in definition.values:
            baseline = default_values(definition.family, value.layer, units)
            if value.name not in baseline:
                raise PlainEDAError(
                    "NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE",
                    "Observed CSet rule has no native baseline.",
                    value.name,
                )
            if value.value != baseline[value.name]:
                values.append((value.layer, value.name, value.value))
        if values or definition.locked or definition.name != "DEFAULT":
            result.append(
                (
                    definition.family,
                    definition.name,
                    definition.locked,
                    tuple(sorted(values, key=lambda item: (item[0], item[1]))),
                )
            )
    return tuple(sorted(result))


def _cset_signature(
    state: Constraints,
    units: Units,
    layers: tuple[str, ...],
    eligible_layers: tuple[str, ...],
) -> tuple[tuple[object, ...], ...]:
    normalized = _normalized_csets(state, units, layers, eligible_layers)
    result: list[tuple[object, ...]] = []
    for value in normalized:
        family = CSET_FAMILIES[value.source.family]
        values: list[tuple[str, str, Scalar]] = []
        for rule in value.global_rules:
            native_value = _native_rule_value(rule.name, rule.value)
            baseline = default_values(family, "TOP", units)
            if rule.name not in baseline:
                raise PlainEDAError(
                    "NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE", "CSet rule has no native baseline."
                )
            if native_value != baseline[rule.name]:
                values.append(("TOP", rule.name, native_value))
        for layer in layers:
            baseline = default_values(family, layer, units)
            for rule in value.values_for(layer):
                native_value = _native_rule_value(rule.name, rule.value)
                if rule.name not in baseline:
                    raise PlainEDAError(
                        "NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE",
                        "CSet layer rule has no native baseline.",
                        rule.name,
                    )
                if native_value != baseline[rule.name]:
                    values.append((layer, rule.name, native_value))
        if values or value.source.locked or value.source.name != "DEFAULT":
            result.append(
                (
                    family,
                    value.source.name,
                    value.source.locked,
                    tuple(sorted(values, key=lambda item: (item[0], item[1]))),
                )
            )
    return tuple(sorted(result))


def cset_signature(
    state: Constraints,
    units: Units,
    *,
    layers: tuple[str, ...],
    eligible_layers: tuple[str, ...],
) -> tuple[tuple[object, ...], ...]:
    """Expose the profile-canonical semantic signature to other native domains."""
    if state.source_schema != CONSTRAINTS_SCHEMA:
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_SCHEMA_MISMATCH", "Expected the shared CSet v1 schema."
        )
    return _cset_signature(state, units, layers, eligible_layers)


def verify(
    state: Constraints,
    observed: Observation,
    units: Units,
    locators: tuple[tuple[EntityId, str], ...] = (),
    *,
    layers: tuple[str, ...] = ("TOP", "BOTTOM"),
    eligible_layers: tuple[str, ...] = ("TOP", "BOTTOM"),
) -> tuple[tuple[EntityId, str], ...]:
    actual = read(observed, units, locators)
    if state.source_schema == CONSTRAINTS_SCHEMA:
        electrical = tuple(item for item in actual.state.definitions if item.family == "Electrical")
        expected_electrical = tuple(
            sorted(cset.name for cset in state.csets if cset.family == "electrical")
        )
        actual_electrical = tuple(sorted(item.name for item in electrical))
        if (
            actual.state.assignments
            or actual.state.modes
            or any(
                item.family not in GENERIC_FAMILIES and item.family != "Electrical"
                for item in actual.state.definitions
            )
            or any(item.values or item.locked for item in electrical)
            or actual_electrical != expected_electrical
        ):
            raise PlainEDAError(
                "NATIVE_CONSTRAINT_MISMATCH",
                "Reopened native constraints contain state outside the authored CSet v1 slice.",
            )
        if _generic_signature(actual.state.definitions, units) != _cset_signature(
            state, units, layers, eligible_layers
        ):
            raise PlainEDAError(
                "NATIVE_CONSTRAINT_MISMATCH", "Reopened CSet v1 state differs from its source."
            )
        return actual.locators
    expected = Constraints(
        tuple(sorted(state.definitions, key=lambda item: item.name)),
        state.assignments,
        tuple(sorted(state.modes, key=lambda item: item.name)),
    )

    def semantic_signature(value: Constraints) -> tuple[object, ...]:
        definitions = {item.id: (item.family, item.name) for item in value.definitions}
        return (
            tuple(
                sorted(
                    (
                        item.family,
                        item.name,
                        item.locked,
                        tuple(
                            sorted((entry.layer, entry.name, entry.value) for entry in item.values)
                        ),
                    )
                    for item in value.definitions
                )
            ),
            tuple(
                sorted((item.target, definitions[item.definition]) for item in value.assignments)
            ),
            tuple(sorted((item.family, item.name, item.value) for item in value.modes)),
        )

    if semantic_signature(actual.state) != semantic_signature(expected):
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_MISMATCH", "Reopened authored constraint state differs."
        )
    actual_locator_by_name = {
        (definition.family, definition.name): locator
        for definition in actual.state.definitions
        if definition.family == "Electrical"
        for identity, locator in actual.locators
        if identity == definition.id
    }
    return tuple(
        (definition.id, actual_locator_by_name[(definition.family, definition.name)])
        for definition in expected.definitions
        if definition.family == "Electrical"
    )
