"""Constraint definitions and assignments keep their semantic ownership explicit."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from plaineda.core.constraints import (
    AnalysisMode as Mode,
)
from plaineda.core.constraints import (
    ConstraintRule,
    CSet,
    CSetLayerGroup,
    RuleCatalog,
    catalog_from_data,
    csets_document,
    csets_from_document,
    normalize_csets,
)
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Scalar, Table, freeze, load, sequence, table, text
from plaineda.core.values import EntityId
from plaineda.footprint.schema import validate
from plaineda.footprint.text import source_target, target_document

LEGACY_SCHEMA = "plaineda/footprint-constraints/1"
CONSTRAINTS_SCHEMA = "plaineda/constraints/1"


@lru_cache(maxsize=1)
def cset_catalog() -> RuleCatalog:
    path = Path(__file__).parents[1] / "native/allegro/profiles/constraints-25.1-s010.toml"
    try:
        return catalog_from_data(load(path))
    except OSError as exc:
        raise PlainEDAError(
            "PROFILE_UNAVAILABLE", "Constraint rule profile is missing.", str(path)
        ) from exc


@dataclass(frozen=True)
class Value:
    name: str
    value: Scalar
    layer: str = ""

    def document(self) -> Table:
        result = table(freeze({"name": self.name, "value": self.value}))
        return result.with_field("layer", self.layer) if self.layer else result


@dataclass(frozen=True)
class Definition:
    id: EntityId
    family: str
    name: str
    values: tuple[Value, ...] = ()
    locked: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "values", tuple(sorted(self.values, key=lambda value: (value.layer, value.name)))
        )

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    "id": self.id.value,
                    "family": self.family,
                    "name": self.name,
                }
            )
        ).with_field("values", tuple(item.document() for item in self.values))
        return result.with_field("locked", True) if self.locked else result


@dataclass(frozen=True)
class Assignment:
    target: str
    definition: EntityId

    def document(self) -> Table:
        return table(
            freeze({"target": target_document(self.target), "set": self.definition.value})
        )


@dataclass(frozen=True)
class Constraints:
    definitions: tuple[Definition, ...] = ()
    assignments: tuple[Assignment, ...] = ()
    modes: tuple[Mode, ...] = ()
    csets: tuple[CSet, ...] = ()
    source_schema: str = LEGACY_SCHEMA

    def __post_init__(self) -> None:
        if self.source_schema not in {LEGACY_SCHEMA, CONSTRAINTS_SCHEMA}:
            raise PlainEDAError("UNKNOWN_SCHEMA", "Unknown constraints source schema.")
        if self.source_schema == CONSTRAINTS_SCHEMA and (
            self.definitions or self.assignments or self.modes
        ):
            raise PlainEDAError(
                "MIXED_CONSTRAINT_SCHEMAS",
                "CSet v1 source cannot carry legacy sets, assignments or modes.",
            )
        if self.source_schema == LEGACY_SCHEMA and self.csets:
            raise PlainEDAError(
                "MIXED_CONSTRAINT_SCHEMAS", "CSet v1 data requires plaineda/constraints/1."
            )
        identities = {item.id for item in self.definitions}
        if len(identities) != len(self.definitions) or len(
            {(item.family, item.name.casefold()) for item in self.definitions}
        ) != len(self.definitions):
            raise PlainEDAError("CONSTRAINT_ID_CONFLICT", "Constraint definitions are duplicated.")
        for item in self.definitions:
            if (
                not item.name
                or item.name != item.name.upper()
                or any(ord(c) < 32 for c in item.name)
            ):
                raise PlainEDAError("INVALID_CONSTRAINT_NAME", "Use an uppercase constraint name.")
            if len(
                {(value.layer.casefold(), value.name.casefold()) for value in item.values}
            ) != len(item.values):
                raise PlainEDAError(
                    "CONSTRAINT_VALUE_CONFLICT", "Constraint values are duplicated."
                )
        if any(item.definition not in identities for item in self.assignments):
            raise PlainEDAError("CONSTRAINT_REFERENCE_MISSING", "Assignment definition is missing.")
        families = {item.id: item.family for item in self.definitions}
        if len({(item.target, families[item.definition]) for item in self.assignments}) != len(
            self.assignments
        ):
            raise PlainEDAError(
                "CONSTRAINT_ASSIGNMENT_CONFLICT", "A target has duplicate family assignments."
            )
        if len({(item.family, item.name.casefold()) for item in self.modes}) != len(self.modes):
            raise PlainEDAError("CONSTRAINT_MODE_CONFLICT", "Constraint modes are duplicated.")
        object.__setattr__(
            self,
            "definitions",
            tuple(sorted(self.definitions, key=lambda item: (item.family, item.name))),
        )
        object.__setattr__(
            self, "modes", tuple(sorted(self.modes, key=lambda item: (item.family, item.name)))
        )
        object.__setattr__(
            self,
            "assignments",
            tuple(
                sorted(self.assignments, key=lambda item: (item.target, families[item.definition]))
            ),
        )
        keys = {(item.family, item.name.casefold()) for item in self.csets}
        if len(keys) != len(self.csets):
            raise PlainEDAError("CSET_KEY_CONFLICT", "CSet names must be unique per family.")
        object.__setattr__(
            self, "csets", tuple(sorted(self.csets, key=lambda item: (item.family, item.name)))
        )

    def document(self) -> Table:
        if self.source_schema == CONSTRAINTS_SCHEMA:
            return csets_document(self.csets)
        return Table(
            (
                ("assignments", tuple(item.document() for item in self.assignments)),
                ("modes", tuple(item.document() for item in self.modes)),
                ("schema", LEGACY_SCHEMA),
                ("sets", tuple(item.document() for item in self.definitions)),
            )
        )

    def to_cset_v1(
        self,
        *,
        layers: tuple[str, ...],
        eligible_layers: tuple[str, ...],
    ) -> "Constraints":
        """Explicitly migrate representable legacy definitions to CSet/1.

        Ordinary legacy reads stay in their original schema. Assignments and
        checker modes have no CSet/1 owner in this model, so migration refuses
        them instead of silently dropping their state.
        """
        if self.source_schema == CONSTRAINTS_SCHEMA:
            return self
        if self.assignments:
            raise PlainEDAError(
                "LEGACY_CSET_MIGRATION_UNSUPPORTED",
                "Legacy constraint assignments have no lossless CSet/1 mapping.",
                "assignments",
                "Preserve the legacy source until its target owner has an explicit CSet/1 mapping.",
            )
        if self.modes:
            raise PlainEDAError(
                "LEGACY_CSET_MIGRATION_UNSUPPORTED",
                "Legacy constraint modes have no lossless CSet/1 mapping.",
                "modes",
                "Preserve the legacy source until checker mode has an explicit CSet/1 owner.",
            )

        family_names = {
            "physical": "physical",
            "spacing": "spacing",
            "samenet": "same_net",
            "same_net": "same_net",
            "electrical": "electrical",
        }
        csets: list[CSet] = []
        for index, definition in enumerate(self.definitions):
            family = family_names.get(definition.family.casefold())
            if family is None:
                raise PlainEDAError(
                    "UNSUPPORTED_CSET_FAMILY",
                    f"Legacy family {definition.family!r} has no CSet/1 owner mapping.",
                    f"sets[{index}].family",
                )
            common_rules: list[ConstraintRule] = []
            layer_rules: dict[str, list[ConstraintRule]] = {}
            for value in definition.values:
                rule = ConstraintRule(value.name, value.value)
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
                        CSetLayerGroup((layer,), tuple(rules))
                        for layer, rules in layer_rules.items()
                    ),
                    definition.locked,
                )
            )

        catalog = cset_catalog()
        normalized = normalize_csets(
            csets_document(tuple(csets)),
            catalog,
            layers=layers,
            eligible_layers=eligible_layers,
        )
        return Constraints(
            csets=tuple(item.source for item in normalized),
            source_schema=CONSTRAINTS_SCHEMA,
        )

    @classmethod
    def read(
        cls,
        document: Table,
        *,
        layers: tuple[str, ...] = ("TOP", "BOTTOM"),
        eligible_layers: tuple[str, ...] | None = None,
    ) -> "Constraints":
        validate(document)
        if document.get("schema") == CONSTRAINTS_SCHEMA:
            return cls(
                csets=csets_from_document(
                    document,
                    cset_catalog(),
                    layers=layers,
                    eligible_layers=eligible_layers,
                ),
                source_schema=CONSTRAINTS_SCHEMA,
            )

        def scalar(row: Table) -> Scalar:
            value = row.require("value")
            if isinstance(value, Table | tuple):
                raise PlainEDAError(
                    "INVALID_CONSTRAINT_VALUE", "A constraint value must be scalar."
                )
            return value

        definitions: list[Definition] = []
        for raw in sequence(document.require("sets")):
            row = table(raw)
            locked = row.get("locked", False)
            assert isinstance(locked, bool)
            definitions.append(
                Definition(
                    EntityId(text(row.require("id"))),
                    text(row.require("family")),
                    text(row.require("name")),
                    tuple(
                        Value(text(item.require("name")), scalar(item), text(item.get("layer", "")))
                        for raw_value in sequence(row.require("values"))
                        if (item := table(raw_value))
                    ),
                    locked,
                )
            )
        assignments = tuple(
            Assignment(source_target(row.require("target")), EntityId(text(row.require("set"))))
            for raw in sequence(document.require("assignments"))
            if (row := table(raw))
        )
        modes = tuple(
            Mode(text(row.require("family")), text(row.require("name")), scalar(row))
            for raw in sequence(document.require("modes"))
            if (row := table(raw))
        )
        return cls(tuple(definitions), assignments, modes)
