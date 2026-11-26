"""Apply ordered sources and explicit edits with provenance and cycle detection."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, digest, sequence, table, text


class EditKind(Enum):
    SET = "set"
    DELETE = "delete"
    DEFAULT = "default"


@dataclass(frozen=True)
class Edit:
    kind: EditKind
    path: tuple[str, ...]
    value: Value | None = None

    def __post_init__(self) -> None:
        if not self.path or any(not part for part in self.path):
            raise PlainEDAError("INVALID_EDIT_PATH", "An edit requires a nonempty field path.")
        if (self.kind is EditKind.SET) != (self.value is not None):
            raise PlainEDAError("INVALID_EDIT", "Only a set operation carries a value.")


@dataclass(frozen=True)
class Source:
    reference: str
    include: tuple[tuple[str, ...], ...] = ()
    exclude: tuple[tuple[str, ...], ...] = ()
    identity: str = ""
    schema: str = ""
    section: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.reference and (
            self.include or self.exclude or self.identity or self.schema or self.section
        ):
            raise PlainEDAError(
                "INVALID_BLANK_FILTER", "Blank resets the whole section and cannot be filtered."
            )
        if any(
            not path or any(not part for part in path) for path in (*self.include, *self.exclude)
        ):
            raise PlainEDAError("INVALID_FILTER", "Filters require nonempty field paths.")


Operation = Edit | Source


def field_path(value: str) -> tuple[str, ...]:
    """Read dotted fields with optional stable-ID selectors, including dots inside IDs."""
    result: list[str] = []
    start = 0
    in_quote = False
    escape = False
    in_selector = False
    bracket_depth = 0

    for i, char in enumerate(value):
        if in_quote:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_quote = False
            continue
        if char == '"' and in_selector:
            in_quote = True
            continue

        if char == "[":
            in_selector = True
            bracket_depth += 1
        elif char == "]":
            if bracket_depth > 0:
                # Only decrement to 0 if this ']' is followed by '.' or end-of-string
                if bracket_depth == 1:
                    if i == len(value) - 1 or value[i + 1] == ".":
                        bracket_depth = 0
                        in_selector = False
                else:
                    bracket_depth -= 1
        elif char == "." and not in_selector and bracket_depth == 0:
            result.append(value[start:i])
            start = i + 1

    if in_selector or bracket_depth != 0 or in_quote:
        raise PlainEDAError("INVALID_EDIT_PATH", "Unbalanced or nested entity selector.")
    result.append(value[start:])
    if any(not part for part in result):
        raise PlainEDAError("INVALID_EDIT_PATH", "Invalid field path.")
    for part in result:
        _part(part)
    return tuple(result)


def _part(value: str) -> tuple[str, str]:
    if "[" in value:
        field, _, rest = value.partition("[")
        if not rest.endswith("]") or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", field):
            raise PlainEDAError(
                "INVALID_EDIT_PATH", "An entity selector requires its semantic identity."
            )
        selector = rest[:-1]
        if not selector:
            raise PlainEDAError(
                "INVALID_EDIT_PATH", "An entity selector requires its semantic identity."
            )
        if "=" in selector:
            key, _, val = selector.partition("=")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key) or not val:
                raise PlainEDAError(
                    "INVALID_EDIT_PATH", "An entity selector requires its semantic identity."
                )
            return field, selector
        if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]*", selector):
            return field, selector
        raise PlainEDAError(
            "INVALID_EDIT_PATH", "An entity selector requires its semantic identity."
        )
    if "]" in value:
        raise PlainEDAError(
            "INVALID_EDIT_PATH", "An entity selector requires its semantic identity."
        )
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", value):
        raise PlainEDAError("INVALID_EDIT_PATH", "Invalid field name.")
    return value, ""


@dataclass(frozen=True)
class Composition:
    operations: tuple[Operation, ...]


@dataclass(frozen=True)
class Origin:
    path: tuple[str, ...]
    source: str
    operation: int


@dataclass(frozen=True)
class Resolved:
    document: Table
    origins: tuple[Origin, ...]
    dependencies: tuple[tuple[str, str], ...]


def lookup(document: Table, path: tuple[str, ...]) -> Value | None:
    current: Value = document
    for part in path:
        if not isinstance(current, Table):
            return None
        name, identity = _part(part)
        item = current.get(name)
        if identity:
            if not isinstance(item, tuple):
                return None
            key, explicit, selected = identity.partition("=")
            if explicit and key == "index":
                if not selected.isascii() or not selected.isdecimal():
                    raise PlainEDAError(
                        "INVALID_FIELD_SELECTOR",
                        "A structural index must be a nonnegative integer.",
                    )
                significant = selected.lstrip("0") or "0"
                if len(significant) > len(str(len(item))):
                    return None
                index = int(significant)
                if index >= len(item):
                    return None
                current = item[index]
                continue
            matches = tuple(
                row
                for row in item
                if isinstance(row, Table)
                and (
                    canonical_json(row.without("id", "index")) == selected
                    if explicit and key == "facts"
                    else row.get(key if explicit else "id") == (selected if explicit else identity)
                )
            )
            if len(matches) > 1:
                raise PlainEDAError(
                    "DUPLICATE_ID", "An entity selector matches duplicate identities."
                )
            item = matches[0] if matches else None
        if item is None:
            return None
        current = item
    return current


def _projection(
    document: Table,
    path: tuple[str, ...],
    observer: Callable[[Table, Table, tuple[str, str]], None] | None = None,
) -> Table:
    """Keep entity identity while projecting a field from an entity array."""
    name, identity = _part(path[0])
    value = document.get(name)
    if value is None:
        raise PlainEDAError("FILTER_TARGET_NOT_FOUND", ".".join(path))
    if identity:
        selected = lookup(document, (path[0],))
        if selected is None:
            raise PlainEDAError("FILTER_TARGET_NOT_FOUND", ".".join(path))
        row = table(selected)
        if len(path) > 1:
            if "=" in identity:
                key, _, val = identity.partition("=")
                if key == "facts":
                    stub = Table()
                elif name == "documents":
                    stub = Table((("id", identity), (key, val)))
                else:
                    stub = Table(((key, val),))
            else:
                stub = Table((("id", identity),))
            value = (merge(stub, _projection(row, path[1:], observer)),)
        else:
            value = (row,)
    elif len(path) > 1:
        value = _projection(table(value), path[1:], observer)
    result = Table(((name, value),))
    if observer is not None:
        observer(document, result, (name, identity))
    return result


def apply(
    document: Table,
    edit: Edit,
    blank: Table,
    observer: Callable[[Table, Table, str, bool], None] | None = None,
) -> Table:
    """Change one typed field path; remove/default never masquerades as omission."""
    replacement = lookup(blank, edit.path) if edit.kind is EditKind.DEFAULT else edit.value

    def changed(before: Table, after: Table, key: str, leaf: bool) -> Table:
        if observer is not None:
            observer(before, after, key, leaf)
        return after

    def change(current: Table, remaining: tuple[str, ...]) -> Table:
        first, *rest = remaining
        name, identity = _part(first)
        if identity:
            if "=" in identity:
                key, _, selected = identity.partition("=")
                if key == "index":
                    raise PlainEDAError(
                        "COMPOSITION_SELECTOR_UNSUPPORTED",
                        "Structural-index selectors are read-only field queries.",
                        first,
                        "Edit the declared source or replace the explicitly selected collection.",
                    )
                entities = sequence(current.get(name), name)
                matches = [
                    index
                    for index, row in enumerate(entities)
                    if isinstance(row, Table)
                    and (
                        canonical_json(row.without("id", "index")) == selected
                        if key == "facts"
                        else row.get(key) == selected
                    )
                ]
                if len(matches) != 1:
                    raise PlainEDAError(
                        "EDIT_TARGET_NOT_FOUND" if not matches else "EDIT_TARGET_AMBIGUOUS",
                        "Select exactly one existing row by a native key before editing a field.",
                        first,
                    )
                index = matches[0]
                updated = change(table(entities[index]), tuple(rest)) if rest else replacement
                if updated is not None and key != "facts" and table(updated).get(key) != selected:
                    raise PlainEDAError(
                        "COMPOSITION_SELECTOR_KEY_CHANGE",
                        "A field edit cannot change the native key used to select its row.",
                        first,
                        "Use the semantic refactor command to rename this key and its references.",
                    )
                if updated is None:
                    return changed(
                        current,
                        current.with_field(name, (*entities[:index], *entities[index + 1 :])),
                        name,
                        True,
                    )
                return changed(
                    current,
                    current.with_field(
                        name,
                        (*entities[:index], table(updated), *entities[index + 1 :]),
                    ),
                    name,
                    False,
                )
            entities = sequence(current.get(name), name)
            matches = [
                index for index, row in enumerate(entities) if table(row).get("id") == identity
            ]
            if (
                not matches
                and name == "entities"
                and entities
                and all(table(row).get("id") is None for row in entities)
            ):
                raise PlainEDAError(
                    "COMPOSITION_SELECTOR_UNSUPPORTED",
                    "Artwork occurrences have no source identity for a field-level edit.",
                    first,
                    "Edit the layer source or replace the entities collection as a whole.",
                )
            if not matches and not rest and edit.kind is EditKind.SET:
                if table(replacement).get("id") != identity:
                    raise PlainEDAError(
                        "ENTITY_ID_CHANGE", "Created identity must match its selector."
                    )
                return changed(
                    current, current.with_field(name, (*entities, table(replacement))), name, True
                )
            if len(matches) != 1:
                raise PlainEDAError(
                    "EDIT_TARGET_NOT_FOUND", f"Select one existing entity {identity!r}."
                )
            index = matches[0]
            updated = change(table(entities[index]), tuple(rest)) if rest else replacement
            if updated is not None and table(updated).get("id") != identity:
                raise PlainEDAError(
                    "ENTITY_ID_CHANGE",
                    "Changing identity requires an explicit remove/create operation.",
                )
            return changed(
                current,
                current.with_field(
                    name,
                    tuple(row for offset, row in enumerate(entities) if offset != index)
                    if updated is None
                    else (*entities[:index], updated, *entities[index + 1 :]),
                ),
                name,
                not rest,
            )
        if not rest:
            if edit.kind is EditKind.DELETE and current.get(first) is None:
                raise PlainEDAError(
                    "EDIT_TARGET_NOT_FOUND", f"Cannot remove missing field {first!r}."
                )
            return changed(current, current.with_field(first, replacement), first, True)
        nested = current.get(first)
        if nested is None and edit.kind is EditKind.SET:
            nested = Table()
        return changed(
            current,
            current.with_field(first, change(table(nested, ".".join(edit.path)), tuple(rest))),
            first,
            False,
        )

    return change(document, edit.path)


def relationship(document: Table) -> bool:
    """Recognize the closed grammar of explicitly tagged source relationships."""
    fields = {key for key, _ in document.entries}
    return (
        fields == {"inline"}
        or "file" in fields
        and fields <= {"file", "id", "schema", "section"}
        or "ref" in fields
        and fields <= {"ref", "id", "schema", "section"}
        or "compose" in fields
        and fields <= {"compose", "blank", "schema", "domain"}
    )


def merge(
    base: Table,
    overlay: Table,
    observer: Callable[[Table, Table, Table], None] | None = None,
) -> Table:
    """Merge fields, and entity arrays by identity; ordinary arrays replace explicitly."""
    if relationship(overlay):
        if observer is not None:
            observer(base, overlay, overlay)
        return overlay
    result = base
    for key, incoming in overlay.entries:
        old = result.get(key)
        if isinstance(old, Table) and isinstance(incoming, Table):
            incoming = merge(old, incoming, observer)
        elif (
            isinstance(old, tuple)
            and isinstance(incoming, tuple)
            and incoming
            and (
                merge_key := (
                    "id"
                    if all(
                        isinstance(item, Table) and item.get("id") is not None
                        for item in (*old, *incoming)
                    )
                    else (
                        "name"
                        if all(
                            isinstance(item, Table) and item.get("name") is not None
                            for item in (*old, *incoming)
                        )
                        else None
                    )
                )
            )
            is not None
        ):
            for group in (old, incoming):
                identities = tuple(table(item).require(merge_key) for item in group)
                if len(set(identities)) != len(identities):
                    raise PlainEDAError(
                        "DUPLICATE_ID", "A source contains duplicate entity identities."
                    )
            entities = list(old)
            positions = {
                table(item).require(merge_key): index for index, item in enumerate(entities)
            }
            for item in incoming:
                entity = table(item)
                identity = entity.require(merge_key)
                index = positions.get(identity)
                if index is not None:
                    entities[index] = merge(table(entities[index]), entity, observer)
                else:
                    positions[identity] = len(entities)
                    entities.append(entity)
            incoming = tuple(entities)
        result = result.with_field(key, incoming)
    if observer is not None:
        observer(base, overlay, result)
    return result


def resolve(
    composition: Composition,
    blank: Table,
    provider: Callable[[str], Table | Composition],
    *,
    limit: int = 128,
    initial: Table | None = None,
    source_provider: Callable[[Source], Table | Composition] | None = None,
    merge_observer: Callable[[Table, Table, Table], None] | None = None,
    edit_observer: Callable[[Table, Table, Edit, str, bool], None] | None = None,
    projection_observer: Callable[[Table, Table, tuple[str, str]], None] | None = None,
) -> Resolved:
    """Resolve a single ordered instruction stream without privileging local edits."""
    origins: list[Origin] = []
    dependencies: dict[str, str] = {}
    fingerprints: dict[tuple[str, tuple[str, ...]], str] = {}

    def observe_edit(edit: Edit) -> Callable[[Table, Table, str, bool], None] | None:
        if edit_observer is None:
            return None
        observer = edit_observer
        return lambda before, after, key, leaf: observer(before, after, edit, key, leaf)

    def evaluate(stream: Composition, active: tuple[str, ...], initial: Table) -> Table:
        if len(active) > limit:
            raise PlainEDAError(
                "COMPOSITION_DEPTH", "Composition exceeds the dependency depth limit."
            )
        result = initial
        for index, operation in enumerate(stream.operations):
            if isinstance(operation, Edit):
                result = apply(
                    result,
                    operation,
                    blank,
                    observe_edit(operation),
                )
                origins.append(Origin(operation.path, active[-1] if active else "local", index))
                continue
            reference = operation.reference
            if not reference:
                result = blank
                origins.append(Origin((), "blank", index))
                continue
            if reference in active:
                raise PlainEDAError("DEPENDENCY_CYCLE", " → ".join((*active, reference)))
            source = (
                source_provider(operation) if source_provider is not None else provider(reference)
            )
            if isinstance(source, Composition):
                source = evaluate(source, (*active, reference), blank)
            if (
                source_provider is None
                and operation.identity
                and source.get("id") != operation.identity
            ):
                raise PlainEDAError(
                    "REFERENCE_ID_MISMATCH", "Wrong referenced identity.", reference
                )
            if (
                source_provider is None
                and operation.schema
                and source.get("schema") != operation.schema
            ):
                raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Wrong referenced schema.", reference)
            fingerprint = digest(source)
            selection = (reference, operation.section if source_provider is not None else ())
            if selection in fingerprints and fingerprints[selection] != fingerprint:
                raise PlainEDAError(
                    "DEPENDENCY_CHANGED", f"Source {reference!r} changed during resolution."
                )
            fingerprints[selection] = fingerprint
            dependencies[reference] = fingerprint
            if source_provider is None and operation.section:
                source = table(lookup(source, operation.section), ".".join(operation.section))
            if operation.include:
                filtered = Table()
                for path in operation.include:
                    value = lookup(source, path)
                    if value is None:
                        raise PlainEDAError("FILTER_TARGET_NOT_FOUND", ".".join(path))
                    filtered = merge(
                        filtered, _projection(source, path, projection_observer), merge_observer
                    )
                source = filtered
            for path in operation.exclude:
                if lookup(source, path) is not None:
                    edit = Edit(EditKind.DELETE, path)
                    source = apply(
                        source,
                        edit,
                        blank,
                        observe_edit(edit),
                    )
            result = merge(result, source, merge_observer)
            origins.append(Origin((), reference, index))
        return result

    result = evaluate(composition, (), blank if initial is None else initial)
    return Resolved(result, tuple(origins), tuple(sorted(dependencies.items())))


def instructions(document: Table) -> Composition:
    """Decode the explicit, ordered composition form at the input boundary."""
    operations: list[Operation] = []
    for raw in sequence(document.require("compose"), "compose"):
        row = table(raw)
        actions = {key for key, _ in row.entries} & {"source", "set", "delete", "default"}
        if len(actions) != 1:
            raise PlainEDAError(
                "INVALID_OPERATION", "Each composition entry requires one operation."
            )
        action = next(iter(actions))
        allowed = (
            {"source", "include", "exclude", "id", "schema", "section"}
            if action == "source"
            else {action}
        )
        if not {key for key, _ in row.entries} <= allowed:
            raise PlainEDAError("INVALID_OPERATION", f"Unexpected fields for {action!r}.")
        if action == "source":
            include = tuple(field_path(text(item)) for item in sequence(row.get("include", ())))
            exclude = tuple(field_path(text(item)) for item in sequence(row.get("exclude", ())))
            section = text(row.get("section", ""))
            operations.append(
                Source(
                    text(row.get("source")),
                    include,
                    exclude,
                    text(row.get("id", "")),
                    text(row.get("schema", "")),
                    field_path(section) if section else (),
                )
            )
        elif action == "set":
            for path, value in table(row.get("set")).entries:
                operations.append(Edit(EditKind.SET, field_path(path), value))
        else:
            for path in sequence(row.get(action)):
                operations.append(Edit(EditKind(action), field_path(text(path))))
    return Composition(tuple(operations))
