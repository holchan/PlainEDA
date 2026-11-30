"""Resolve declared sources into immutable, digest-guarded domain inputs."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field as data_field
from pathlib import Path, PurePosixPath, PureWindowsPath

from plaineda.core.composition import (
    Composition,
    Edit,
    EditKind,
    Origin,
    field_part,
    field_path,
    instructions,
    lookup,
    relationship,
    resolve,
    selector_parts,
)
from plaineda.core.composition import Resolved as Composed
from plaineda.core.composition import Source as Overlay
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, loads, table, text
from plaineda.core.transactions import bytes_digest, content_digest
from plaineda.core.values import CanonicalPath


@dataclass(frozen=True)
class Inline:
    document: Table


@dataclass(frozen=True)
class Ref:
    """A locator, expected identity/schema, and optional explicitly selected field."""

    locator: str
    identity: str = ""
    schema: str = ""
    section: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.locator or any(ord(char) < 32 for char in self.locator):
            raise PlainEDAError("INVALID_REFERENCE", "A source reference requires a locator.")
        if any(not item for item in self.section):
            raise PlainEDAError("INVALID_REFERENCE", "A selected field path cannot be empty.")


@dataclass(frozen=True)
class File:
    """An explicitly owned source file, independent of filesystem containment."""

    locator: str
    identity: str = ""
    schema: str = ""
    section: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Parent traversal can describe ownership outside the containing folder.
        # All other components must remain portable; logical locators belong to Ref.
        parts = self.locator.split("/")
        try:
            CanonicalPath("/".join(part for part in parts if part != ".."))
        except PlainEDAError as exc:
            raise PlainEDAError(
                "INVALID_OWNED_FILE",
                "An owned file requires a portable relative path.",
                self.locator,
                "Use file with a relative path, or ref for an independently shared source.",
            ) from exc
        if any(not item for item in self.section):
            raise PlainEDAError("INVALID_OWNED_FILE", "A selected field path cannot be empty.")


@dataclass(frozen=True)
class Compose:
    operations: Composition
    blank: Table
    domain: str = ""


Source = Inline | File | Ref | Compose


@dataclass(frozen=True, kw_only=True)
class ImportedOrigin(Origin):
    target: Source


def source(value: Table) -> Source:
    """Decode relationship forms; a reference never implicitly composes an overlay."""
    forms = {key for key, _ in value.entries} & {"inline", "file", "ref", "compose"}
    if len(forms) > 1:
        raise PlainEDAError("INVALID_SOURCE", "Select exactly one source relationship form.")
    if "inline" in forms:
        if len(value.entries) != 1:
            raise PlainEDAError("INVALID_SOURCE", "Inline carries only its document.")
        return Inline(table(value.require("inline")))
    if "ref" in forms or "file" in forms:
        form = "file" if "file" in forms else "ref"
        if not {key for key, _ in value.entries} <= {form, "id", "schema", "section"}:
            raise PlainEDAError("INVALID_SOURCE", "Unexpected source relationship fields.")
        section = text(value.get("section", ""))
        return (File if form == "file" else Ref)(
            text(value.require(form)),
            text(value.get("id", "")),
            text(value.get("schema", "")),
            field_path(section) if section else (),
        )
    if "compose" in forms:
        if not {key for key, _ in value.entries} <= {"compose", "blank", "schema", "domain"}:
            raise PlainEDAError("INVALID_SOURCE", "Unexpected composition fields.")
        return Compose(
            instructions(value), table(value.get("blank", Table())), text(value.get("domain", ""))
        )
    return Inline(value)


@dataclass(frozen=True)
class DeclaredSource:
    identity: str
    path: Path


@dataclass(frozen=True)
class Input:
    path: Path
    digest: str


@dataclass(frozen=True)
class PathBinding:
    """A logical path whose filesystem alias selected a physical target."""

    alias: Path
    target: Path


@dataclass(frozen=True)
class Edge:
    owner: str
    target: str
    relationship: str


@dataclass
class SourceScope:
    """Operation-local reads and declarations, including already cached inputs."""

    inputs: dict[Path, str] = data_field(default_factory=lambda: dict[Path, str]())
    edges: set[Edge] = data_field(default_factory=lambda: set[Edge]())
    path_bindings: dict[str, PathBinding] = data_field(
        default_factory=lambda: dict[str, PathBinding]()
    )


@dataclass(frozen=True)
class Snapshot:
    inputs: tuple[Input, ...]
    edges: tuple[Edge, ...]
    path_bindings: tuple[PathBinding, ...] = ()

    def owned_sources(self, root: Path) -> frozenset[Path]:
        """Follow File edges only; sharing and folder placement never imply ownership."""
        owned = {root.resolve()}
        while True:
            children = {
                Path(edge.target)
                for edge in self.edges
                if edge.relationship == "file" and Path(edge.owner) in owned
            }
            if children <= owned:
                return frozenset(owned)
            owned.update(children)

    @property
    def digest(self) -> str:
        value = hashlib.sha256()
        for item in self.inputs:
            for field in (str(item.path), item.digest):
                data = field.encode("utf-8")
                value.update(len(data).to_bytes(8, "big"))
                value.update(data)
        for edge in self.edges:
            for field in (edge.owner, edge.target, edge.relationship):
                data = field.encode("utf-8")
                value.update(len(data).to_bytes(8, "big"))
                value.update(data)
        for binding in self.path_bindings:
            for field in (str(binding.alias), str(binding.target)):
                data = field.encode("utf-8")
                value.update(len(data).to_bytes(8, "big"))
                value.update(data)
        return value.hexdigest()

    def verify(self) -> None:
        for item in self.inputs:
            if content_digest(item.path) != item.digest:
                raise PlainEDAError("INPUT_CHANGED", "A resolved input changed.", str(item.path))
        self.verify_bindings()

    def verify_consistent(self, other: Snapshot) -> None:
        """Guard a comparison without combining its operands' captured closures."""
        inputs = {_path_key(item.path): item for item in self.inputs}
        for item in other.inputs:
            previous = inputs.get(_path_key(item.path))
            if previous is not None and previous.digest != item.digest:
                raise PlainEDAError("INPUT_CHANGED", "A resolved input changed.", str(item.path))
        bindings = {_path_key(item.alias): item for item in self.path_bindings}
        for binding in other.path_bindings:
            previous = bindings.get(_path_key(binding.alias))
            if previous is not None and _path_key(previous.target) != _path_key(binding.target):
                raise PlainEDAError(
                    "INPUT_CHANGED",
                    "A source path selected a different filesystem target during comparison.",
                    str(binding.alias),
                    "Restore the original link target or resolve the source again.",
                )
        self.verify()
        other.verify()

    def verify_bindings(self) -> None:
        """Ensure every selected alias still resolves to its captured target."""
        for binding in self.path_bindings:
            if _path_key(binding.alias.resolve()) != _path_key(binding.target):
                raise PlainEDAError(
                    "INPUT_CHANGED",
                    "A source path now selects a different filesystem target.",
                    str(binding.alias),
                    "Restore the original link target or resolve the source again.",
                )

    @property
    def publication_inputs(self) -> tuple[tuple[Path, str], ...]:
        return tuple((item.path, item.digest) for item in self.inputs)


def _path_key(path: Path) -> str:
    """Compare resolved filesystem paths using the host platform's path rules."""
    return os.path.normcase(os.path.abspath(path))


@dataclass(frozen=True)
class Resolved[T]:
    value: T
    document: Table
    semantic_digest: str
    snapshot: Snapshot
    origins: tuple[Origin, ...]


class SourceGraph:
    """One operation's source closure; membership comes only from declared edges."""

    def __init__(
        self,
        declared: tuple[DeclaredSource, ...] = (),
        *,
        portable: bool = False,
        locations: tuple[tuple[Path, Path], ...] = (),
        references: Callable[[str, SourceGraph], Path] | None = None,
    ):
        if len({item.identity for item in declared}) != len(declared):
            raise PlainEDAError("REFERENCE_AMBIGUOUS", "Declared source identities must be unique.")
        self.declared = {item.identity: Path(os.path.abspath(item.path)) for item in declared}
        self.portable = portable
        self.references = references
        # A staged tree is read where it physically exists, but relative references
        # retain their final declaration location. Never rewrite authored locators
        # just to validate a candidate publication.
        self.locations = tuple(
            (physical.resolve(), logical.resolve()) for physical, logical in locations
        )
        for index, (physical, logical) in enumerate(self.locations):
            if any(
                physical.is_relative_to(previous)
                or previous.is_relative_to(physical)
                or logical.is_relative_to(expected)
                or expected.is_relative_to(logical)
                for previous, expected in self.locations[:index]
            ):
                raise PlainEDAError("SOURCE_LOCATION_CONFLICT", "Staged source locations overlap.")
        self._documents: dict[Path, Table] = {}
        self._inputs: dict[Path, str] = {}
        self._path_bindings: dict[str, PathBinding] = {}
        self._edges: list[Edge] = []
        self._edge_set: set[Edge] = set()
        self._scopes: list[SourceScope] = []
        self._origins: list[Origin] = []
        self._owners: dict[int, tuple[Table, Path]] = {}
        self._equivalent_owners: dict[Table, set[Path]] = {}
        self._field_owners: dict[int, tuple[Table, dict[str, Path]]] = {}
        self._compositions: dict[tuple[Compose, Path], tuple[Table, tuple[Origin, ...]]] = {}

    def record_composition(
        self, selected: Compose, owner: Path, document: Table, origins: tuple[Origin, ...]
    ) -> None:
        """Retain only resolved composition metadata needed by a selected-field query."""
        self._compositions[selected, owner.resolve()] = document, origins

    def composition_resolution(
        self, selected: Compose, owner: Path
    ) -> tuple[Table, tuple[Origin, ...]]:
        result = self._compositions.get((selected, owner.resolve()))
        if result is None:
            raise PlainEDAError(
                "PROVENANCE_UNAVAILABLE",
                "This composition was not part of the loaded source.",
                str(owner),
            )
        return result

    def _bind(self, document: Table, owner: Path) -> None:
        self._owners[id(document)] = (document, owner)
        self._field_owners[id(document)] = (document, {key: owner for key, _ in document.entries})
        self._equivalent_owners.setdefault(document, set()).add(owner)
        for _, value in document.entries:
            if isinstance(value, Table):
                self._bind(value, owner)
            elif isinstance(value, tuple):
                for item in value:
                    if isinstance(item, Table):
                        self._bind(item, owner)

    def owner(self, document: Table, fallback: Path) -> Path:
        """Locate a child relationship at its declaration, including inherited values."""
        fields = self._field_owners.get(id(document))
        if fields is not None and fields[0] is document and relationship(document):
            locator = next(
                key for key in ("file", "ref", "compose", "inline") if document.get(key) is not None
            )
            if locator in fields[1]:
                return fields[1][locator]
        bound = self._owners.get(id(document))
        if bound is not None and bound[0] is document:
            return bound[1]
        candidates = self._equivalent_owners.get(document, set())
        if len(candidates) == 1:
            return next(iter(candidates))
        if len(candidates) > 1:
            raise PlainEDAError(
                "REFERENCE_AMBIGUOUS", "Composed child has ambiguous source origins."
            )
        return fallback

    def field_owner(self, document: Table, field: str, fallback: Path) -> Path:
        """Keep a locator at the declaration that supplied that particular field."""
        bound = self._field_owners.get(id(document))
        if bound is not None and bound[0] is document and field in bound[1]:
            return bound[1][field]
        return self.owner(document, fallback)

    def _merged(self, base: Table, overlay: Table, result: Table, fallback: Path) -> None:
        previous_fields = {key for key, _ in base.entries}
        owners = {
            key: self.field_owner(overlay, key, fallback)
            if overlay.get(key) is not None
            else self.field_owner(base, key, fallback)
            if key in previous_fields
            else fallback
            for key, _ in result.entries
        }
        base_owner = self.owner(base, fallback) if base.entries else fallback
        # An empty overlay here is also used as the "no overlay" edit marker.
        # It has no locator or authored field whose origin could be ambiguous.
        owner = self.owner(overlay, base_owner) if overlay.entries else base_owner
        self._owners[id(result)] = (result, owner)
        self._field_owners[id(result)] = (result, owners)

    def _projected(
        self,
        before: Table,
        after: Table,
        fallback: Path,
        selector: tuple[str, str] | None = None,
    ) -> None:
        self._owners[id(after)] = (after, self.owner(before, fallback))
        self._field_owners[id(after)] = (
            after,
            {key: self.field_owner(before, key, fallback) for key, _ in after.entries},
        )
        for key, value in after.entries:
            original = before.get(key)
            if isinstance(value, Table) and isinstance(original, Table):
                self._projected(original, value, fallback)
            elif isinstance(value, tuple) and isinstance(original, tuple):
                if selector is None or selector[0] != key or not selector[1]:
                    continue
                for row in value:
                    if not isinstance(row, Table):
                        continue
                    selected = self._projected_source(original, selector[1], key)
                    if selected is not None:
                        self._projected(selected, row, fallback)

    @staticmethod
    def _projected_source(
        original: tuple[object, ...], selector: str, collection: str
    ) -> Table | None:
        """Resolve a projected row by its authored key or structural query."""
        selected_key, explicit, selected_value = selector_parts(selector)
        if explicit and selected_key == "index":
            if not selected_value.isascii() or not selected_value.isdecimal():
                raise PlainEDAError(
                    "PROVENANCE_UNAVAILABLE",
                    "A projected structural selector is invalid.",
                    f"{collection}[{selector}]",
                )
            index = int(selected_value)
            if index >= len(original):
                raise PlainEDAError(
                    "PROVENANCE_UNAVAILABLE",
                    "A projected structural selector no longer identifies its source row.",
                    f"{collection}[{selector}]",
                )
            candidate = original[index]
            return candidate if isinstance(candidate, Table) else None
        if not explicit:
            selected_key = "id"
        matches = tuple(
            item
            for item in original
            if isinstance(item, Table) and item.get(selected_key) == selected_value
        )
        if len(matches) > 1:
            raise PlainEDAError(
                "REFERENCE_AMBIGUOUS",
                "A projected source selector matches multiple rows.",
                f"{collection}[{selector}]",
            )
        if not matches:
            raise PlainEDAError(
                "PROVENANCE_UNAVAILABLE",
                "A projected source selector has no matching source row.",
                f"{collection}[{selector}]",
            )
        return matches[0]

    def _selector_owner(self, document: Table, path: tuple[str, ...], fallback: Path) -> Path:
        if not path:
            return fallback
        field, _ = field_part(path[-1])
        parent = lookup(document, path[:-1]) if len(path) > 1 else document
        return self.field_owner(parent, field, fallback) if isinstance(parent, Table) else fallback

    def compose(
        self,
        composition: Composition,
        blank: Table,
        provider: Callable[[str], Table | Composition],
        *,
        owner: Path,
        initial: Table | None = None,
        source_provider: Callable[[Overlay], Table | Composition] | None = None,
    ) -> Composed:
        """Evaluate the shared instruction stream with declaration provenance attached."""

        def edited(before: Table, after: Table, edit: Edit, key: str, leaf: bool) -> None:
            self._merged(before, Table(), after, owner)
            if leaf and after.get(key) is not None:
                context = (
                    self._selector_owner(blank, edit.path, owner)
                    if edit.kind is EditKind.DEFAULT
                    else owner
                )
                self._field_owners[id(after)][1][key] = context
                value = after.get(key)
                children = value if isinstance(value, tuple) else (value,)
                for child in children:
                    if isinstance(child, Table) and id(child) not in self._owners:
                        self._bind(child, context)

        def default_source(path: tuple[str, ...]) -> str:
            value = lookup(blank, path)
            if value is None or isinstance(value, Table | tuple):
                return ""
            context = self._selector_owner(blank, path, owner)
            return str(context) if context != owner else ""

        return resolve(
            composition,
            blank,
            provider,
            initial=initial,
            source_provider=source_provider,
            merge_observer=lambda base, overlay, result: self._merged(base, overlay, result, owner),
            edit_observer=edited,
            default_source=default_source,
            owner=owner,
            projection_observer=lambda before, after, selector: self._projected(
                before, after, owner, selector
            ),
        )

    def locator(self, value: str, owner: Path | None = None) -> Path:
        if value.startswith("id:"):
            identity = value[3:]
            selected = self.declared.get(identity)
            if selected is None:
                raise PlainEDAError("REFERENCE_NOT_FOUND", "Unknown declared identity.", identity)
            return self.physical(selected)
        path = Path(value)
        win = PureWindowsPath(value)
        posix = PurePosixPath(value)
        if (
            path.is_absolute()
            or posix.is_absolute()
            or win.is_absolute()
            or bool(win.drive)
            or value.startswith("\\\\")
        ):
            if self.portable:
                raise PlainEDAError("NONPORTABLE_REFERENCE", "Absolute source locator.", value)
            return self.physical(path)
        prefix, separator, _ = value.partition(":")
        if separator and len(prefix) > 1:
            if self.references is None:
                raise PlainEDAError(
                    "REFERENCE_NOT_FOUND",
                    "Select a library provider for this logical reference.",
                    value,
                )
            return self.physical(self.references(value, self))
        base = self.location(owner).parent if owner is not None else Path.cwd()
        return self.physical(base / path)

    def location(self, path: Path) -> Path:
        """The declared location of a staged file, used only to resolve its locators."""
        path = path.resolve()
        for physical, logical in self.locations:
            if path.is_relative_to(physical):
                return logical / path.relative_to(physical)
        return path

    def physical(self, path: Path) -> Path:
        """Read candidate-owned inputs from staging and external inputs in place."""
        alias = Path(os.path.abspath(path))
        for physical, logical in self.locations:
            if alias.is_relative_to(logical):
                return physical / alias.relative_to(logical)
        target = alias.resolve()
        self._record_path_binding(alias, target)
        return target

    def _record_path_binding(self, alias: Path, target: Path) -> None:
        """Remember filesystem aliases so retargeting cannot change a graph selection."""
        key = _path_key(alias)
        previous = self._path_bindings.get(key)
        if previous is not None and _path_key(previous.target) != _path_key(target):
            raise PlainEDAError(
                "INPUT_CHANGED",
                "A source path selected a different filesystem target during resolution.",
                str(alias),
                "Restore the original link target or resolve the source again.",
            )
        # Record ordinary paths too. A later reparse point can replace a directory
        # that was initially traversed as a normal path, including with byte-identical
        # content; its first physical selection is still part of this graph snapshot.
        binding = previous or PathBinding(alias, target)
        self._path_bindings[key] = binding
        for scope in self._scopes:
            scope.path_bindings[key] = binding

    def observe(self, path: Path, *, allow_absent: bool = False) -> str:
        path = self.physical(path)
        current = content_digest(path)
        if current == "absent" and not allow_absent:
            raise PlainEDAError("SOURCE_NOT_FOUND", "A declared input is missing.", str(path))
        previous = self._inputs.get(path)
        if previous is not None and previous != current:
            raise PlainEDAError("INPUT_CHANGED", "Input changed during resolution.", str(path))
        self._inputs[path] = current
        for scope in self._scopes:
            scope.inputs[path] = current
        return current

    def record(self, owner: str, target: str, relationship: str) -> None:
        edge = Edge(owner, target, relationship)
        if edge not in self._edge_set:
            self._edge_set.add(edge)
            self._edges.append(edge)
        for scope in self._scopes:
            scope.edges.add(edge)

    @contextmanager
    def scope(self) -> Generator[SourceScope]:
        """Capture one nested artifact without copying every prior graph prefix.

        Resolution caches remain shared. Input verification still rechecks each
        actual read; a later full snapshot guards the complete parent closure.
        """
        scope = SourceScope()
        self._scopes.append(scope)
        try:
            yield scope
        finally:
            self._scopes.pop()

    def document(self, path: Path) -> Table:
        path = self.physical(path)
        if path not in self._documents:
            payload = self.read_bytes(path)
            try:
                self._documents[path] = loads(payload.decode("utf-8"), str(path))
            except UnicodeError as exc:
                raise PlainEDAError("INVALID_TOML", str(exc), str(path)) from exc
            self._bind(self._documents[path], path)
        self.observe(path)
        return self._documents[path]

    def read_bytes(self, path: Path, *, limit: int | None = None) -> bytes:
        """Bind the consumed bytes of a declared source or asset to its input digest."""
        path = self.physical(path)
        if path.exists() and not path.is_file():
            raise PlainEDAError("SOURCE_NOT_FILE", "Select a declared regular file.", str(path))
        if limit is not None:
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                size = None
            if size is not None and size > limit:
                raise PlainEDAError("SOURCE_LIMIT", "The source exceeds its byte limit.", str(path))
        before = self.observe(path)
        if limit is not None and path.stat().st_size > limit:
            raise PlainEDAError("SOURCE_LIMIT", "The source exceeds its byte limit.", str(path))
        with path.open("rb") as stream:
            payload = stream.read(limit + 1 if limit is not None else -1)
        if limit is not None and len(payload) > limit:
            raise PlainEDAError("SOURCE_LIMIT", "The source exceeds its byte limit.", str(path))
        if bytes_digest(payload) != before:
            raise PlainEDAError("INPUT_CHANGED", "Read bytes differ from the snapshot.", str(path))
        self.observe(path)
        return payload

    def snapshot(self, scope: SourceScope | None = None) -> Snapshot:
        inputs = self._inputs if scope is None else scope.inputs
        edges = self._edges if scope is None else scope.edges
        path_bindings = self._path_bindings if scope is None else scope.path_bindings
        result = Snapshot(
            tuple(
                Input(path, value)
                for path, value in sorted(inputs.items(), key=lambda item: str(item[0]))
            ),
            tuple(
                sorted(set(edges), key=lambda edge: (edge.owner, edge.relationship, edge.target))
            ),
            tuple(
                sorted(
                    path_bindings.values(),
                    key=lambda binding: (_path_key(binding.alias), _path_key(binding.target)),
                )
            ),
        )
        result.verify()
        return result

    def documents(self) -> tuple[tuple[Path, Table], ...]:
        """Expose only consumed source documents, bound to the operation snapshot."""
        return tuple(sorted(self._documents.items(), key=lambda item: str(item[0])))

    def resolve_table(
        self,
        selected: Source | Path,
        *,
        owner: Path | None = None,
        expected_schema: str = "",
        allow_compose: bool = True,
    ) -> Table:
        def evaluate(
            item: Source | Path,
            parent: Path | None,
            active: tuple[tuple[Path, tuple[str, ...]], ...],
            relation: str = "",
        ) -> Table:
            if len(active) > 128:
                raise PlainEDAError("DEPENDENCY_DEPTH", "Source graph exceeds 128 levels.")
            entry_path = self.physical(item) if isinstance(item, Path) else None
            if isinstance(item, Path):
                item = Ref(str(entry_path))
            if isinstance(item, Inline):
                if parent is not None and id(item.document) not in self._owners:
                    self._bind(item.document, parent)
                return item.document
            if isinstance(item, File | Ref):
                path = entry_path if entry_path is not None else self.locator(item.locator, parent)
                selection = (path, item.section)
                if selection in active:
                    raise PlainEDAError(
                        "DEPENDENCY_CYCLE",
                        " → ".join(
                            str(path) + ("#" + ".".join(section) if section else "")
                            for path, section in (*active, selection)
                        ),
                    )
                self.record(
                    str(parent or "root"),
                    str(path),
                    relation
                    or (
                        "root"
                        if entry_path is not None
                        else "file"
                        if isinstance(item, File)
                        else "ref"
                    ),
                )
                document = evaluate(source(self.document(path)), path, (*active, selection))
                if item.identity and document.get("id") != item.identity:
                    raise PlainEDAError(
                        "REFERENCE_ID_MISMATCH", "Wrong referenced identity.", str(path)
                    )
                if item.schema and document.get("schema") != item.schema:
                    raise PlainEDAError(
                        "SOURCE_DOMAIN_MISMATCH", "Wrong referenced schema.", str(path)
                    )
                if item.section:
                    selected = table(lookup(document, item.section), ".".join(item.section))
                    document = evaluate(
                        source(selected), self.owner(selected, path), (*active, selection)
                    )
                return document

            if not allow_compose:
                raise PlainEDAError(
                    "COMPOSITION_SCOPE_UNSUPPORTED",
                    "This scope does not support whole-artifact composition.",
                    str(parent or owner or ""),
                    "Create an independent template clone and declare shared definitions.",
                )

            def provide(locator: str) -> Table:
                return evaluate(Ref(locator), parent, active, "compose")

            def selected_source(operation: Overlay) -> Table:
                return evaluate(
                    Ref(
                        operation.reference, operation.identity, operation.schema, operation.section
                    ),
                    parent,
                    active,
                    "compose",
                )

            blank = (
                evaluate(source(item.blank), self.owner(item.blank, parent or Path.cwd()), active)
                if item.blank.entries
                else Table()
            )
            result = self.compose(
                item.operations,
                blank,
                provide,
                owner=parent if parent is not None else Path.cwd(),
                source_provider=selected_source,
            )
            self._origins.extend(result.origins)
            self.record_composition(item, parent or Path.cwd(), result.document, result.origins)
            return result.document

        result = evaluate(selected, owner, ())
        if expected_schema and result.get("schema") != expected_schema:
            raise PlainEDAError(
                "SOURCE_DOMAIN_MISMATCH", "Unexpected source schema.", str(owner or "")
            )
        return result

    def resolve[T](
        self,
        selected: Source | Path,
        decoder: Callable[[Table], T],
        *,
        owner: Path | None = None,
        expected_schema: str = "",
    ) -> Resolved[T]:
        document = self.resolve_table(selected, owner=owner, expected_schema=expected_schema)
        value = decoder(document)
        return Resolved(value, document, digest(document), self.snapshot(), tuple(self._origins))
