"""Copy declared owned sources while retaining intentional shared dependencies."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from plaineda.core.composition import relationship
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, dumps, sequence, table, text
from plaineda.core.source_graph import File, Snapshot, SourceGraph
from plaineda.core.source_text import patch_strings
from plaineda.core.values import CanonicalPath

type Relocate = Callable[[str, str], str]
type Visit = Callable[[Value], Value]


@dataclass(frozen=True)
class Rewritten:
    document: Table
    handled: frozenset[str] = frozenset()


type DocumentRewriter = Callable[[Table, Relocate, Visit], Rewritten]


def staging_member_path(root: Path, relative: str) -> Path:
    """Return one confined package member, refusing traversal through links."""
    canonical = CanonicalPath(relative).value
    root = Path(os.path.abspath(root))
    path = root.joinpath(*PurePosixPath(canonical).parts)
    for candidate in reversed((path, *path.parents)):
        if candidate.is_symlink() or candidate.is_junction():
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED",
                "A staged package cannot write through a symlink or junction.",
                str(candidate),
            )
    resolved_root = root.resolve()
    if not path.resolve().is_relative_to(resolved_root):
        raise PlainEDAError(
            "PATH_ESCAPE", "A package member resolves outside its staging directory.", relative
        )
    return path


@dataclass(frozen=True)
class Clone:
    """A guarded package candidate, ready for the caller's publication transaction."""

    root: str
    files: tuple[tuple[str, bytes], ...]
    snapshot: Snapshot

    def write(self, target: Path) -> None:
        self.snapshot.verify()
        root = Path(os.path.abspath(target))
        if not self.files:
            raise PlainEDAError("INVALID_CLONE", "A clone must contain at least one file.")
        root_name = CanonicalPath(self.root).value
        if "/" in root_name:
            raise PlainEDAError("INVALID_CLONE", "A clone root must be a file name.", self.root)
        names: set[str] = set()
        paths: list[Path] = []
        root_members = 0
        for relative, payload in self.files:
            path = staging_member_path(root, relative)
            canonical = CanonicalPath(relative).value
            folded = canonical.casefold()
            if folded in names:
                raise PlainEDAError(
                    "CLONE_PATH_COLLISION", "Clone members select the same package path.", relative
                )
            if type(payload) is not bytes:
                raise PlainEDAError(
                    "INVALID_CLONE", "Clone member payloads must be bytes.", relative
                )
            if path.exists():
                raise PlainEDAError(
                    "DESTINATION_EXISTS",
                    "A clone cannot overwrite an existing staged member.",
                    str(path),
                )
            for parent in path.parents:
                if parent == root.parent:
                    break
                if parent.exists() and not parent.is_dir():
                    raise PlainEDAError(
                        "DESTINATION_EXISTS",
                        "A clone member parent is occupied by a file.",
                        str(parent),
                    )
            names.add(folded)
            paths.append(path)
            if canonical == root_name:
                root_members += 1
        if root_members != 1:
            raise PlainEDAError(
                "INVALID_CLONE", "A clone must contain exactly one file matching its root name."
            )
        for name in names:
            parts = name.split("/")
            if any("/".join(parts[:index]) in names for index in range(1, len(parts))):
                raise PlainEDAError(
                    "CLONE_PATH_COLLISION",
                    "A clone file cannot also be a parent directory.",
                    name,
                )
        root.mkdir(parents=True, exist_ok=True)
        for (relative, payload), path in zip(self.files, paths, strict=True):
            path.parent.mkdir(parents=True, exist_ok=True)
            path = staging_member_path(root, relative)
            path.write_bytes(payload)
        self.snapshot.verify()


def clone(
    graph: SourceGraph,
    source: Path,
    destination: Path,
    *,
    identity: str,
    name: str,
    owned_directory: str = "",
    rewrite_document: DocumentRewriter | None = None,
    snapshot: Snapshot | None = None,
    root_document: Table | None = None,
) -> Clone:
    """Preserve package boundaries; ownership comes exclusively from typed graph edges.

    A caller publishing a standalone root file can reserve a sidecar directory for
    its copied children. Directory publications need no prefix. Assets belong to
    their declaring source; assets reached only through Ref remain shared too.
    A scoped snapshot and root document can materialize an Inline owned artifact
    without cloning unrelated children of its containing source.
    """
    source, destination = source.resolve(), destination.resolve()
    if owned_directory:
        CanonicalPath(owned_directory)
    snapshot = snapshot if snapshot is not None else graph.snapshot()
    snapshot.verify()
    owned = snapshot.owned_sources(source)
    assets: set[Path] = set()
    assets.update(
        Path(edge.target)
        for edge in snapshot.edges
        if edge.relationship == "asset" and Path(edge.owner) in owned
    )
    paths: dict[Path, Path] = {source: destination}
    for path in sorted((owned | assets) - {source}):
        relative = (
            path.relative_to(source.parent)
            if path.is_relative_to(source.parent)
            else Path("owned")
            / hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
            / path.name
        )
        # Standalone-file publication reserves a named owned-source bundle.
        # Re-cloning replaces that wrapper, rather than nesting it every generation.
        if owned_directory and relative.parts[0] == source.stem + ".sources":
            relative = Path(*relative.parts[1:])
        paths[path] = destination.parent / owned_directory / relative
    targets = [str(path).casefold() for path in paths.values()]
    if len(set(targets)) != len(targets):
        raise PlainEDAError("CLONE_PATH_COLLISION", "Owned sources select the same destination.")

    def locator(value: str, owner: Path, target: Path, kind: str) -> str:
        if not value:
            return value
        # Provider qualification is preserved verbatim. It never denotes ownership.
        prefix, separator, _ = value.partition(":")
        if separator and len(prefix) > 1 and not Path(value).is_absolute():
            if kind == "file":
                File(value)
            if kind in {"ref", "compose"}:
                return value
        selected = graph.locator(value, owner)
        if kind in {"file", "asset"}:
            if selected not in paths:
                raise PlainEDAError(
                    "CLONE_OWNERSHIP_MISMATCH",
                    "An owned source is absent from the resolved closure.",
                    f"{owner}: {value}",
                )
            selected = paths[selected]
        elif kind == "compose" and selected in paths:
            selected = paths[selected]
        else:
            selected = graph.location(selected)
        if graph.locator(value, target) == selected:
            # Keep authored spelling whenever it still selects the required source:
            # absolute shared refs and unchanged relative scopes need no relocation.
            return value
        try:
            result = Path(os.path.relpath(selected, target.parent)).as_posix()
        except ValueError:
            if kind in {"file", "asset"}:
                raise PlainEDAError(
                    "CLONE_OWNERSHIP_MISMATCH", "Owned files must stay portable."
                ) from None
            result = selected.as_posix()
        return result

    def rewrite(value: Value, owner: Path, target: Path) -> Value:
        if isinstance(value, tuple):
            return tuple(rewrite(row, owner, target) for row in value)
        if not isinstance(value, Table):
            return value
        if relationship(value) and value.get("compose") is None:
            kind = "file" if value.get("file") is not None else "ref"
            if value.get(kind) is not None:
                return value.with_field(
                    kind, locator(text(value.require(kind)), owner, target, kind)
                )
        adapted = (
            rewrite_document(
                value,
                lambda selected, kind: locator(selected, owner, target, kind),
                lambda child: rewrite(child, owner, target),
            )
            if rewrite_document is not None
            else Rewritten(value)
        )
        result = adapted.document
        for key, child in adapted.document.entries:
            if key in adapted.handled or key in {
                "properties",
                "defaults",
                "values",
                "settings",
            }:
                continue
            if key == "compose":
                operations: list[Table] = []
                for raw in sequence(child):
                    operation = table(rewrite(raw, owner, target))
                    if operation.get("source") is not None:
                        operation = operation.with_field(
                            "source",
                            locator(
                                text(operation.require("source")),
                                owner,
                                target,
                                "compose",
                            ),
                        )
                    operations.append(operation)
                result = result.with_field(key, tuple(operations))
            else:
                result = result.with_field(key, rewrite(child, owner, target))
        return result

    files: list[tuple[str, bytes]] = []
    for path, target in sorted(paths.items(), key=lambda item: str(item[1])):
        if path in owned:
            raw = (
                root_document
                if path == source and root_document is not None
                else graph.document(path)
            )
            if path == source and (relationship(raw) or not raw.get("schema")):
                raise PlainEDAError(
                    "CLONE_ROOT_RELATION",
                    "Select a complete artifact source as the template.",
                    str(path),
                )
            document = table(rewrite(raw, path, target))
            if path == source:
                document = document.with_field("id", identity).with_field("name", name)
            if path == source and root_document is not None:
                # A selected Inline owned artifact has no standalone source text
                # to patch. Its declared children still use ordinary graph cloning.
                payload = dumps(document).encode("utf-8")
            else:
                payload = patch_strings(
                    graph.read_bytes(path).decode("utf-8"), raw, document
                ).encode("utf-8")
        else:
            payload = graph.read_bytes(path)
        files.append((target.relative_to(destination.parent).as_posix(), payload))
    snapshot.verify()
    return Clone(destination.name, tuple(files), snapshot)
