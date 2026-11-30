"""Publish explicit library membership without inferring it from folder contents."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, sequence, table, text
from plaineda.core.resolution import Reference
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication, content_digest

SCHEMA = "plaineda/library-index/1"


@dataclass(frozen=True)
class Entry:
    identity: str
    locator: str

    def __post_init__(self) -> None:
        reference = Reference.parse(self.identity)
        if reference.provider:
            expected = reference.domain + ":" + reference.path.value
            raise PlainEDAError(
                "INVALID_LIBRARY",
                f"Library entry {self.identity!r} must use the unqualified ID {expected!r}.",
                self.identity,
            )
        if reference.section or not self.locator or any(ord(char) < 32 for char in self.locator):
            raise PlainEDAError("INVALID_LIBRARY", "Select a complete identity and file locator.")


@dataclass(frozen=True)
class Index:
    entries: tuple[Entry, ...] = ()

    def __post_init__(self) -> None:
        if len({entry.identity for entry in self.entries}) != len(self.entries):
            raise PlainEDAError("REFERENCE_AMBIGUOUS", "Duplicate declared library identity.")
        object.__setattr__(
            self,
            "entries",
            tuple(sorted(self.entries, key=lambda entry: (entry.identity, entry.locator))),
        )

    @classmethod
    def read(cls, document: Table) -> Index:
        if document.get("schema") != SCHEMA or {key for key, _ in document.entries} != {
            "schema",
            "artifacts",
        }:
            raise PlainEDAError("INVALID_LIBRARY", "Select a declared PlainEDA library index.")
        entries: list[Entry] = []
        for raw in sequence(document.require("artifacts")):
            row = table(raw)
            if {key for key, _ in row.entries} != {"id", "path"}:
                raise PlainEDAError("INVALID_LIBRARY", "Library entries contain id and path.")
            entries.append(Entry(text(row.require("id")), text(row.require("path"))))
        return cls(tuple(entries))

    def document(self) -> Table:
        return Table(
            (
                (
                    "artifacts",
                    tuple(
                        Table((("id", entry.identity), ("path", entry.locator)))
                        for entry in self.entries
                    ),
                ),
                ("schema", SCHEMA),
            )
        )


@dataclass(frozen=True)
class Registration:
    path: Path
    index: Index
    initial: str
    changed: bool

    def publication(
        self, state: Path, *, input_guard: Callable[[], None] | None = None
    ) -> Publication:
        return Publication(
            self.path,
            state,
            replace=self.initial != "absent",
            inputs=((self.path, self.initial),),
            input_guard=input_guard,
        )

    def stage(self, candidate: Path) -> None:
        candidate.write_text(dumps(self.index.document()), encoding="utf-8", newline="\n")


def registration(root: Path, identity: str, artifact: Path) -> Registration:
    """Plan explicit membership for an existing or staged source without publishing it."""
    root, artifact = root.resolve(), artifact.resolve()
    path = root / "plaineda-library.toml"
    if path.exists():
        graph = SourceGraph()
        index = Index.read(graph.document(path))
        initial = graph.observe(path)
    else:
        initial, index = "absent", Index()
    try:
        locator = Path(os.path.relpath(artifact, root)).as_posix()
    except ValueError:
        locator = artifact.as_posix()
    new = Entry(identity, locator)
    for entry in index.entries:
        if entry.identity != identity:
            continue
        previous = Path(entry.locator)
        previous = (previous if previous.is_absolute() else root / previous).resolve()
        if previous != artifact:
            raise PlainEDAError(
                "LIBRARY_NAME_CONFLICT", "This identity already names another source.", identity
            )
        return Registration(path, index, initial, False)
    updated = Index((*index.entries, new))
    return Registration(path, updated, initial, True)


def register(root: Path, identity: str, artifact: Path, state: Path) -> None:
    """Add one existing source; reject rebinding a name to another source generation."""
    artifact = artifact.resolve()
    if not artifact.is_file():
        raise PlainEDAError(
            "REFERENCE_NOT_FOUND", "Register an existing source file.", str(artifact)
        )
    update = registration(root, identity, artifact)
    if not update.changed:
        return
    with Publication(
        update.path,
        state,
        replace=update.initial != "absent",
        inputs=((update.path, update.initial), (artifact, content_digest(artifact))),
    ) as publication:
        update.stage(publication.staged)
        publication.commit(lambda candidate: Index.read(load(candidate)))
