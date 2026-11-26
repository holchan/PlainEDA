"""Plan typed key changes in declared sources without an identity rescue layer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path
from shutil import rmtree
from uuid import uuid4

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, dumps, sequence, table, text
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.resolution import Reference, Resolver, logical_reference
from plaineda.core.source_graph import File, Ref, Snapshot, Source, SourceGraph, source
from plaineda.core.transactions import Publication, bytes_digest, content_digest

type FieldPath = tuple[str | int, ...]


def rows(document: Table, field: str) -> tuple[Table, ...]:
    return tuple(table(row) for row in sequence(document.get(field, ())))


@dataclass(frozen=True)
class Location:
    file: Path
    path: FieldPath
    field_name: bool = False

    @property
    def label(self) -> str:
        return ".".join(str(part) for part in self.path) + (" [key]" if self.field_name else "")


@dataclass(frozen=True)
class Key:
    kind: str
    value: str
    scope: str
    location: Location | None


@dataclass(frozen=True)
class Use:
    key: int
    location: Location | None
    before: str | None
    prefix: str = ""
    suffix: str = ""
    provider: str | None = None
    renderer: Callable[[str], str] | None = dc_field(default=None, compare=False, repr=False)

    def render(self, new: str) -> str:
        if self.renderer is not None:
            return self.renderer(new)
        if self.provider is not None:
            reference = Reference.parse(new)
            qualifier = "@" + self.provider if self.provider else ""
            return reference.domain + qualifier + ":" + reference.path.value
        return self.prefix + new + self.suffix


@dataclass(frozen=True)
class Change:
    location: Location
    before: str | None
    after: str


def _replace(
    value: Value | None, path: FieldPath, before: str | None, after: str, field_name: bool = False
) -> Value:
    if not path:
        if value != before:
            raise PlainEDAError("REFACTOR_INPUT_MISMATCH", "A selected field changed.")
        return after
    first, *rest = path
    if isinstance(first, str):
        row = table(value)
        if not rest and field_name:
            if first != before or row.get(after) is not None:
                raise PlainEDAError(
                    "REFACTOR_KEY_COLLISION", "A keyed map cannot replace this name."
                )
            return row.without(first).with_field(after, row.require(first))
        return row.with_field(
            first, _replace(row.get(first), tuple(rest), before, after, field_name)
        )
    rows = sequence(value)
    return tuple(
        _replace(item, tuple(rest), before, after, field_name) if index == first else item
        for index, item in enumerate(rows)
    )


@dataclass(frozen=True)
class Plan:
    key: Key
    new: str
    changes: tuple[Change, ...]
    documents: tuple[tuple[Path, Table], ...]
    snapshot: Snapshot

    def _verify_outputs(self, locations: tuple[tuple[Path, Path], ...]) -> None:
        staged = {original.resolve(): candidate for candidate, original in locations}
        for path, document in self.documents:
            expected = bytes_digest(dumps(document).encode("utf-8"))
            if content_digest(staged.get(path, path)) != expected:
                raise PlainEDAError(
                    "CANDIDATE_CHANGED", "The reviewed rename candidate changed.", str(path)
                )

    def validate(
        self, check: Callable[[tuple[tuple[Path, Path], ...]], object], state: Path
    ) -> None:
        """Preview uses the same complete staged validation as application."""
        self.snapshot.verify()
        parent = (state / "refactor-preview").resolve()
        directory = parent / str(uuid4())
        directory.mkdir(parents=True)
        try:
            locations: list[tuple[Path, Path]] = []
            for index, (path, document) in enumerate(self.documents):
                candidate = directory / f"{index}.toml"
                candidate.write_text(dumps(document), encoding="utf-8", newline="\n")
                locations.append((candidate, path))
            check(tuple(locations))
            self._verify_outputs(tuple(locations))
        finally:
            if directory.resolve().parent != parent:
                raise PlainEDAError("REFACTOR_TEMP_ESCAPE", "Preview cleanup escaped its state.")
            rmtree(directory)
        self.snapshot.verify()

    def apply(self, state: Path, check: Callable[[tuple[tuple[Path, Path], ...]], object]) -> None:
        self.snapshot.verify()
        publications = tuple(
            Publication(path, state, replace=True, inputs=self.snapshot.publication_inputs)
            for path, _ in self.documents
        )
        with PublicationGroup(publications) as group:
            for publication, (_, document) in zip(publications, self.documents, strict=True):
                publication.staged.write_text(dumps(document), encoding="utf-8", newline="\n")
            locations = tuple((item.staged, item.destination) for item in publications)
            check(locations)
            self._verify_outputs(locations)
            self.snapshot.verify()

            def verify() -> None:
                self._verify_outputs(())
                check(())
                self._verify_outputs(())

            group.commit(verify)


class Index:
    """Domains bind declarations and references; Core only edits those exact fields."""

    def __init__(self, graph: SourceGraph):
        self.graph = graph
        self.keys: list[Key] = []
        self.uses: list[Use] = []
        self._locations: dict[int, tuple[Table, Location]] = {}
        self._registered: dict[tuple[str, Location], int] = {}
        self._bindings: set[tuple[int, Location]] = set()
        self._scanned: set[Path] = set()
        self._locators: list[tuple[Table, str, Path]] = []

    def _scan(self) -> None:
        def visit(value: Value, location: Location) -> None:
            if isinstance(value, Table):
                self._locations[id(value)] = (value, location)
                for field, child in value.entries:
                    visit(child, Location(location.file, (*location.path, field)))
            elif isinstance(value, tuple):
                for ordinal, child in enumerate(value):
                    visit(child, Location(location.file, (*location.path, ordinal)))

        for path, document in self.graph.documents():
            if path not in self._scanned:
                visit(document, Location(path, ()))
                self._scanned.add(path)

    def project(self, document: Table, path: Path) -> None:
        """Locate a default-expanded domain root at its explicitly resolved source."""
        self._scan()
        raw = self.graph.resolve_table(path)
        bound = self._locations.get(id(raw))
        if bound is not None and raw.get("schema") == document.get("schema"):
            self._locations[id(document)] = (document, bound[1])

    def location(self, document: Table, field: str, offset: int | None = None) -> Location | None:
        self._scan()
        bound = self._locations.get(id(document))
        if bound is None or bound[0] is not document:
            # Default-expanded domain roots keep their declaration's schema and fields.
            owner = self.graph.field_owner(document, field, Path.cwd())
            candidates = [
                location
                for row, location in self._locations.values()
                if location.file == owner
                and row.get(field) == document.get(field)
                and row.get("schema") is not None
                and row.get("schema") == document.get("schema")
            ]
            if len(candidates) != 1:
                return None
            location = candidates[0]
        else:
            location = bound[1]
        return Location(
            location.file, (*location.path, field, *((offset,) if offset is not None else ()))
        )

    def key(self, document: Table, field: str, kind: str, scope: str) -> int:
        value = text(document.require(field))
        location = self.location(document, field)
        registered = self._registered.get((kind, location)) if location is not None else None
        if registered is not None:
            return registered
        result = len(self.keys)
        self.keys.append(Key(kind, value, scope, location))
        self.uses.append(Use(result, location, value))
        if location is not None:
            self._registered[kind, location] = result
        return result

    def default_key(self, document: Table, field: str, kind: str, value: str, scope: str) -> int:
        if document.get(field) is not None:
            return self.key(document, field, kind, scope)
        location = self.location(document, field)
        result = len(self.keys)
        self.keys.append(Key(kind, value, scope, location))
        self.uses.append(Use(result, location, None))
        return result

    def bind(self, key: int, document: Table, field: str) -> None:
        """Bind an explicitly paired declaration to its exact authored field."""
        self.use(key, document, field)
        location = self.location(document, field)
        if location is not None:
            self._bindings.add((key, location))

    def use(
        self,
        key: int,
        document: Table,
        field: str,
        *,
        offset: int | None = None,
        prefix: str = "",
        suffix: str = "",
        casefold: bool = False,
        renderer: Callable[[str], str] | None = None,
    ) -> None:
        value = document.require(field)
        before = text(sequence(value)[offset] if offset is not None else value)
        expected = (
            renderer(self.keys[key].value)
            if renderer is not None
            else prefix + self.keys[key].value + suffix
        )
        matches = before.casefold() == expected.casefold() if casefold else before == expected
        if not matches:
            raise PlainEDAError(
                "REFACTOR_BINDING_MISMATCH", "A typed reference disagrees with its key.", field
            )
        use = Use(
            key,
            self.location(document, field, offset),
            before,
            prefix,
            suffix,
            renderer=renderer,
        )
        if use not in self.uses:
            self.uses.append(use)

    def links(
        self, key: int, relationship: Table, owner: Path, *, selected: Source | None = None
    ) -> None:
        """Expected identities are references too, including explicit alias chains."""
        selected = source(relationship) if selected is None else selected
        if isinstance(selected, File | Ref):
            if selected.section:
                raise PlainEDAError(
                    "REFACTOR_SECTION_UNSUPPORTED",
                    "Selected subresources need a scoped refactor route.",
                )
            if selected.identity:
                self.use(key, relationship, "id")
            path = self.graph.locator(selected.locator, owner)
            self._locators.append(
                (relationship, "file" if isinstance(selected, File) else "ref", owner)
            )
            document = self.graph.document(path)
            if isinstance(source(document), File | Ref):
                self.links(key, document, path)

    def implicit(self, key: int, document: Table, field: str) -> None:
        """Make a formerly omitted default explicit when its key changes."""
        self.uses.append(Use(key, self.location(document, field), None))

    def map_name(self, key: int, document: Table, field: str, *, prefix: str = "") -> None:
        location = self.location(document, field)
        if location is not None:
            location = Location(location.file, location.path, True)
        self.uses.append(Use(key, location, field, prefix=prefix))

    def library_references(self, resolver: Resolver) -> None:
        """Bind actual Ref locators to their selected explicit index entries."""
        for document, field, owner in self._locators:
            locator = text(document.require(field))
            if not logical_reference(locator):
                continue
            reference = Reference.parse(locator)
            identity = reference.domain + ":" + reference.path.value
            target = self.graph.locator(locator, owner)
            for provider in resolver.providers:
                if reference.provider and reference.provider != provider.name:
                    continue
                path = self.graph.physical(provider.root / "plaineda-library.toml")
                consumed = dict(self.graph.documents()).get(path)
                if consumed is None:
                    continue
                for row in rows(consumed, "artifacts"):
                    if row.get("id") != identity:
                        continue
                    selected = Path(text(row.require("path")))
                    selected = selected if selected.is_absolute() else path.parent / selected
                    if self.graph.physical(selected).resolve() != target:
                        continue
                    key = self.key(row, "id", "library-artifact", str(self.graph.location(path)))
                    use = Use(
                        key, self.location(document, field), locator, provider=reference.provider
                    )
                    if use not in self.uses:
                        self.uses.append(use)

    def plan(
        self, selected: set[int], kind: str, old: str, new: str, scope: str, roots: tuple[Path, ...]
    ) -> Plan:
        if not new or old == new or any(ord(char) < 32 or ord(char) == 127 for char in new):
            raise PlainEDAError("INVALID_RENAME", "Choose a different nonempty semantic key.")
        candidates = [
            key
            for token, key in enumerate(self.keys)
            if token in selected
            and key.kind == kind
            and key.value == old
            and (not scope or key.scope == scope)
        ]
        if len(candidates) != 1:
            raise PlainEDAError(
                "REFACTOR_KEY_AMBIGUOUS" if candidates else "REFACTOR_KEY_NOT_FOUND",
                "Select exactly one declared key in the primary source.",
                old,
                "Use --scope with a parent scope shown by refactor keys SOURCE.",
            )
        key = candidates[0]
        token = self.keys.index(key)
        # A declaration can have domain-specific roles (for example a reusable
        # Footprint and a Board definition). Its physical source field is one key.
        aliases = {token}
        pending = [token]
        while pending:
            current = pending.pop()
            locations = {self.keys[current].location} - {None}
            locations.update(location for bound, location in self._bindings if bound == current)
            related = {
                ordinal for ordinal, other in enumerate(self.keys) if other.location in locations
            }
            related.update(bound for bound, location in self._bindings if location in locations)
            pending.extend(related - aliases)
            aliases.update(related)
        if any(
            other.kind == self.keys[alias].kind
            and other.scope == self.keys[alias].scope
            and other.value == new
            and ordinal not in aliases
            for alias in aliases
            for ordinal, other in enumerate(self.keys)
        ):
            raise PlainEDAError(
                "REFACTOR_KEY_COLLISION", "The destination key already exists in this scope.", new
            )
        snapshot = self.graph.snapshot()
        if any(edge.relationship == "compose" for edge in snapshot.edges):
            raise PlainEDAError(
                "REFACTOR_COMPOSITION_UNSUPPORTED",
                "This closure contains composition selectors that need an explicit refactor route.",
                remedy="Refactor direct owned/shared sources in an explicitly selected closure.",
            )
        writable = frozenset(path for root in roots for path in snapshot.owned_sources(root))
        changes: dict[Location, Change] = {}
        for use in self.uses:
            if use.key not in aliases:
                continue
            if use.location is None:
                raise PlainEDAError(
                    "REFACTOR_FIELD_UNLOCATED",
                    "A resolved field has no unique authored declaration.",
                )
            if use.location.file not in writable:
                raise PlainEDAError(
                    "REFACTOR_SHARED_SOURCE",
                    "A required change belongs to a shared source.",
                    str(use.location.file),
                    "Select that source explicitly with --within before changing it.",
                )
            change = Change(use.location, use.before, use.render(new))
            if use.location in changes and changes[use.location] != change:
                raise PlainEDAError("REFACTOR_FIELD_CONFLICT", "Selected references disagree.")
            changes[use.location] = change
        documents = dict(self.graph.documents())
        changed: dict[Path, Table] = {}
        ordered = tuple(
            sorted(
                changes.values(),
                key=lambda change: (str(change.location.file), change.location.label),
            )
        )
        for change in ordered:
            path = change.location.file
            changed[path] = table(
                _replace(
                    changed.get(path, documents[path]),
                    change.location.path,
                    change.before,
                    change.after,
                    change.location.field_name,
                )
            )
        return Plan(
            key,
            new,
            ordered,
            tuple(sorted(changed.items(), key=lambda item: str(item[0]))),
            snapshot,
        )
