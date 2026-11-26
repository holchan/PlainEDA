"""Shared immutable CSet source semantics and profile-driven validation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Scalar,
    Table,
    freeze,
    sequence,
    table,
    text,
)
from plaineda.core.document import (
    Value as DocumentValue,
)
from plaineda.core.values import (
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    number,
)


class RuleScope(StrEnum):
    GLOBAL_CSET = "global_cset"
    PER_LAYER = "per_layer"


class RuleType(StrEnum):
    LENGTH = "length"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    ENUM = "enum"
    ORDERED_PADSTACK_LIST = "ordered_padstack_list"
    STRING = "string"


class ConstraintOwner(StrEnum):
    CSET = "cset"
    PER_LAYER = "per_layer"
    DESIGN = "design"
    OTHER = "other"


@dataclass(frozen=True)
class ConstraintRuleSpec:
    family: str
    name: str
    scope: RuleScope
    value_type: RuleType
    unit: str
    evidence: str
    eligible_layers: str = "none"
    choices: tuple[str, ...] = ()
    native_name: str = ""
    native_family: str = ""
    query_api: str = ""
    setter_api: str = ""
    api_layer: str = ""
    verified_contexts: tuple[str, ...] = ()
    unverified_contexts: tuple[str, ...] = ()
    nullability: str = "uncharacterized"
    special_values: tuple[str, ...] = ()
    special_values_status: str = "uncharacterized"
    side_effects_status: str = "uncharacterized"
    profile_default: str = ""
    empty_list_strategy: str = ""
    member_list_api: str = ""
    member_delete_api: str = ""

    @property
    def owner(self) -> ConstraintOwner:
        return (
            ConstraintOwner.CSET
            if self.scope is RuleScope.GLOBAL_CSET
            else ConstraintOwner.PER_LAYER
        )


@dataclass(frozen=True)
class RuleCatalog:
    profile: str
    rules: tuple[ConstraintRuleSpec, ...]

    def __post_init__(self) -> None:
        if not self.profile.strip():
            raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "A constraint profile needs a name.")
        keys = tuple((rule.family, rule.name) for rule in self.rules)
        if len(keys) != len(set(keys)):
            raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Constraint rule keys are repeated.")
        has_native_metadata = any(
            any(
                (
                    rule.native_name,
                    rule.native_family,
                    rule.query_api,
                    rule.setter_api,
                    rule.api_layer,
                    rule.verified_contexts,
                    rule.unverified_contexts,
                    rule.profile_default,
                )
            )
            for rule in self.rules
        )
        for rule in self.rules:
            if not rule.family or not rule.name or not rule.unit or not rule.evidence:
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_PROFILE",
                    "Rule family, name, unit and evidence are required.",
                )
            if has_native_metadata and (
                not rule.native_name
                or not rule.native_family
                or not (
                    rule.query_api.startswith("axlCNSGet")
                    and rule.setter_api.startswith("axlCNSSet")
                    or rule.family == "electrical"
                    and rule.native_family == "Electrical"
                    and rule.query_api == "axlCNSEcsetValueGet"
                    and rule.setter_api == "axlCNSEcsetValueSet"
                    and rule.scope is RuleScope.GLOBAL_CSET
                    and rule.api_layer == "cset"
                )
                or not rule.api_layer
                or not rule.verified_contexts
                or set(rule.verified_contexts) & set(rule.unverified_contexts)
                or not rule.profile_default
            ):
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_PROFILE",
                    "Each rule needs a native name/family, query/set route, API layer, "
                    "default reference, and disjoint verification contexts.",
                )
            if rule.nullability not in {"nullable", "non_nullable", "uncharacterized"}:
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_PROFILE", "Unknown constraint nullability status."
                )
            if rule.special_values_status not in {"characterized", "uncharacterized"}:
                raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Unknown special-value status.")
            if rule.side_effects_status not in {"characterized", "uncharacterized"}:
                raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Unknown side-effect status.")
            if rule.empty_list_strategy not in {"", "delete_members_then_verify"}:
                raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Unknown empty-list strategy.")
            if rule.empty_list_strategy and (
                not rule.member_list_api.startswith("axlCnsGet")
                or not rule.member_delete_api.startswith("axlCnsDelete")
            ):
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_PROFILE",
                    "An empty-list strategy needs its characterized list and delete APIs.",
                )
            if rule.eligible_layers not in {"none", "conductor"}:
                raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Unknown rule layer eligibility.")
            if rule.value_type is RuleType.LENGTH and rule.unit != "design":
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_PROFILE", "Length rules must use design units."
                )
            if rule.value_type is RuleType.INTEGER and rule.unit != "count":
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_PROFILE", "Integer rules must use count units."
                )
            if rule.value_type is RuleType.ENUM and not rule.choices:
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_PROFILE", "Enum rules need a closed choice list."
                )

    def find(self, family: str, name: str) -> ConstraintRuleSpec:
        rule = next(
            (item for item in self.rules if (item.family, item.name) == (family, name)), None
        )
        if rule is None:
            known_families = tuple(
                sorted({item.family for item in self.rules if item.name == name})
            )
            if known_families:
                raise PlainEDAError(
                    "INVALID_RULE_FAMILY",
                    f"Rule {name!r} is classified for family {', '.join(known_families)!r}, "
                    f"not {family!r} in profile {self.profile}.",
                    f"csets.{family}.rules.{name}",
                )
            raise PlainEDAError(
                "UNKNOWN_CONSTRAINT_RULE",
                f"Rule {name!r} is not classified for family {family!r} in profile {self.profile}.",
                f"csets.{family}.rules.{name}",
            )
        return rule


@dataclass(frozen=True)
class ConstraintRuleValue:
    name: str
    value: str | int | Decimal | bool | tuple[str, ...]

    def document(self) -> tuple[str, str | int | Decimal | bool | tuple[str, ...]]:
        return self.name, self.value


# Preserve the established import while Footprint and Board adopt the shared name.
ConstraintRule = ConstraintRuleValue


def _require_unique_rule_names(rules: tuple[ConstraintRuleValue, ...], location: str) -> None:
    names = tuple(rule.name for rule in rules)
    if len(set(names)) != len(names):
        raise PlainEDAError(
            "DUPLICATE_CONSTRAINT_RULE",
            "A constraint scope cannot assign the same rule more than once.",
            location,
        )


@dataclass(frozen=True)
class AnalysisMode:
    """A named checker state, separate from an authored CSet rule value."""

    family: str
    name: str
    value: str | int | Decimal | bool

    def __post_init__(self) -> None:
        if not self.family.strip() or not self.name.strip():
            raise PlainEDAError(
                "INVALID_ANALYSIS_MODE", "An analysis mode needs a family and name."
            )

    def document(self) -> Table:
        return table(freeze({"family": self.family, "name": self.name, "value": self.value}))


@dataclass(frozen=True)
class CSetLayerGroup:
    names: tuple[str, ...]
    rules: tuple[ConstraintRuleValue, ...]

    def __post_init__(self) -> None:
        _require_unique_rule_names(self.rules, "CSet layer rules")
        object.__setattr__(self, "rules", tuple(sorted(self.rules, key=lambda rule: rule.name)))

    def document(self) -> Table:
        fields: dict[str, object] = {"names": self.names}
        fields.update({rule.name: rule.value for rule in self.rules})
        return table(freeze(fields))


@dataclass(frozen=True)
class CSet:
    name: str
    family: str
    rules: tuple[ConstraintRuleValue, ...] = ()
    layers: tuple[CSetLayerGroup, ...] = ()
    locked: bool = False

    def __post_init__(self) -> None:
        if type(self.locked) is not bool:
            raise PlainEDAError("INVALID_CSET_LOCK", "CSet locked must be a boolean.")
        _require_unique_rule_names(self.rules, "CSet rules")
        object.__setattr__(self, "rules", tuple(sorted(self.rules, key=lambda rule: rule.name)))

    def document(self) -> Table:
        fields: dict[str, object] = {"name": self.name, "family": self.family}
        if self.rules:
            fields["rules"] = {rule.name: rule.value for rule in self.rules}
        if self.layers:
            fields["layers"] = tuple(group.document() for group in self.layers)
        if self.locked:
            fields["locked"] = True
        return table(freeze(fields))


@dataclass(frozen=True)
class NormalizedCSet:
    """Current-stackup expansion; open and closed scope remain in the source model."""

    source: CSet
    global_rules: tuple[ConstraintRuleValue, ...]
    common_rules: tuple[ConstraintRuleValue, ...]
    layer_rules: tuple[tuple[str, tuple[ConstraintRuleValue, ...]], ...]
    eligible_layers: frozenset[str]

    def values_for(self, layer: str) -> tuple[ConstraintRuleValue, ...]:
        values = (
            {rule.name: rule for rule in self.common_rules} if layer in self.eligible_layers else {}
        )
        values.update({rule.name: rule for rule in dict(self.layer_rules).get(layer, ())})
        return tuple(values[name] for name in sorted(values))


def catalog_from_data(document: Table) -> RuleCatalog:
    if document.get("schema") not in {
        "plaineda/constraint-rule-catalog/1",
        "plaineda/allegro-constraint-defaults/1",
    }:
        raise PlainEDAError("PROFILE_UNAVAILABLE", "Unknown constraint rule catalog schema.")
    rules: list[ConstraintRuleSpec] = []

    def optional_text(row: Table, key: str) -> str:
        value = row.get(key)
        return "" if value is None else text(value)

    def optional_sequence(row: Table, key: str) -> tuple[str, ...]:
        value = row.get(key)
        return () if value is None else tuple(text(item) for item in sequence(value))

    for index, raw in enumerate(sequence(document.require("rules"))):
        row = table(raw)
        try:
            scope = RuleScope(text(row.require("scope")))
            value_type = RuleType(text(row.require("type")))
        except ValueError as exc:
            raise PlainEDAError(
                "INVALID_CONSTRAINT_PROFILE", "Unknown CSet scope or value type.", f"rules[{index}]"
            ) from exc
        rules.append(
            ConstraintRuleSpec(
                text(row.require("family")),
                text(row.require("name")),
                scope,
                value_type,
                text(row.require("unit")),
                text(row.require("evidence")),
                text(row.get("eligible_layers", "none")),
                tuple(text(item) for item in sequence(row.get("choices", ()))),
                optional_text(row, "native_name"),
                optional_text(row, "native_family"),
                optional_text(row, "query_api"),
                optional_text(row, "setter_api"),
                optional_text(row, "api_layer"),
                optional_sequence(row, "verified_contexts"),
                optional_sequence(row, "unverified_contexts"),
                optional_text(row, "nullability") or "uncharacterized",
                optional_sequence(row, "special_values"),
                optional_text(row, "special_values_status") or "uncharacterized",
                optional_text(row, "side_effects_status") or "uncharacterized",
                optional_text(row, "profile_default"),
                optional_text(row, "empty_list_strategy"),
                optional_text(row, "member_list_api"),
                optional_text(row, "member_delete_api"),
            )
        )
    return RuleCatalog(text(document.require("profile")), tuple(rules))


def cset_from_document(row: Table, catalog: RuleCatalog | None = None) -> CSet:
    name = text(row.require("name"))
    family = text(row.require("family"))
    locked = row.get("locked", False)
    if type(locked) is not bool:
        raise PlainEDAError(
            "INVALID_CSET_LOCK", "CSet locked must be a boolean.", f"csets.{name}.locked"
        )
    raw_rules = table(row.get("rules", Table()))

    def decoded_rule(key: str, value: DocumentValue, location: str) -> ConstraintRuleValue:
        spec = catalog.find(family, key) if catalog is not None else None
        if spec is not None and spec.value_type is RuleType.INTEGER:
            if type(value) is not int:
                raise PlainEDAError(
                    "INVALID_RULE_TYPE", "An integer rule needs a TOML integer.", location
                )
            return ConstraintRuleValue(key, value)
        return ConstraintRuleValue(key, _source_value(value, location))

    rules = tuple(
        decoded_rule(key, value, f"csets.{name}.rules.{key}") for key, value in raw_rules.entries
    )
    layers: list[CSetLayerGroup] = []
    for group_index, raw_group in enumerate(sequence(row.get("layers", ()))):
        group = table(raw_group)
        names = tuple(text(item) for item in sequence(group.require("names")))
        group_rules = tuple(
            decoded_rule(key, value, f"csets.{name}.layers[{group_index}].{key}")
            for key, value in group.entries
            if key != "names"
        )
        layers.append(CSetLayerGroup(names, group_rules))
    return CSet(name, family, rules, tuple(layers), locked)


def csets_from_document(
    document: Table,
    catalog: RuleCatalog,
    *,
    layers: tuple[str, ...] = ("TOP", "BOTTOM"),
    eligible_layers: tuple[str, ...] | None = None,
) -> tuple[CSet, ...]:
    normalized = normalize_csets(
        document,
        catalog,
        layers=layers,
        eligible_layers=eligible_layers,
    )
    return tuple(item.source for item in normalized)


def normalize_csets(
    document: Table,
    catalog: RuleCatalog,
    *,
    layers: tuple[str, ...] = ("TOP", "BOTTOM"),
    eligible_layers: tuple[str, ...] | None = None,
) -> tuple[NormalizedCSet, ...]:
    """Validate CSet sources and expand their open and closed layer scopes."""
    parsed = tuple(
        cset_from_document(table(row), catalog) for row in sequence(document.require("csets"))
    )
    if len({(item.family, item.name.casefold()) for item in parsed}) != len(parsed):
        raise PlainEDAError("CSET_KEY_CONFLICT", "CSet names must be unique within each family.")
    ordered_layers = tuple(dict.fromkeys(layers))
    if len(ordered_layers) != len(layers):
        raise PlainEDAError("DUPLICATE_STACKUP_LAYER", "Stackup layer names must be unique.")
    allowed_layers = set(eligible_layers if eligible_layers is not None else ordered_layers)
    if not allowed_layers.issubset(ordered_layers):
        raise PlainEDAError(
            "INVALID_CONSTRAINT_PROFILE", "Eligible layers must belong to the current stackup."
        )
    layer_order = {name: index for index, name in enumerate(ordered_layers)}
    normalized = tuple(
        normalize_cset(
            item,
            catalog,
            layers=ordered_layers,
            eligible_layers=allowed_layers,
            layer_order=layer_order,
            cset_index=index,
        )
        for index, item in enumerate(parsed)
    )
    return tuple(sorted(normalized, key=lambda value: (value.source.family, value.source.name)))


def normalize_cset(
    cset: CSet,
    catalog: RuleCatalog,
    *,
    layers: tuple[str, ...],
    eligible_layers: set[str],
    layer_order: dict[str, int],
    cset_index: int = 0,
) -> NormalizedCSet:
    if not cset.name or cset.name != cset.name.upper() or any(ord(char) < 32 for char in cset.name):
        raise PlainEDAError(
            "INVALID_CSET_NAME", "Use a nonempty uppercase CSet name.", f"csets[{cset_index}].name"
        )
    if cset.family not in {"physical", "spacing", "same_net", "electrical"}:
        raise PlainEDAError(
            "UNSUPPORTED_CSET_FAMILY", "Unknown CSet family.", f"csets[{cset_index}].family"
        )
    common: dict[str, ConstraintRuleValue] = {}
    global_rules: dict[str, ConstraintRuleValue] = {}
    for rule in cset.rules:
        spec = catalog.find(cset.family, rule.name)
        _validate_value(spec, rule.value, f"csets[{cset_index}].rules.{rule.name}")
        if spec.scope is RuleScope.GLOBAL_CSET:
            global_rules[rule.name] = rule
        elif spec.scope is RuleScope.PER_LAYER:
            common[rule.name] = rule
        else:  # pragma: no cover - StrEnum exhaustiveness guard
            raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Unknown rule owner scope.")
    explicit: dict[tuple[str, str], tuple[ConstraintRuleValue, int]] = {}
    groups: list[CSetLayerGroup] = []
    for group_index, group in enumerate(cset.layers):
        if not group.names:
            raise PlainEDAError(
                "EMPTY_LAYER_GROUP",
                "A layer group needs at least one name.",
                f"csets[{cset_index}].layers[{group_index}].names",
            )
        if not group.rules:
            raise PlainEDAError(
                "EMPTY_LAYER_GROUP",
                "A layer group needs at least one rule.",
                f"csets[{cset_index}].layers[{group_index}]",
            )
        if len(set(group.names)) != len(group.names):
            raise PlainEDAError(
                "DUPLICATE_LAYER",
                "A layer group repeats a name.",
                f"csets[{cset_index}].layers[{group_index}].names",
            )
        unknown = tuple(name for name in group.names if name not in layer_order)
        if unknown:
            raise PlainEDAError(
                "UNKNOWN_LAYER",
                f"Unknown stackup layer {unknown[0]!r}.",
                f"csets[{cset_index}].layers[{group_index}].names",
            )
        selected_names = tuple(sorted(group.names, key=layer_order.__getitem__))
        for rule in group.rules:
            spec = catalog.find(cset.family, rule.name)
            if spec.scope is RuleScope.GLOBAL_CSET:
                raise PlainEDAError(
                    "GLOBAL_RULE_IN_LAYER_SCOPE",
                    f"Rule {rule.name!r} is global to the CSet.",
                    f"csets[{cset_index}].layers[{group_index}].{rule.name}",
                )
            if spec.eligible_layers == "conductor" and any(
                name not in eligible_layers for name in selected_names
            ):
                invalid = next(name for name in selected_names if name not in eligible_layers)
                raise PlainEDAError(
                    "INVALID_LAYER_SCOPE",
                    f"Rule {rule.name!r} is not eligible on {invalid!r}.",
                    f"csets[{cset_index}].layers[{group_index}].{rule.name}",
                )
            _validate_value(
                spec, rule.value, f"csets[{cset_index}].layers[{group_index}].{rule.name}"
            )
            for layer in selected_names:
                key = (layer, rule.name)
                if key in explicit:
                    previous, previous_group = explicit[key]
                    first_origin = (
                        f"csets[{cset_index}].layers[{previous_group}].{rule.name} "
                        f"({previous.value!r})"
                    )
                    second_origin = (
                        f"csets[{cset_index}].layers[{group_index}].{rule.name} ({rule.value!r})"
                    )
                    raise PlainEDAError(
                        "CONSTRAINT_LAYER_CONFLICT",
                        f"CSet {cset.name!r} writes {rule.name!r} on {layer!r} more than once. "
                        f"First: {first_origin}; second: {second_origin}.",
                        second_origin,
                    )
                explicit[key] = (rule, group_index)
        groups.append(CSetLayerGroup(selected_names, group.rules))
    by_layer: list[tuple[str, tuple[ConstraintRuleValue, ...]]] = []
    for layer in layers:
        selected = {
            rule_name: rule
            for (selected_layer, rule_name), (rule, _) in explicit.items()
            if selected_layer == layer
        }
        if selected:
            by_layer.append((layer, tuple(selected[name] for name in sorted(selected))))
    canonical = CSet(
        cset.name,
        cset.family,
        tuple(common.values()) + tuple(global_rules.values()),
        tuple(
            sorted(
                groups,
                key=lambda group: (
                    tuple(layer_order[name] for name in group.names),
                    tuple(rule.name for rule in group.rules),
                ),
            )
        ),
        cset.locked,
    )
    return NormalizedCSet(
        canonical,
        tuple(global_rules[name] for name in sorted(global_rules)),
        tuple(common[name] for name in sorted(common)),
        tuple(by_layer),
        frozenset(eligible_layers),
    )


def csets_document(csets: tuple[CSet, ...]) -> Table:
    return Table(
        (
            (
                "csets",
                tuple(
                    item.document()
                    for item in sorted(csets, key=lambda value: (value.family, value.name))
                ),
            ),
            ("schema", "plaineda/constraints/1"),
        )
    )


def convert_cset_lengths(
    csets: tuple[CSet, ...],
    catalog: RuleCatalog,
    source: Units,
    target: Units,
    *,
    policies: Mapping[tuple[str, str, str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> tuple[tuple[CSet, ...], tuple[LengthConversion, ...]]:
    """Convert only catalog-classified CSet lengths; all other rule types are unchanged.

    Policy keys are ``(family, CSet name, scope, rule)`` where scope is
    ``common`` or ``layer[index]`` for a zero-based authored layer-group position.
    Reordering groups changes those positional keys. A characterized route is
    scoped to one authored owner; it must not silently authorize rounding
    another CSet's values.
    Missing policies are safe for exact grid conversions and refuse any grid loss.
    """
    reports: list[LengthConversion] = []
    selected_policies = policies or {}
    used_policies: set[tuple[str, str, str, str]] = set()

    def convert_rules(
        cset: CSet,
        rules: tuple[ConstraintRuleValue, ...],
        scope: str,
        path: str,
    ) -> tuple[ConstraintRuleValue, ...]:
        converted: list[ConstraintRuleValue] = []
        owner = f"cset[{cset.family}:{cset.name}]"
        for rule in rules:
            spec = catalog.find(cset.family, rule.name)
            if spec.value_type is not RuleType.LENGTH:
                converted.append(rule)
                continue
            if isinstance(rule.value, bool) or not isinstance(rule.value, int | Decimal):
                raise PlainEDAError(
                    "INVALID_RULE_TYPE",
                    "A catalog-classified length rule needs an exact numeric value.",
                    f"{owner}.{path}.{rule.name}",
                )
            policy_key = (cset.family, cset.name, scope, rule.name)
            if policy_key in selected_policies:
                used_policies.add(policy_key)
            change = convert_length(
                number(rule.value),
                source,
                target,
                owner=owner,
                field=f"{path}.{rule.name}",
                quantization=selected_policies.get(policy_key, default_quantization),
            )
            reports.append(change)
            converted.append(ConstraintRuleValue(rule.name, change.emitted))
        return tuple(converted)

    result = tuple(
        CSet(
            cset.name,
            cset.family,
            convert_rules(cset, cset.rules, "common", "rules"),
            tuple(
                CSetLayerGroup(
                    group.names,
                    convert_rules(cset, group.rules, f"layer[{index}]", f"layers[{index}]"),
                )
                for index, group in enumerate(cset.layers)
            ),
            cset.locked,
        )
        for cset in csets
    )
    unused = set(selected_policies) - used_policies
    if unused:
        family, name, scope, rule = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a dimensional rule in this CSet owner.",
            f"cset[{family}:{name}].{scope}.{rule}",
        )
    return result, tuple(reports)


def _source_value(value: DocumentValue, location: str) -> Scalar | tuple[str, ...]:
    if isinstance(value, str | int | Decimal | bool) and not isinstance(value, float):
        return (
            number(value)
            if isinstance(value, int | Decimal) and not isinstance(value, bool)
            else value
        )
    if isinstance(value, tuple):
        values = sequence(value, location)
        if all(isinstance(item, str) for item in values):
            return tuple(text(item, location) for item in values)
    raise PlainEDAError(
        "INVALID_RULE_TYPE", "Rule values must be scalars or string arrays.", location
    )


def _validate_value(
    spec: ConstraintRuleSpec, value: Scalar | tuple[str, ...], location: str
) -> None:
    if spec.value_type is RuleType.LENGTH:
        if isinstance(value, bool) or not isinstance(value, int | Decimal):
            raise PlainEDAError(
                "INVALID_RULE_TYPE", "A length rule needs an exact numeric value.", location
            )
        number(value)
        if spec.unit != "design":
            raise PlainEDAError(
                "INVALID_RULE_UNIT", "Length rules must use the design unit.", location
            )
        return
    if spec.value_type is RuleType.INTEGER:
        if type(value) is not int or value < 0:
            raise PlainEDAError(
                "INVALID_RULE_TYPE", "A count rule needs a non-negative integer.", location
            )
        return
    if spec.value_type is RuleType.BOOLEAN:
        if not isinstance(value, bool):
            raise PlainEDAError(
                "INVALID_RULE_TYPE", "A Boolean rule needs true or false.", location
            )
        return
    if spec.value_type is RuleType.ENUM:
        if not isinstance(value, str) or value not in spec.choices:
            raise PlainEDAError(
                "INVALID_RULE_TYPE", "Rule value is outside the profiled enumeration.", location
            )
        return
    if spec.value_type is RuleType.ORDERED_PADSTACK_LIST:
        if not isinstance(value, tuple) or any(not item.strip() for item in value):
            raise PlainEDAError(
                "INVALID_RULE_TYPE",
                "Via rules require an ordered list of padstack names.",
                location,
            )
        return
    if spec.value_type is RuleType.STRING:
        if not isinstance(value, str) or not value.strip():
            raise PlainEDAError(
                "INVALID_RULE_TYPE",
                "A string rule needs a nonempty string value.",
                location,
            )
        return
    raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Rule value type is unclassified.", location)
