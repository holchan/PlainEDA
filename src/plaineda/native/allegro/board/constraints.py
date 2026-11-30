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
)
from plaineda.native.allegro import constraints as native
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.connections import read_net_classes
from plaineda.native.allegro.constraint_profile import NativeRuleCatalog, cset_catalog
from plaineda.native.allegro.contacts import numeric
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.properties import decimal_text
from plaineda.native.allegro.properties import decode as decode_property

_SOURCE_FAMILIES = {native_family: source for source, native_family in native.CSET_FAMILIES.items()}
_ELECTRICAL_MODE_CHECKS = frozenset(native.DEFAULT_MODES)

_OVERRIDE_PROPERTY_SPECS: tuple[tuple[str, str, str, m.ConstraintFamily], ...] = (
    ("minimum_width", "MIN_LINE_WIDTH", "design", m.ConstraintFamily.PHYSICAL),
    ("maximum_width", "MAX_LINE_WIDTH", "design", m.ConstraintFamily.PHYSICAL),
    ("vias", "VIA_LIST", "vias", m.ConstraintFamily.PHYSICAL),
    ("minimum_spacing", "MIN_LINE_SPACING", "design", m.ConstraintFamily.SPACING),
    ("minimum_line_to_pad", "MIN_LINE_TO_PAD", "design", m.ConstraintFamily.SPACING),
    ("maximum_length", "MAX_ETCH_LENGTH", "design", m.ConstraintFamily.ELECTRICAL),
    ("minimum_length", "MIN_ETCH_LENGTH", "design", m.ConstraintFamily.ELECTRICAL),
    ("maximum_delay", "MAX_PROP_DELAY", "scalar", m.ConstraintFamily.ELECTRICAL),
    ("relative_delay", "REL_PROP_DELAY", "signed_scalar", m.ConstraintFamily.ELECTRICAL),
    ("impedance", "IMPEDANCE", "scalar", m.ConstraintFamily.ELECTRICAL),
)
_OVERRIDE_BY_PROP = {
    prop.casefold(): (field, kind, fam) for field, prop, kind, fam in _OVERRIDE_PROPERTY_SPECS
}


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
        state = cset_state(board, allow_physical_via_lists=allow_physical_via_lists)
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
        catalog = cset_catalog()
        for cset in electrical_csets:
            cset_name = native.string(cset.name)
            result.extend(
                (
                    f"(setq pedaConstraint (axlCNSEcsetCreate {cset_name}))",
                    '(unless pedaConstraint (error "CONSTRAINT_CREATE_FAILED"))',
                )
            )
            for rule in cset.rules:
                spec = catalog.find("electrical", rule.name)
                result.append(
                    f"(unless ({spec.setter_api} {cset_name} '{spec.native_name} "
                    f'{native.literal(rule.value)}) (error "CONSTRAINT_VALUE_FAILED"))'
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
            if mode.name not in _ELECTRICAL_MODE_CHECKS or mode.name not in native.DEFAULT_MODES:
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
                        "Native Electrical integer rule must be an exact non-negative integer.",
                        f"{definition.name}.{value.name}={electrical_value}",
                    )
            elif spec.value_type is RuleType.LENGTH:
                if isinstance(electrical_value, bool) or not isinstance(
                    electrical_value, int | Decimal
                ):
                    raise PlainEDAError(
                        "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                        "Native Electrical length rule must be an exact design-unit number.",
                        f"{definition.name}.{value.name}={electrical_value}",
                    )
                electrical_value = numeric(electrical_value, units)
            elif spec.value_type is RuleType.STRING:
                if not isinstance(electrical_value, str) or not electrical_value.strip():
                    raise PlainEDAError(
                        "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                        "Native Electrical string rule must be a nonempty string.",
                        f"{definition.name}.{value.name}={electrical_value}",
                    )
            elif spec.value_type is RuleType.BOOLEAN:
                if not isinstance(electrical_value, bool):
                    raise PlainEDAError(
                        "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                        "Native Electrical boolean rule must be true or false.",
                        f"{definition.name}.{value.name}={electrical_value}",
                    )
            elif spec.value_type is RuleType.ENUM:
                if not isinstance(electrical_value, str) or electrical_value not in spec.choices:
                    raise PlainEDAError(
                        "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
                        "Native Electrical enum rule is outside profiled choices.",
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
                grouped[tuple(layer_rules[name] for name in sorted(layer_rules))].append(layer)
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


def _override_target_expr(target: m.Target) -> tuple[str, str]:
    if target.net:
        return ("net", f"(axlDBFindByName 'net {native.string(target.net)})")
    if target.pin:
        return ("pin", f"(axlDBFindByName 'pin {native.string(target.pin)})")
    if target.region:
        return ("region", f"(axlDBFindByName 'region {native.string(target.region)})")
    raise PlainEDAError(
        "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
        "Data-driven Board overrides support net, pin, and region targets.",
        "constraints.overrides",
    )


def plan_overrides(board: m.Board) -> tuple[str, ...]:
    """Plan SKILL axlDBAddProp calls for multi-net, pin, and region ConstraintOverrides."""
    if not board.constraints.overrides:
        return ()
    declared_nets = {net.name for net in board.logical.nets}
    declared_regions = {region.name for region in board.constraints.regions}
    lines: list[str] = []
    seen: set[tuple[str, str, m.ConstraintFamily]] = set()
    for override in sorted(
        board.constraints.overrides,
        key=lambda item: (
            item.target.net or item.target.pin or item.target.region,
            item.family.value,
        ),
    ):
        kind, finder = _override_target_expr(override.target)
        target_name = override.target.net or override.target.pin or override.target.region
        if kind == "net" and target_name not in declared_nets:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                "Override target net is not declared.",
                f"constraints.overrides[{target_name}]",
            )
        if kind == "region" and target_name not in declared_regions:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                "Override target region is not declared.",
                f"constraints.overrides[{target_name}]",
            )
        key = (kind, target_name.casefold(), override.family)
        if key in seen:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                "Duplicate override owner for the same target and family.",
                f"constraints.overrides[{target_name}]",
            )
        seen.add(key)
        props: list[str] = []
        for field, prop_name, value_kind, _default_family in _OVERRIDE_PROPERTY_SPECS:
            value = getattr(override.values, field)
            if value is None:
                continue
            if value_kind == "vias":
                if not isinstance(value, tuple):
                    raise PlainEDAError(
                        "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                        "Override vias must be an ordered tuple of padstack names.",
                        f"constraints.overrides[{target_name}].vias",
                    )
                from typing import cast

                raw_items = cast(tuple[object, ...], value)
                via_names = tuple(v for v in raw_items if isinstance(v, str))
                if len(via_names) != len(raw_items):
                    raise PlainEDAError(
                        "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                        "Override vias must be an ordered tuple of padstack names.",
                        f"constraints.overrides[{target_name}].vias",
                    )
                encoded = "VIA:" + ":".join(via_names) + ":" if via_names else "VIA:"
                props.append(f"(list {native.string(prop_name)} {native.string(encoded)})")
            else:
                assert isinstance(value, Decimal)
                props.append(f"(list {native.string(prop_name)} {decimal_text(value)})")
        if not props:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                "An override requires at least one ConstraintValues field.",
                f"constraints.overrides[{target_name}]",
            )
        lines.append(
            f"(unless (axlDBAddProp (list {finder}) (list {' '.join(props)})) "
            '(error "BOARD_OVERRIDE_FAILED"))'
        )
    return tuple(lines)


def read_overrides(observed: Observation, units: Units) -> tuple[m.ConstraintOverride, ...]:
    """Decode net, pin, and region constraint override properties from an Observation."""
    result: list[m.ConstraintOverride] = []
    for item in observed.objects:
        obj_type = item.attributes.get("objType")
        if obj_type == "net":
            name = item.attributes.get("name")
            if not isinstance(name, str) or not name:
                continue
            target = m.Target(net=name)
        elif obj_type == "pin":
            name = item.attributes.get("name") or item.attributes.get("number")
            if not isinstance(name, str) or not name:
                continue
            target = m.Target(pin=name)
        elif obj_type == "group" and item.attributes.get("type") == "REGION":
            name = item.attributes.get("name")
            if not isinstance(name, str) or not name:
                continue
            target = m.Target(region=name)
        else:
            continue

        raw = item.properties
        if not raw or not isinstance(raw, tuple):
            continue
        by_family: dict[m.ConstraintFamily, dict[str, object]] = defaultdict(dict)
        for row in raw:
            if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
                continue
            spec = _OVERRIDE_BY_PROP.get(row[0].casefold())
            if spec is None:
                continue
            field, value_kind, family = spec
            if value_kind == "vias":
                raw_vias = row[1]
                if not isinstance(raw_vias, str):
                    raise PlainEDAError(
                        "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                        "Override VIA_LIST property must be a string.",
                    )
                by_family[family][field] = _vias(raw_vias, "vias")
            elif value_kind == "design":
                decoded = decode_property(row[1], "DESIGN_UNITS", units)
                if not isinstance(decoded, Decimal):
                    raise PlainEDAError(
                        "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                        f"Override property {row[0]} must decode to a design-unit Decimal.",
                    )
                by_family[family][field] = decoded
            else:
                decoded = decode_property(row[1], "FLOAT", units)
                if isinstance(decoded, int) and not isinstance(decoded, bool):
                    decoded = Decimal(decoded)
                if not isinstance(decoded, Decimal):
                    raise PlainEDAError(
                        "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                        f"Override property {row[0]} must decode to a numeric Decimal.",
                    )
                by_family[family][field] = decoded
        for family, fields in sorted(by_family.items(), key=lambda entry: entry[0].value):
            result.append(
                m.ConstraintOverride(
                    target,
                    m.ConstraintValues(**fields),  # type: ignore[arg-type]
                    family,
                )
            )
    return tuple(
        sorted(
            result,
            key=lambda ov: (
                ov.target.net or ov.target.pin or ov.target.region,
                ov.family.value,
            ),
        )
    )


def plan_class_pairs(board: m.Board) -> tuple[str, ...]:
    """Data-driven SKILL planner for global and regional ClassPair (Physical, Spacing, SameNet)."""
    if not board.constraints.class_pairs:
        return ()
    csets_by_name = {cset.name: cset.family for cset in board.constraints.csets}
    classes_by_name = {nc.name: nc for nc in board.constraints.net_classes}
    region_names = {r.name for r in board.constraints.regions}
    lines: list[str] = []
    for index, pair in enumerate(board.constraints.class_pairs):
        location = f"constraints.class_pairs[{index}]"
        first, second = pair.classes
        if first not in classes_by_name or second not in classes_by_name:
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "ClassPair endpoints must reference declared NetClasses.",
                location,
            )
        if pair.region is not None and pair.region not in region_names:
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "Regional ClassPair must reference a declared Region.",
                f"{location}.region={pair.region}",
            )
        family = csets_by_name.get(pair.cset)
        if family not in {"physical", "spacing", "same_net"}:
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "ClassPair must reference a declared Physical, Spacing, or SameNet CSet.",
                f"{location}.cset={pair.cset}",
            )
        native_family = {"physical": "physical", "spacing": "spacing", "same_net": "samenet"}[
            family
        ]
        region = "nil" if pair.region is None else native.string(pair.region)
        lines.extend(
            (
                f"(when (axlCnsClassTableSeek {native.string(first)} {native.string(second)} "
                f'{region}) (error "BOARD_CLASS_PAIR_PREEXISTS"))',
                f"(unless (axlCnsClassTableCreate {native.string(first)} {native.string(second)} "
                f"{region} '{native_family} {native.string(pair.cset)}) "
                '(error "BOARD_CLASS_PAIR_CREATE_FAILED"))',
            )
        )
    return tuple(lines)


def read_class_pairs(observed: Observation, board: m.Board) -> tuple[m.ClassPair, ...]:
    """Data-driven decoder for global and regional ClassPair across Physical, Spacing, SameNet."""
    inventories = dict(observed.inventory)
    rows = inventories.get("board_class_pairs") or ()
    regional_rows = inventories.get("board_class_class_region_pairs") or ()
    raw_regions = inventories.get("board_regions") or ()
    if (
        not isinstance(rows, tuple)
        or not isinstance(regional_rows, tuple)
        or not isinstance(raw_regions, tuple)
        or any(not isinstance(name, str) for name in raw_regions)
    ):
        raise PlainEDAError(
            "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED", "Native Class-Class inventory is invalid."
        )
    regions: set[str] = {name for name in raw_regions if isinstance(name, str)}
    cset_families = {cset.name: cset.family for cset in board.constraints.csets}
    result: list[m.ClassPair] = []
    seen: set[tuple[str | None, str, str, str]] = set()
    for selected_rows, is_regional in ((rows, False), (regional_rows, True)):
        for row in selected_rows:
            if not isinstance(row, tuple) or len(row) != 6:
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED", "Invalid native Class-Class row."
                )
            first, second, region, physical, spacing, same_net = row
            if is_regional:
                if not isinstance(region, str) or region not in regions:
                    raise PlainEDAError(
                        "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                        "Regional ClassPair row must resolve to a declared Region.",
                        repr(region),
                    )
                scope: str | None = region
            else:
                if region is not None:
                    raise PlainEDAError(
                        "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                        "Global ClassPair row cannot carry a Region owner.",
                        repr(region),
                    )
                scope = None
            if not isinstance(first, str) or not first or not isinstance(second, str) or not second:
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED", "Invalid ClassPair endpoints."
                )
            populated = [
                (fam, val)
                for fam, val in (
                    ("physical", physical),
                    ("spacing", spacing),
                    ("same_net", same_net),
                )
                if isinstance(val, str) and val
            ]
            if len(populated) != 1:
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                    "ClassPair row must populate exactly one of physical, spacing, or same_net.",
                )
            fam, cset_name = populated[0]
            if cset_families and cset_families.get(cset_name) != fam:
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                    f"ClassPair CSet {cset_name!r} does not match declared family {fam!r}.",
                )
            sorted_first, sorted_second = sorted((first, second))
            key = (scope, sorted_first, sorted_second, fam)
            if key in seen:
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                    "Duplicate unordered ClassPair row.",
                )
            seen.add(key)
            result.append(m.ClassPair((first, second), cset_name, scope))
    return tuple(sorted(result, key=lambda item: (item.region or "", item.classes, item.cset)))


def plan_regions(board: m.Board) -> tuple[str, ...]:
    """Plan Region boundaries (rectangles, circles, polygons, and arc sectors) and class rules."""
    return connections.regions_plan(board)


def read_regions(observed: Observation, units: Units, board: m.Board) -> tuple[m.Region, ...]:
    """Decode Region boundaries and class rules from an Observation."""
    return connections.read_regions(observed, units, board)


def constraints_signature(board: m.Board) -> tuple[object, ...]:
    """Canonical semantic signature across CSets, modes, NetClasses, ClassPairs, and Overrides."""
    csets_sig = signature(board)
    modes_sig = tuple((mode.family, mode.name, mode.value) for mode in board.constraints.modes)
    classes_sig = tuple((nc.name, nc.domain.value, nc.cset) for nc in board.constraints.net_classes)
    pairs_sig = tuple(
        (pair.region or "", pair.classes, pair.cset) for pair in board.constraints.class_pairs
    )
    overrides_sig = tuple(
        (
            ov.target.net or ov.target.pin or ov.target.region,
            ov.family.value,
            tuple(
                (field, getattr(ov.values, field))
                for field, _, _, _ in _OVERRIDE_PROPERTY_SPECS
                if getattr(ov.values, field) is not None
            ),
        )
        for ov in sorted(
            board.constraints.overrides,
            key=lambda item: (
                item.target.net or item.target.pin or item.target.region,
                item.family.value,
            ),
        )
    )
    return (csets_sig, modes_sig, classes_sig, pairs_sig, overrides_sig)


def compare_constraints(expected: m.Board, actual: m.Board) -> bool:
    """Return True iff expected and actual Boards have semantically identical constraints."""
    return constraints_signature(expected) == constraints_signature(actual)


_NATIVE_CONTEXT = "board_brd_25.1_s010"


def _require_board_cset_rule(
    catalog: NativeRuleCatalog, family: str, rule_name: str, location: str
) -> None:
    """Require owner-specific native evidence before emitting a Board CSet rule."""
    spec = catalog.find(family, rule_name)
    if _NATIVE_CONTEXT not in spec.verified_contexts:
        raise PlainEDAError(
            "BOARD_CSET_RULE_UNVERIFIED",
            f"Constraint rule {rule_name!r} has no verified Board route for the current "
            "native profile.",
            location,
            "Keep the source unchanged; this rule remains gated until its Board owner is "
            "characterized.",
        )


def cset_state(board: m.Board, *, allow_physical_via_lists: bool = False) -> Constraints:
    unsupported = tuple(
        item.family
        for item in board.constraints.csets
        if item.family not in {"physical", "spacing", "same_net", "electrical"}
    )
    if unsupported:
        raise PlainEDAError(
            "BOARD_CSET_FAMILY_UNSUPPORTED",
            "This Board CSet family has no native transport.",
            unsupported[0],
        )
    board_constraints.validate_zero_special_values(board)
    catalog = cset_catalog()
    for index, cset in enumerate(board.constraints.csets):
        authored_groups = [("rules", cset.rules)]
        authored_groups.extend(
            (f"layers[{group_index}]", group.rules) for group_index, group in enumerate(cset.layers)
        )
        for group_name, rules in authored_groups:
            for rule in rules:
                if allow_physical_via_lists and cset.family == "physical" and rule.name == "vias":
                    if isinstance(rule.value, tuple) and any(":" in name for name in rule.value):
                        raise PlainEDAError(
                            "BOARD_CSET_VIA_NAME_UNREPRESENTABLE",
                            "A Via List name cannot contain the native ':' separator.",
                            f"constraints.csets[{index}].{group_name}.{rule.name}",
                        )
                    continue
                if cset.family == "electrical":
                    continue
                _require_board_cset_rule(
                    catalog,
                    cset.family,
                    rule.name,
                    f"constraints.csets[{index}].{group_name}.{rule.name}",
                )
        if cset.family == "electrical":
            if cset.layers:
                raise PlainEDAError(
                    "BOARD_ELECTRICAL_CSET_LAYERS_UNSUPPORTED",
                    "Electrical CSet layer scopes are not characterized.",
                    f"constraints.csets[{index}].layers",
                )
            if not cset.locked:
                raise PlainEDAError(
                    "BOARD_CSET_FAMILY_UNSUPPORTED",
                    "Electrical CSet definitions in this Board profile must be locked.",
                    f"constraints.csets[{index}].locked",
                )
            for rule in cset.rules:
                try:
                    spec = catalog.find("electrical", rule.name)
                except PlainEDAError as exc:
                    raise PlainEDAError(
                        "BOARD_ELECTRICAL_CSET_VALUES_UNSUPPORTED",
                        f"Electrical CSet rule {rule.name!r} is not in the RuleCatalog.",
                        f"constraints.csets[{index}].rules.{rule.name}",
                    ) from exc
                if (
                    spec.scope is not RuleScope.GLOBAL_CSET
                    or _NATIVE_CONTEXT not in spec.verified_contexts
                ):
                    raise PlainEDAError(
                        "BOARD_ELECTRICAL_CSET_VALUES_UNSUPPORTED",
                        f"Electrical CSet rule {rule.name!r} is not verified for Board.",
                        f"constraints.csets[{index}].rules.{rule.name}",
                    )
    return Constraints(csets=board.constraints.csets, source_schema=CONSTRAINTS_SCHEMA)
