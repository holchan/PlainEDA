"""Resolve composed documents while retaining each declared asset's locator owner."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from plaineda.core.composition import (
    Composition,
    Edit,
    EditKind,
    Origin,
    instructions,
    lookup,
    resolve,
)
from plaineda.core.composition import Source as Overlay
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, sequence, table, text
from plaineda.core.source_graph import (
    Compose,
    File,
    ImportedOrigin,
    Inline,
    Ref,
    Source,
    SourceGraph,
    source,
)


@dataclass(frozen=True)
class SourceDocument:
    document: Table
    path: Path | None
    resources: tuple[tuple[str, Path], ...] = ()
    origins: tuple[Origin, ...] = ()


Locator = Callable[[str, Path], tuple[Source | Path, Path]]


def resource_key(row: Table) -> str:
    """Select an explicit resource key; domains validate its vocabulary and uniqueness."""
    if row.get("id") is not None:
        return text(row.require("id"))
    if row.get("layer") is not None:
        return text(row.require("layer"))
    if row.get("role") in {"SHAPE", "FLASH"} and row.get("name") is not None:
        return f"padmasters[name={text(row.require('name'))},role={text(row.require('role'))}]"
    return text(row.require("layer"))


def resolve_document(
    graph: SourceGraph,
    selected: Source | Path,
    blank: Table,
    *,
    owner: Path,
    resource_field: str = "",
    locator: Locator | None = None,
    active: tuple[tuple[Path, tuple[str, ...]], ...] = (),
    relationship: str = "",
) -> SourceDocument:
    """Resolve source mechanics once in Core; domains validate the resulting typed state."""
    if len(active) > 128:
        raise PlainEDAError("DEPENDENCY_DEPTH", "Document source chain exceeds 128 levels.")
    path: Path | None = None
    entry_path = graph.physical(selected) if isinstance(selected, Path) else None
    if isinstance(selected, Path):
        selected = Ref(str(entry_path))
    if isinstance(selected, File | Ref):
        path = entry_path if entry_path is not None else graph.locator(selected.locator, owner)
        graph.record(
            str(owner) if owner != path else "root",
            str(path),
            relationship
            or (
                "root"
                if entry_path is not None
                else "file"
                if isinstance(selected, File)
                else "ref"
            ),
        )
        selection = (path, selected.section)
        if selection in active:
            raise PlainEDAError(
                "DEPENDENCY_CYCLE",
                " → ".join(
                    str(path) + ("#" + ".".join(section) if section else "")
                    for path, section in (*active, selection)
                ),
            )
        document = graph.document(path)
        if selected.section:
            root = graph.resolve_table(path)
            if selected.identity and root.get("id") != selected.identity:
                raise PlainEDAError(
                    "REFERENCE_ID_MISMATCH", "Wrong referenced identity.", str(path)
                )
            if selected.schema and root.get("schema") != selected.schema:
                raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Wrong referenced schema.", str(path))
            document = table(lookup(root, selected.section), ".".join(selected.section))
        result = resolve_document(
            graph,
            source(document),
            blank,
            owner=graph.owner(document, path),
            resource_field=resource_field,
            locator=locator,
            active=(*active, selection),
        )
        if (
            not selected.section
            and selected.identity
            and result.document.get("id") != selected.identity
        ):
            raise PlainEDAError("REFERENCE_ID_MISMATCH", "Wrong referenced identity.", str(path))
        if (
            not selected.section
            and selected.schema
            and result.document.get("schema") != selected.schema
        ):
            raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Wrong referenced schema.", str(path))
        return SourceDocument(result.document, path, result.resources, result.origins)
    seed: SourceDocument | None = None
    if isinstance(selected, Inline):
        raw = selected.document
        if raw.get("schema") == "plaineda/composition/1":
            stream = instructions(raw)
        else:
            if raw.get("schema") != blank.get("schema"):
                raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Wrong document schema.", str(owner))
            stream = Composition(
                (
                    Overlay(text(raw.get("source", ""))),
                    *(
                        Edit(EditKind.SET, (key,), value)
                        for key, value in raw.without("schema", "source").entries
                    ),
                )
            )
    else:
        if selected.domain and blank.get("schema") != f"plaineda/footprint-{selected.domain}/1":
            raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Composition selects another domain.")
        stream = selected.operations
        if selected.blank.entries:
            seed = resolve_document(
                graph,
                source(selected.blank),
                blank,
                owner=graph.owner(selected.blank, owner),
                resource_field=resource_field,
                locator=locator,
                active=active,
            )
    result = blank
    resources: dict[str, Path] = {}
    origins: list[Origin] = []
    if seed is not None:
        blank = seed.document
        result = blank
        resources.update(seed.resources)
        origins.extend(seed.origins)
    blank_resources = tuple(resources.items())
    provided: list[tuple[SourceDocument, Source, Path]] = []

    def resource_path(item: Table) -> Path:
        fields = {key for key in ("file", "ref") if item.get(key) is not None}
        if len(fields) != 1 or "ref" in fields and resource_field != "documents":
            raise PlainEDAError(
                "INVALID_RESOURCE_RELATION",
                "Declare exactly one owned file or shared artwork ref.",
                str(owner),
            )
        key = next(iter(fields))
        locator_value = text(item.require(key))
        if key == "file":
            File(locator_value)
        context = graph.field_owner(item, key, owner)
        path = graph.locator(locator_value, context)
        graph.record(str(context), str(path), "asset" if resource_field == "models" else key)
        return path

    def provider_operation(operation: Overlay) -> Table:
        value = operation.reference
        target, context = locator(value, owner) if locator is not None else (Ref(value), owner)
        if isinstance(target, Path):
            target = Ref(
                str(target.resolve()), operation.identity, operation.schema, operation.section
            )
        elif isinstance(target, Ref):
            target = replace(
                target,
                identity=operation.identity or target.identity,
                schema=operation.schema or target.schema,
                section=operation.section or target.section,
            )
        document = resolve_document(
            graph,
            target,
            blank,
            owner=context,
            resource_field=resource_field,
            locator=locator,
            active=active,
            relationship="compose",
        )
        provided.append((document, target, context))
        return document.document

    local_origins: list[Origin] = []
    for ordinal, operation in enumerate(stream.operations):
        provided.clear()
        resolved = graph.compose(
            Composition((operation,)),
            blank,
            lambda value: provider_operation(Overlay(value)),
            initial=result,
            source_provider=provider_operation,
            owner=owner,
        )
        result = resolved.document
        for document, _, _ in provided:
            origins.extend(document.origins)
        origins.extend(
            Origin(
                item.path,
                str(owner) if item.source == "local" else item.source,
                ordinal,
                item.default_source,
            )
            for item in resolved.origins
        )
        for item in resolved.origins:
            if provided:
                _, target, context = provided[-1]
                local_origins.append(
                    ImportedOrigin(
                        item.path,
                        item.source,
                        ordinal,
                        document=item.document,
                        source_paths=item.source_paths,
                        source_owner=context,
                        target=target,
                    )
                )
            else:
                local_origins.append(replace(item, operation=ordinal))
        if not resource_field:
            continue
        if isinstance(operation, Overlay):
            if not operation.reference:
                resources.clear()
                resources.update(blank_resources)
            elif provided:
                document = provided[-1][0]

                def imported_document(
                    _: str | Overlay, selected: SourceDocument = document
                ) -> Table:
                    return selected.document

                projected = resolve(
                    Composition((operation,)),
                    Table(),
                    imported_document,
                    source_provider=imported_document,
                ).document
                known = dict(document.resources)
                for row in sequence(projected.get(resource_field, ())):
                    item = table(row)
                    if item.get("file") is not None or item.get("ref") is not None:
                        identity = resource_key(item)
                        resources[identity] = known[identity]
        elif operation.path[0] == resource_field:
            resources = (
                dict(blank_resources)
                if operation.kind is EditKind.DEFAULT
                else {
                    resource_key(table(row)): resource_path(table(row))
                    for row in sequence(result.get(resource_field, ()))
                }
            )
        elif operation.path[0].startswith(resource_field + "["):
            resources = {
                resource_key(table(row)): resource_path(table(row))
                for row in sequence(result.get(resource_field, ()))
            }
    result = result.with_field("schema", blank.require("schema"))
    bindings = (
        tuple(
            (resource_key(table(row)), resources[resource_key(table(row))])
            for row in sequence(result.get(resource_field, ()))
        )
        if resource_field
        else ()
    )
    if isinstance(selected, Compose):
        graph.record_composition(selected, owner, result, tuple(local_origins))
    return SourceDocument(result, path, bindings, tuple(origins))
