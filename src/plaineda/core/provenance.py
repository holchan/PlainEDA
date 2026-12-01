"""Explain a selected value using the already resolved source relationships."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.composition import (
    Composition,
    Edit,
    EditKind,
    Origin,
    Source,
    field_part,
    lookup,
    mapped_source_path,
    selector_parts,
)
from plaineda.core.composition import relationship as is_relationship
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, table
from plaineda.core.source_graph import (
    Compose,
    File,
    ImportedOrigin,
    Inline,
    Ref,
    SourceGraph,
    source,
)
from plaineda.core.source_graph import Source as SourceRelationship


@dataclass(frozen=True)
class Provenance:
    category: str
    source: str = ""
    field: tuple[str, ...] = ()
    operation: int | None = None
    line: int | None = None
    declaration: tuple[str, ...] = ()

    def document(self) -> Table:
        value = table(freeze({"category": self.category, "field": ".".join(self.field)}))
        if self.source:
            value = value.with_field("source", self.source)
        if self.operation is not None:
            value = value.with_field("operation", self.operation)
        if self.line is not None:
            value = value.with_field("line", self.line)
        return value


def composed(
    origins: tuple[Origin, ...],
    path: tuple[str, ...],
    owner: Path,
    operations: Composition,
    *,
    source_origin: Callable[[Origin, Source], tuple[Provenance, ...]] | None = None,
    declaration_prefix: tuple[str, ...] = (),
) -> tuple[Provenance, ...]:
    def reset(origin: Origin) -> bool:
        if origin.source == "blank":
            return True
        if origin.source not in {"local", str(owner)} or origin.operation >= len(
            operations.operations
        ):
            return False
        operation = operations.operations[origin.operation]
        return isinstance(operation, Edit) and operation.kind is EditKind.DEFAULT

    def semantic(parts: tuple[str, ...]) -> tuple[tuple[str, str, str], ...]:
        result: list[tuple[str, str, str]] = []
        for name, selector in map(field_part, parts):
            result.append(("field", name, ""))
            if selector:
                key, explicit, value = selector_parts(selector)
                result.append(("selector", key if explicit else "id", value))
        return tuple(result)

    selected_path = semantic(path)

    def overlaps(origin: Origin) -> bool:
        authored = semantic(origin.path)
        return (
            authored[: len(selected_path)] == selected_path
            or selected_path[: len(authored)] == authored
        )

    result: list[Provenance] = []
    for origin in origins:
        if origin.operation >= len(operations.operations) or not overlaps(origin):
            continue
        operation = operations.operations[origin.operation]
        if isinstance(operation, Source) and origin.document is not None and source_origin:
            if lookup(origin.document, path) is not None:
                result.extend(source_origin(origin, operation))
            continue
        is_default = reset(origin)
        result.append(
            Provenance(
                "default/derived"
                if is_default
                else "compose-edit"
                if origin.source in {"local", str(owner)}
                else "compose-source",
                origin.default_source
                if is_default
                else str(owner)
                if origin.source == "local"
                else origin.source,
                origin.path,
                origin.operation,
                declaration=(*declaration_prefix, *origin.declaration)
                if origin.declaration
                else (),
            )
        )
    return tuple(result)


def explain(
    graph: SourceGraph,
    document: Table,
    path: tuple[str, ...],
    owner: Path,
    *,
    category: str = "inline",
) -> tuple[Provenance, ...]:
    """Follow authored File/Ref boundaries; absence in authored data means model default.

    The caller first checks the field against the validated resolved view. This query
    never treats an arbitrary missing field as a default, and never guesses ownership
    from folder placement or equal values in unrelated files.
    """
    graph.snapshot().verify()

    def walk(
        current: Value | SourceRelationship,
        remaining: tuple[str, ...],
        context: Path,
        relationship: str,
        local: tuple[str, ...] = (),
        active: tuple[tuple[Path, tuple[str, ...]], ...] = (),
    ) -> tuple[Provenance, ...]:
        if isinstance(current, Inline):
            current = current.document
        if isinstance(current, File | Ref | Compose):
            selected = current
        elif isinstance(current, Table):
            selected = source(current) if is_relationship(current) else Inline(current)
        else:
            return (Provenance(relationship, str(context), local),)
        if isinstance(selected, File | Ref):
            target = graph.locator(
                selected.locator,
                graph.owner(current, context) if isinstance(current, Table) else context,
            )
            selection = (target, selected.section)
            if selection in active:
                raise PlainEDAError(
                    "DEPENDENCY_CYCLE", "A provenance source contains a cycle.", str(target)
                )
            raw = graph.document(target)
            return walk(
                raw,
                (*selected.section, *remaining),
                target,
                "owned-file" if isinstance(selected, File) else "shared-ref",
                (),
                (*active, selection),
            )
        if isinstance(selected, Compose):
            resolved, origins = graph.composition_resolution(selected, context)

            def imported(origin: Origin, operation: Source) -> tuple[Provenance, ...]:
                source_path = mapped_source_path(remaining, origin.source_paths)
                target = (
                    origin.target
                    if isinstance(origin, ImportedOrigin)
                    else Ref(
                        operation.reference, operation.identity, operation.schema, operation.section
                    )
                )
                declared = walk(
                    target,
                    source_path,
                    origin.source_owner or context,
                    "compose-source",
                    active=active,
                )
                final = declared[-1]
                imported = Provenance(
                    "compose-source",
                    final.source,
                    final.field,
                    origin.operation,
                )
                if final.category == "default/derived":
                    return (
                        imported,
                        *declared,
                    )
                if final.category in {"compose-edit", "compose-source"}:
                    return (imported, *declared)
                return (*declared, imported)

            result = composed(
                origins,
                remaining,
                context,
                selected.operations,
                source_origin=imported,
                declaration_prefix=local,
            )
            # Resolve nested boundaries even when composition history is available;
            # a later File/Ref target must still belong to the guarded closure.
            nested = walk(resolved, remaining, context, relationship, local, active)
            if result:
                return result
            if selected.blank.entries:
                return walk(selected.blank, remaining, context, relationship, local, active)
            return nested
        if selected.document is not current:
            return walk(
                selected.document, remaining, context, relationship, (*local, "inline"), active
            )
        current = selected.document
        if not remaining:
            return (Provenance(relationship, str(context), local),)
        part, *rest = remaining
        child = lookup(current, (part,))
        # Expected-ID selectors are optional on owned/shared declarations. Resolve
        # their semantic key from the already consumed child rather than requiring
        # redundant IDs in authored relationship records.
        name, selector = field_part(part)
        if child is None and selector:
            rows = current.get(name)
            matches: list[Table] = []
            if isinstance(rows, tuple):
                for row in rows:
                    if isinstance(row, Table) and is_relationship(row) and row.get("id") is None:
                        resolved = graph.resolve_table(source(row), owner=graph.owner(row, context))
                        if lookup(Table(((name, (resolved,)),)), (part,)) is not None:
                            matches.append(row)
            if len(matches) > 1:
                raise PlainEDAError(
                    "DUPLICATE_ID", "A selector matches multiple source keys.", part
                )
            child = matches[0] if matches else None
        if child is None:
            return (Provenance("default/derived", field=(*local, *remaining)),)
        context = graph.field_owner(current, name, context)
        if not rest and not isinstance(child, Table):
            return (Provenance(relationship, str(context), (*local, part)),)
        return walk(child, tuple(rest), context, relationship, (*local, part), active)

    result = walk(document, path, owner.resolve(), category)
    graph.snapshot().verify()
    return result
