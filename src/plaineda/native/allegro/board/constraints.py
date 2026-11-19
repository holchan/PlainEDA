"""Bounded Board CSet transport through Allegro's design-owned CSet APIs."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal

from plaineda.board import constraints as board_constraints
from plaineda.board import model as m
from plaineda.core.constraints import (
    ConstraintRuleValue,
    CSet,
    CSetLayerGroup,
    RuleScope,
    RuleType,
)
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Scalar
from plaineda.core.values import Units
from plaineda.footprint.constraints import (
    CONSTRAINTS_SCHEMA,
    LEGACY_SCHEMA,
    Constraints,
    cset_catalog,
)
from plaineda.native.allegro import constraints as native
from plaineda.native.allegro.board.connections import read_net_classes
from plaineda.native.allegro.observation import Observation

_SOURCE_FAMILIES = {native_family: source for source, native_family in native.CSET_FAMILIES.items()}
_ELECTRICAL_MODE_CHECKS = frozenset(
    {"Impedance", "Maximum_Via_Count", "Relative_Propagation_Delay"}
)


def plan(board: m.Board, *, allow_physical_via_lists: bool = False) -> tuple[str, ...]:
    board_constraints.require_supported_relations(board)
    if board.constraints.sets:
        raise PlainEDAError(
            "BOARD_UNSUPPORTED_CAPABILITY",
            "Typed Board ConstraintValues do not have a characterized native transport.",
            "constraints.sets",
        )
    result: list[str] = []
    if board.constraints.csets:
        layers, eligible = board_constraints.topology(board)
        state = board_constraints.cset_state(
            board, allow_physical_via_lists=allow_physical_via_lists
        )
        electrical_csets = tuple(cset for cset in state.csets if cset.family == "electrical")
        generic_state = replace(
            state,
            csets=tuple(cset for cset in state.csets if cset.family != "electrical"),
        )
        result.extend(
            native.plan(
                generic_state,
                units=board.units,
                layers=layers,
                eligible_layers=eligible,
            )
        )
        for cset in electrical_csets:
            cset_name = native.string(cset.name)
            result.extend(
                (
                    f"(setq pedaConstraint (axlCNSEcsetCreate {cset_name}))",
                    '(unless pedaConstraint (error "CONSTRAINT_CREATE_FAILED"))',
                )
            )
            for rule in cset.rules:
                result.append(
                    f"(unless (axlCNSEcsetValueSet {cset_name} '{rule.name} "
                    f"{native.literal(rule.value)}) (error \"CONSTRAINT_VALUE_FAILED\"))"
                )
            if cset.locked:
                result.append(
                    f"(unless (axlCNSCsetLock 'electrical {cset_name} t) "
                    '(error "CONSTRAINT_LOCK_FAILED"))'
                )
    if board.constraints.modes:
        modes = _profiled_modes(board.constraints.modes)
        result.extend(native.plan(Constraints(modes=modes, source_schema=LEGACY_SCHEMA)))
    return tuple(result)


def required_mode_apis(modes: tuple[m.ConstraintMode, ...]) -> tuple[str, ...]:
    """Return exactly the Allegro setters emitted for the selected mode families."""
    profiled = _profiled_modes(modes)
    setters = tuple(
        native.GENERIC_FAMILIES[mode.family][2]
        if mode.family in native.GENERIC_FAMILIES
        else "axlCNSEcsetModeSet"
        for mode in profiled
    )
    return tuple(dict.fromkeys(setters))


def _profiled_modes(modes: tuple[m.ConstraintMode, ...]) -> tuple[m.ConstraintMode, ...]:
    known = native.generic_modes()
    for mode in modes:
        if mode.family == "Electrical":
            # Keep Board Electrical modes restricted to named checks in this
            # product profile; Allegro's available checks vary by installation.
            if (
                mode.name not in _ELECTRICAL_MODE_CHECKS
                or mode.name not in native.DEFAULT_MODES
            ):
                raise PlainEDAError(
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                    "Only characterized Electrical Impedance, Maximum_Via_Count, and "
                    "Relative_Propagation_Delay checks are supported.",
                    mode.name,
                )
            if mode.value not in {"on", "off", "batch"}:
                raise PlainEDAError(
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                    "Electrical check modes accept only on, off or batch.",
                    f"{mode.name}={mode.value}",
                )
            continue
        if mode.family not in native.GENERIC_FAMILIES:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "Only Physical, Spacing, SameNet, and documented Electrical Impedance and "
                "Maximum_Via_Count and Relative_Propagation_Delay modes are supported.",
                mode.family,
            )
        if (mode.family, mode.name) not in known:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "The check name is not in the characterized Allegro mode profile.",
                f"{mode.family}.{mode.name}",
            )
        if mode.value not in {"on", "off"}:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "Physical, Spacing and SameNet check modes accept only on or off here.",
                f"{mode.family}.{mode.name}={mode.value}",
            )
    return modes


def _vias(value: Scalar, name: str) -> Scalar | tuple[str, ...]:
    if name != "vias":
        return value
    if not isinstance(value, str):
        raise PlainEDAError("BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via lists must be strings.")
    if value in {"", "VIA:"}:
        return ()
    if not value.startswith("VIA:") or not value.endswith(":"):
        raise PlainEDAError("BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via list syntax is unknown.")
    names = tuple(value[4:-1].split(":"))
    if any(not item for item in names):
        raise PlainEDAError(
            "BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via list has an empty member."
        )
    return names


def read_state(observed: Observation, units: Units, board: m.Board) -> m.BoardConstraints:
    """Decode Board CSet values and per-check modes as separate native owners."""
    definitions, modes = native.read_generic(observed, units)
    modes = (*modes, *native.read_electrical_modes(observed))
    try:
        modes = _profiled_modes(modes)
    except PlainEDAError as exc:
        raise PlainEDAError(
            "BOARD_NATIVE_CONSTRAINT_MODE_UNCLASSIFIED",
            "The observed mode cannot be represented by the characterized Board profile.",
            exc.diagnostic.location,
        ) from exc
    owner_locators: list[tuple[m.EntityId, str]] = []
    for item in observed.objects:
        attributes = dict(item.attributes.entries)
        name = attributes.get("name")
        if attributes.get("objType") == "net" and isinstance(name, str) and name:
            owner_locators.append((m.EntityId(f"net:{name}"), item.locator))
    root_attributes = dict(observed.object(observed.root).attributes.entries)
    inventory = dict(observed.inventory)
    net_class_owner_locators: tuple[str, ...] = ()
    if "ecsets" in root_attributes or "electrical_constraints" in inventory:
        # NetClass CSet links live on native group owners and are decoded by the
        # typed NetClass reader, not by the design/Net assignment reader below.
        net_classes, _memberships = read_net_classes(observed)
        net_class_names = {net_class.name for net_class in net_classes}
        net_class_owner_locators = tuple(
            item.locator
            for item in observed.objects
            if dict(item.attributes.entries).get("name") in net_class_names
            and dict(item.attributes.entries).get("objType") in {"group", "netclass"}
            and "groupMembers" in dict(item.attributes.entries)
        )
    electrical = (
        native.read(
            observed,
            units,
            tuple(owner_locators),
            net_class_owner_locators=net_class_owner_locators,
        ).state.definitions
        if "ecsets" in root_attributes or "electrical_constraints" in inventory
        else ()
    )
    layers, eligible = board_constraints.topology(board)
    allowed_layers = set(layers)
    catalog = cset_catalog()
    electrical_csets: list[CSet] = []
    for definition in electrical:
        if definition.family != "Electrical":
            continue
        rules: list[ConstraintRuleValue] = []
        for value in definition.values:
            try:
                spec = catalog.find("electrical", value.name)
            except PlainEDAError as exc:
                raise PlainEDAError(
                    "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                    "This Electrical CSet value has no characterized typed Board route.",
                    f"{definition.name}.{value.name}",
                ) from exc
            if value.layer or spec.scope is not RuleScope.GLOBAL_CSET:
                raise PlainEDAError(
                    "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                    "Electrical CSet values must use a characterized CSet-wide owner.",
                    f"{definition.name}.{value.name}",
                )
            electrical_value: Scalar = value.value
            if spec.value_type is RuleType.INTEGER:
                if (
                    isinstance(electrical_value, Decimal)
                    and electrical_value == electrical_value.to_integral_value()
                ):
                    electrical_value = int(electrical_value)
                if type(electrical_value) is not int or electrical_value < 0:
                    raise PlainEDAError(
                        "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                        "Native Maximum_Via_Count must be an exact non-negative integer.",
                        f"{definition.name}.{value.name}={electrical_value}",
                    )
            else:
                raise PlainEDAError(
                    "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                    "This Electrical CSet value has no characterized typed Board route.",
                    f"{definition.name}.{value.name}",
                )
            rules.append(ConstraintRuleValue(value.name, electrical_value))
        electrical_csets.append(
            CSet(definition.name, "electrical", tuple(rules), locked=definition.locked)
        )
    result: list[CSet] = []
    for definition in definitions:
        family = _SOURCE_FAMILIES.get(definition.family)
        if family is None:
            raise PlainEDAError(
                "BOARD_NATIVE_CSET_UNCLASSIFIED", "Unknown native CSet family.", definition.family
            )
        common: dict[str, ConstraintRuleValue] = {}
        per_layer: dict[str, dict[str, ConstraintRuleValue]] = defaultdict(dict)
        global_values: dict[str, set[Scalar | tuple[str, ...]]] = defaultdict(set)
        for value in definition.values:
            spec = catalog.find(family, value.name)
            selected: Scalar | tuple[str, ...] = value.value
            if value.name == "vias":
                selected = _vias(selected, value.name)
            rule = ConstraintRuleValue(value.name, selected)
            if spec.scope is RuleScope.GLOBAL_CSET:
                global_values[value.name].add(selected)
                continue
            layer = value.layer.rsplit("/", 1)[-1]
            if layer not in allowed_layers:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_LAYER_UNSUPPORTED",
                    "Native CSet values refer to a layer outside the Board stackups.",
                    value.layer,
                )
            if value.name in per_layer[layer]:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_UNCLASSIFIED",
                    "Native layer aliases produce a repeated CSet owner.",
                    f"{definition.name}.{layer}.{value.name}",
                )
            per_layer[layer][value.name] = rule

        for name, values in global_values.items():
            if len(values) != 1:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_UNCLASSIFIED",
                    "A global CSet value differs between native layer queries.",
                    f"{definition.name}.{name}",
                )
            common[name] = ConstraintRuleValue(name, next(iter(values)))

        if eligible:
            candidates = set(per_layer[eligible[0]])
            for layer in eligible[1:]:
                candidates.intersection_update(per_layer[layer])
            for name in sorted(candidates):
                values = {per_layer[layer][name].value for layer in eligible}
                if len(values) == 1:
                    value = next(iter(values))
                    common[name] = ConstraintRuleValue(name, value)
                    for layer in eligible:
                        del per_layer[layer][name]

        grouped: dict[tuple[ConstraintRuleValue, ...], list[str]] = defaultdict(list)
        layer_order = {name: index for index, name in enumerate(layers)}
        for layer, layer_rules in per_layer.items():
            if layer_rules:
                grouped[
                    tuple(layer_rules[name] for name in sorted(layer_rules))
                ].append(layer)
        groups = tuple(
            CSetLayerGroup(tuple(sorted(names, key=layer_order.__getitem__)), rules)
            for rules, names in sorted(
                grouped.items(),
                key=lambda item: (
                    tuple(layer_order[name] for name in sorted(item[1])),
                    tuple((rule.name, repr(rule.value)) for rule in item[0]),
                ),
            )
        )
        result.append(
            CSet(
                definition.name,
                family,
                tuple(common[name] for name in sorted(common)),
                groups,
                definition.locked,
            )
        )
    return m.BoardConstraints(
        csets=tuple(
            sorted(
                (*result, *electrical_csets),
                key=lambda value: (value.family, value.name),
            )
        ),
        modes=modes,
    )


def read(observed: Observation, units: Units, board: m.Board) -> tuple[CSet, ...]:
    """Read the existing CSet-only view for callers that do not need mode state."""
    return read_state(observed, units, board).csets


def signature(
    board: m.Board, csets: tuple[CSet, ...] | None = None
) -> tuple[tuple[object, ...], ...]:
    """Compare sparse source CSets after native-profile default canonicalization."""
    layers, eligible = board_constraints.topology(board)
    selected = board.constraints.csets if csets is None else csets
    generic_selected = tuple(cset for cset in selected if cset.family != "electrical")
    signature_state = Constraints(csets=generic_selected, source_schema=CONSTRAINTS_SCHEMA)
    generic = native.cset_signature(
        signature_state, board.units, layers=layers, eligible_layers=eligible
    )
    electrical = tuple(
        (
            "Electrical",
            cset.name,
            cset.locked,
            tuple((rule.name, rule.value) for rule in cset.rules),
        )
        for cset in selected
        if cset.family == "electrical"
    )
    return tuple(sorted((*generic, *electrical)))
