"""Apply ordered sources and explicit edits with provenance and cycle detection."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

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
    declaration: tuple[str, ...] = ()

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


def _quoted(value: str, start: int) -> tuple[str, int]:
    end = start + 1
    while end < len(value):
        if value[end] == "\\":
            end += 2
            continue
        if value[end] == '"':
            end += 1
            try:
                decoded = tomllib.loads("value = " + value[start:end])["value"]
            except tomllib.TOMLDecodeError as error:
                raise PlainEDAError("INVALID_EDIT_PATH", str(error), value) from None
            if not isinstance(decoded, str):
                raise PlainEDAError("INVALID_EDIT_PATH", "Expected a TOML basic string.", value)
            return decoded, end
        end += 1
    raise PlainEDAError("INVALID_EDIT_PATH", "Unterminated quoted path segment.", value)


def field_path(value: str) -> tuple[str, ...]:
    """Read field tokens, retaining quoted literals separately from selectors."""
    result: list[str] = []
    start = index = depth = 0
    closed = False
    while index < len(value):
        char = value[index]
        if char == '"':
            _, index = _quoted(value, index)
            continue
        if char == "[":
            if closed:
                raise PlainEDAError("INVALID_EDIT_PATH", "Repeated entity selector.", value)
            depth += 1
        elif char == "]":
            depth -= 1
            if depth < 0:
                raise PlainEDAError("INVALID_EDIT_PATH", "Unexpected selector terminator.", value)
            closed = depth == 0
        elif char == "." and depth == 0:
            result.append(value[start:index])
            start = index + 1
            closed = False
        elif closed:
            raise PlainEDAError("INVALID_EDIT_PATH", "Text after entity selector.", value)
        index += 1
    if depth:
        raise PlainEDAError("INVALID_EDIT_PATH", "Unterminated entity selector.", value)
    result.append(value[start:])
    for part in result:
        if not part:
            raise PlainEDAError("INVALID_EDIT_PATH", "Empty path segment.", value)
        field_part(part)
    return tuple(result)


def field_part(value: str) -> tuple[str, str]:
    """Decode one path token into a literal field and optional semantic selector."""
    if value.startswith('"'):
        field, end = _quoted(value, 0)
    else:
        match = re.match(r"[A-Za-z_][A-Za-z0-9_-]*", value)
        if match is None:
            raise PlainEDAError("INVALID_EDIT_PATH", "Invalid field name.", value)
        field, end = match.group(), match.end()
    rest = value[end:]
    if not rest:
        return field, ""
    if not rest.startswith("[") or not rest.endswith("]"):
        raise PlainEDAError("INVALID_EDIT_PATH", "Invalid entity selector.", value)
    selector = rest[1:-1]
    if selector.startswith('"'):
        selected, end = _quoted(selector, 0)
        if end != len(selector) or not selected:
            raise PlainEDAError("INVALID_EDIT_PATH", "Invalid quoted identity.", value)
        return field, selector
    if "=" in selector:
        key, _, selected = selector.partition("=")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key) or not selected:
            raise PlainEDAError("INVALID_EDIT_PATH", "Invalid selector key or value.", value)
        if selected.startswith('"'):
            selected, end = _quoted(selected, 0)
            if end != len(selector.partition("=")[2]) or not selected:
                raise PlainEDAError("INVALID_EDIT_PATH", "Invalid quoted selector value.", value)
        elif key != "facts" and '"' in selected:
            raise PlainEDAError(
                "INVALID_EDIT_PATH", "A quoted selector value must begin with its quote.", value
            )
        if key == "index" and (not selected.isascii() or not selected.isdecimal()):
            raise PlainEDAError(
                "INVALID_FIELD_SELECTOR", "A structural index must be a nonnegative integer.", value
            )
        return field, key + "=" + selected
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]*", selector):
        return field, selector
    raise PlainEDAError("INVALID_EDIT_PATH", "Invalid entity identity.", value)


def selector_parts(identity: str) -> tuple[str, bool, str]:
    """Separate native-key selection from an implicit identity, decoding quoted IDs."""
    if identity.startswith('"'):
        return "id", False, _quoted(identity, 0)[0]
    key, explicit, selected = identity.partition("=")
    return (key, True, selected) if explicit else ("id", False, identity)


@dataclass(frozen=True)
class Composition:
    operations: tuple[Operation, ...]


@dataclass(frozen=True)
class Origin:
    path: tuple[str, ...]
    source: str
    operation: int
    default_source: str = ""
    declaration: tuple[str, ...] = ()
    document: Table | None = None
    source_paths: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    source_owner: Path | None = None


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
        name, identity = field_part(part)
        item = current.get(name)
        if identity:
            if not isinstance(item, tuple):
                return None
            key, explicit, selected = selector_parts(identity)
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
                    else row.get(key if explicit else "id") == selected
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
    name, identity = field_part(path[0])
    value = document.get(name)
    if value is None:
        raise PlainEDAError("FILTER_TARGET_NOT_FOUND", ".".join(path))
    if identity:
        selected = lookup(document, (path[0],))
        if selected is None:
            raise PlainEDAError("FILTER_TARGET_NOT_FOUND", ".".join(path))
        row = table(selected)
        if len(path) > 1:
            key, explicit, val = selector_parts(identity)
            if explicit:
                if key == "facts":
                    stub = Table()
                elif name == "documents":
                    stub = Table((("id", identity), (key, val)))
                else:
                    stub = Table(((key, val),))
            else:
                stub = Table((("id", val),))
            value = (merge(stub, _projection(row, path[1:], observer)),)
        else:
            value = (row,)
    elif len(path) > 1:
        value = _projection(table(value), path[1:], observer)
    result = Table(((name, value),))
    if observer is not None:
        observer(document, result, (name, identity))
    return result


def _source_path_mappings(
    document: Table, path: tuple[str, ...]
) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """Map projected entity selectors back to their declaring source selectors."""
    mappings: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    current = document
    output: list[str] = []
    authored: list[str] = []
    for part in path:
        name, identity = field_part(part)
        child = lookup(current, (part,))
        if child is None:
            break
        authored.append(part)
        if identity and isinstance(child, Table):
            key, explicit, _ = selector_parts(identity)
            output_identity = identity
            if explicit and key == "index":
                output_identity = identity_selector(child, "index=0")
            output_part = f"{name}[{output_identity}]"
            output.append(output_part)
            mappings.append((tuple(output), tuple(authored)))
            current = child
        else:
            output.append(part)
            if isinstance(child, Table):
                current = child
            else:
                break
    return tuple(mappings)


def identity_selector(row: Table, fallback: str, key: str | None = None) -> str:
    """Format a bare-or-quoted selector from an entity's semantic key."""
    keys = (key,) if key is not None else ("id", "name")
    for selector_key in keys:
        value = row.get(selector_key)
        if isinstance(value, str):
            selected = (
                value
                if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]*", value)
                else canonical_json(value)
            )
            return f"{selector_key}={selected}"
    return fallback


def _same_field(left: str, right: str) -> bool:
    left_name, left_selector = field_part(left)
    right_name, right_selector = field_part(right)
    if left_name != right_name:
        return False
    if not left_selector or not right_selector:
        return left_selector == right_selector
    left_key, _, left_value = selector_parts(left_selector)
    right_key, _, right_value = selector_parts(right_selector)
    return (left_key, left_value) == (right_key, right_value)


def mapped_source_path(
    path: tuple[str, ...],
    mappings: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...],
) -> tuple[str, ...]:
    selected = tuple(
        (output, authored)
        for output, authored in mappings
        if len(path) >= len(output)
        and all(_same_field(left, right) for left, right in zip(path, output, strict=False))
    )
    if not selected:
        return path
    output, authored = max(selected, key=lambda item: len(item[0]))
    return (*authored, *path[len(output) :])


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
        name, identity = field_part(first)
        if identity:
            key, explicit, selected = selector_parts(identity)
            if explicit:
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
                index for index, row in enumerate(entities) if table(row).get("id") == selected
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
                if table(replacement).get("id") != selected:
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
            if updated is not None and table(updated).get("id") != selected:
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
            if edit.kind is EditKind.DELETE and current.get(name) is None:
                raise PlainEDAError(
                    "EDIT_TARGET_NOT_FOUND", f"Cannot remove missing field {first!r}."
                )
            return changed(current, current.with_field(name, replacement), name, True)
        nested = current.get(name)
        if nested is None and edit.kind is EditKind.SET:
            nested = Table()
        return changed(
            current,
            current.with_field(name, change(table(nested, ".".join(edit.path)), tuple(rest))),
            name,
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
    default_source: Callable[[tuple[str, ...]], str] | None = None,
    owner: Path | None = None,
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
                origins.append(
                    Origin(
                        operation.path,
                        active[-1] if active else "local",
                        index,
                        default_source(operation.path)
                        if operation.kind is EditKind.DEFAULT and default_source is not None
                        else "",
                        operation.declaration,
                    )
                )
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
            source_paths: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
            if operation.include:
                filtered = Table()
                for path in operation.include:
                    value = lookup(source, path)
                    if value is None:
                        raise PlainEDAError("FILTER_TARGET_NOT_FOUND", ".".join(path))
                    source_paths.extend(_source_path_mappings(source, path))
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
            origins.append(
                Origin(
                    (),
                    reference,
                    index,
                    document=source,
                    source_paths=tuple(source_paths),
                    source_owner=owner,
                )
            )
        return result

    result = evaluate(composition, (), blank if initial is None else initial)
    return Resolved(result, tuple(origins), tuple(sorted(dependencies.items())))


def instructions(document: Table) -> Composition:
    """Decode the explicit, ordered composition form at the input boundary."""
    operations: list[Operation] = []
    for row_index, raw in enumerate(sequence(document.require("compose"), "compose")):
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
                operations.append(
                    Edit(
                        EditKind.SET,
                        field_path(path),
                        value,
                        (f"compose[index={row_index}]", "set", canonical_json(path)),
                    )
                )
        else:
            for ordinal, path in enumerate(sequence(row.get(action))):
                operations.append(
                    Edit(
                        EditKind(action),
                        field_path(text(path)),
                        declaration=(
                            f"compose[index={row_index}]",
                            action,
                            f"index={ordinal}",
                        ),
                    )
                )
    return Composition(tuple(operations))
