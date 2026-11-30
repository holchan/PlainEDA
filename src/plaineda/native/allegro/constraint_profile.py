"""Allegro rule routes joined to the portable CSet catalog by semantic key."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from plaineda.core.constraints import ConstraintRuleSpec, RuleCatalog, RuleScope
from plaineda.core.constraints import cset_catalog as source_catalog
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, load, sequence, table, text


@dataclass(frozen=True)
class NativeRuleSpec(ConstraintRuleSpec):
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


@dataclass(frozen=True)
class NativeRuleCatalog(RuleCatalog):
    rules: tuple[NativeRuleSpec, ...]

    def find(self, family: str, name: str) -> NativeRuleSpec:
        source_catalog().find(family, name)
        for rule in self.rules:
            if (rule.family, rule.name) == (family, name):
                return rule
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_RULE_UNMAPPED",
            "No Allegro route for this source rule.",
            f"csets.{family}.rules.{name}",
        )


def catalog_from_data(document: Table) -> NativeRuleCatalog:
    if document.get("schema") != "plaineda/allegro-constraint-defaults/1":
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE", "Unknown Allegro constraint profile schema."
        )
    rules: list[NativeRuleSpec] = []
    seen: set[tuple[str, str]] = set()
    for raw in sequence(document.require("rules")):
        row = table(raw)
        mapping_fields = {"family", "name"} | (
            NativeRuleSpec.__dataclass_fields__.keys()
            - ConstraintRuleSpec.__dataclass_fields__.keys()
        )
        if any(key not in mapping_fields for key, _ in row.entries):
            raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Unknown Allegro mapping field.")
        family, name = text(row.require("family")), text(row.require("name"))
        key = (family, name)
        if key in seen:
            raise PlainEDAError("INVALID_CONSTRAINT_PROFILE", "Duplicate Allegro rule mapping.")
        seen.add(key)
        try:
            source = source_catalog().find(family, name)
        except PlainEDAError as exc:
            raise PlainEDAError(
                "INVALID_CONSTRAINT_PROFILE", "Unknown Allegro rule mapping.", f"{family}.{name}"
            ) from exc

        def optional_text(key: str, default: str = "", row: Table = row) -> str:
            return text(row.get(key, default))

        def optional_sequence(key: str, row: Table = row) -> tuple[str, ...]:
            return tuple(text(item) for item in sequence(row.get(key, ())))

        rule = NativeRuleSpec(
            source.family,
            source.name,
            source.scope,
            source.value_type,
            source.unit,
            source.evidence,
            source.eligible_layers,
            source.choices,
            optional_text("native_name"),
            optional_text("native_family"),
            optional_text("query_api"),
            optional_text("setter_api"),
            optional_text("api_layer"),
            optional_sequence("verified_contexts"),
            optional_sequence("unverified_contexts"),
            optional_text("nullability", "uncharacterized"),
            optional_sequence("special_values"),
            optional_text("special_values_status", "uncharacterized"),
            optional_text("side_effects_status", "uncharacterized"),
            optional_text("profile_default"),
            optional_text("empty_list_strategy"),
            optional_text("member_list_api"),
            optional_text("member_delete_api"),
        )
        if (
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

        rules.append(rule)
    return NativeRuleCatalog(text(document.require("profile")), tuple(rules))


@lru_cache(maxsize=1)
def cset_catalog() -> NativeRuleCatalog:
    path = Path(__file__).parent / "profiles/constraints-25.1-s010.toml"
    try:
        return catalog_from_data(load(path))
    except OSError as exc:
        raise PlainEDAError(
            "NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE",
            "Allegro constraint profile is missing.",
            str(path),
        ) from exc
