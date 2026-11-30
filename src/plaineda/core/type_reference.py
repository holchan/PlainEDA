"""Cycle-safe authored type graphs derived from typed models and codec projections.

Dataclass fields and defaults remain model authority. Domains specify only source
projections that differ from Python representation, such as flattened presentation.
No runtime value or replacement source identity is retained here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import MISSING, fields, is_dataclass
from decimal import Decimal
from enum import Enum
from types import UnionType
from typing import Union, cast, get_args, get_origin, get_type_hints

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table, text
from plaineda.core.geometry import Point
from plaineda.core.source_reference import Contract, Field


def node(kind: str, **attributes: object) -> Table:
    return table(freeze({"kind": kind, **attributes}))


def reference(name: str) -> Table:
    return Table((("ref", name),))


def project_field(member: Field) -> Table:
    """Return one field descriptor with its structural authored type."""
    structure = member.structure
    if structure is None:
        item = (
            (
                node(member.items)
                if member.items in {"string", "integer", "boolean", "decimal", "point"}
                else reference(member.items)
            )
            if member.items
            else None
        )
        structure = (
            node("array", items=item)
            if member.kind == "array"
            else reference(member.items)
            if member.kind == "table" and member.items
            else node(member.kind)
        )
    return member.document().with_field("type", structure)


def encoded(value: object) -> Value:
    if isinstance(value, Enum):
        return encoded(value.value)
    if isinstance(value, Point):
        return value.x, value.y
    if isinstance(value, Table | str | bool | int | Decimal):
        return value
    if isinstance(value, tuple):
        return tuple(encoded(item) for item in cast(tuple[object, ...], value))
    if is_dataclass(value) and not isinstance(value, type):
        return Table(
            tuple(
                sorted(
                    (field.name.rstrip("_"), encoded(getattr(value, field.name)))
                    for field in fields(value)
                )
            )
        )
    raise PlainEDAError(
        "REFERENCE_DEFAULT_UNSUPPORTED", "Default has no authored encoding.", type(value).__name__
    )


class TypeGraph:
    """Finite record registry; references retain sharing and make cycles explicit."""

    def __init__(self, contracts: tuple[Contract, ...], aliases: dict[type, str]):
        self.contracts = contracts
        self.aliases = aliases
        self.records: dict[str, Table] = {}
        self.overrides: dict[tuple[str, str], Field] = {}
        self.omitted: dict[str, frozenset[str]] = {}
        self.tags: dict[str, str] = {}
        self.special: dict[type, Table] = {}
        self.keys: dict[tuple[str, str], str] = {}

    def annotation(self, selected: object) -> Table:
        primitives = {str: "string", bool: "boolean", int: "integer", Decimal: "decimal"}
        for primitive, kind in primitives.items():
            if selected is primitive:
                return node(kind)
        if selected is Point:
            return node("point", items=node("decimal"), length=2)
        if selected is Table:
            return node("map", values=node("string"))
        if isinstance(selected, type) and selected in self.special:
            return self.special[selected]
        origin, args = get_origin(selected), get_args(selected)
        if origin is tuple:
            if len(args) == 2 and args[1] is Ellipsis:
                return node("array", items=self.annotation(args[0]))
            return node("tuple", items=tuple(self.annotation(item) for item in args))
        if origin in (UnionType, Union):
            variants = tuple(self.annotation(item) for item in args if item is not type(None))
            return variants[0] if len(variants) == 1 else node("union", variants=variants)
        if isinstance(selected, type) and issubclass(selected, Enum):
            return node("string", choices=tuple(encoded(item) for item in selected))
        if isinstance(selected, type) and is_dataclass(selected):
            name = self.aliases.get(selected, selected.__name__)
            if name not in {contract.schema for contract in self.contracts}:
                self.model(selected)
            return reference(name)
        raise PlainEDAError(
            "REFERENCE_TYPE_UNSUPPORTED",
            "Register the authored projection.",
            str(cast(object, selected)),
        )

    def model(self, selected: type) -> None:
        name = self.aliases.get(selected, selected.__name__)
        if name in self.records:
            return
        self.records[name] = Table()  # Reserve before following recursive type edges.
        hints = get_type_hints(selected)
        result: list[Field] = []
        for field in fields(selected):
            if field.name in self.omitted.get(name, frozenset()):
                continue
            override = self.overrides.get((name, field.name))
            if override is not None:
                result.append(override)
                continue
            default = field.default
            if default is MISSING and field.default_factory is not MISSING:
                default = field.default_factory()
            required = default is MISSING
            result.append(
                Field(
                    field.name.rstrip("_"),
                    "value",
                    required,
                    default=encoded(default)
                    if default is not MISSING and default is not None
                    else None,
                    policy="inherit if absent" if default is None else "deterministic",
                    structure=self.annotation(hints[field.name]),
                    key=self.keys.get((name, field.name), ""),
                )
            )
        if name in self.tags:
            result.insert(
                0, Field("type", "string", True, structure=node("string", const=self.tags[name]))
            )
        self.record(name, tuple(result))

    def record(self, name: str, members: tuple[Field, ...], **metadata: object) -> None:
        if len({member.name for member in members}) != len(members):
            raise PlainEDAError(
                "DUPLICATE_SOURCE_FIELD", "An authored projection repeats a field.", name
            )
        self.records[name] = table(
            freeze(
                {
                    "kind": "record",
                    "name": name,
                    "fields": tuple(project_field(member) for member in members),
                    **metadata,
                }
            )
        )

    def field(self, member: Field) -> Table:
        return project_field(member)

    def reachable(self, roots: Iterable[str]) -> dict[str, Table]:
        """Return the definitions reachable from the named graph roots."""
        found: set[str] = set()

        def walk(value: Value) -> None:
            if isinstance(value, Table):
                target = (
                    value.get("ref")
                    if {key for key, _ in value.entries} <= {"ref", "relationships"}
                    else None
                )
                if target is not None:
                    name = text(target)
                    if name in found:
                        return
                    if name not in self.records:
                        raise PlainEDAError(
                            "REFERENCE_TYPE_MISSING", "Unregistered authored type.", name
                        )
                    found.add(name)
                    walk(self.records[name])
                    return
                for _, child in value.entries:
                    walk(child)
            elif isinstance(value, tuple):
                for child in sequence(value):
                    walk(child)

        for root in roots:
            if root not in self.records:
                raise PlainEDAError(
                    "REFERENCE_TYPE_MISSING", "Unregistered authored type.", root
                )
            if root not in found:
                found.add(root)
                walk(self.records[root])
        return {name: self.records[name] for name in sorted(found)}

    def export(self, root: Contract) -> Table:
        for contract in self.contracts:
            self.record(contract.schema, contract.fields, natural_key=contract.natural_key)
        self.check()
        return (
            root.document()
            .with_field("fields", tuple(self.field(member) for member in root.fields))
            .with_field("types", Table(tuple(sorted(self.records.items()))))
            .with_field("type_graph_format", "plaineda/type-reference/1")
        )

    def check(self) -> None:
        def walk(value: Value) -> None:
            if isinstance(value, Table):
                target = (
                    value.get("ref")
                    if {key for key, _ in value.entries} <= {"ref", "relationships"}
                    else None
                )
                if target is not None and text(target) not in self.records:
                    raise PlainEDAError(
                        "REFERENCE_TYPE_MISSING", "Unregistered authored type.", text(target)
                    )
                for key, child in value.entries:
                    if key != "default":
                        walk(child)
            elif isinstance(value, tuple):
                for child in sequence(value):
                    walk(child)

        for value in self.records.values():
            if value.get("kind") not in {"record", "union"}:
                raise PlainEDAError("REFERENCE_TYPE_INCOMPLETE", "An authored type is incomplete.")
            walk(value)
