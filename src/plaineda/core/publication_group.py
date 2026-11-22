"""Journal related publications and restore their unchanged generations together."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from pathlib import Path
from types import TracebackType
from uuid import uuid4

from plaineda.core.transactions import Publication, atomic_json


class PublicationGroup(AbstractContextManager["PublicationGroup"]):
    def __init__(self, publications: tuple[Publication, ...]):
        if not publications or len({p.state.resolve() for p in publications}) != 1:
            raise ValueError("A publication group requires one shared recovery state.")
        destinations = tuple(p.destination.resolve() for p in publications)
        for index, destination in enumerate(destinations):
            if any(
                destination.is_relative_to(other) or other.is_relative_to(destination)
                for other in destinations[:index]
            ):
                raise ValueError("Publication group destinations overlap.")
        self.publications = publications
        self.identity = str(uuid4())
        self.path = publications[0].state / "groups" / self.identity / "journal.json"
        self.phase = "created"
        self.stack = ExitStack()

    def _journal(self, phase: str) -> None:
        atomic_json(
            self.path,
            {
                "schema": "plaineda/publication-group/1",
                "id": self.identity,
                "phase": phase,
                "members": [p.identity for p in self.publications],
            },
        )
        self.phase = phase

    def __enter__(self) -> PublicationGroup:
        try:
            for publication in self.publications:
                self.stack.enter_context(publication)
            self.path.parent.mkdir(parents=True)
            self._journal("preparing")
            for publication in self.publications:
                publication.join_group(self.identity)
            self._journal("prepared")
            return self
        except BaseException:
            self.stack.close()
            if self.path.exists():
                self._journal("aborted")
            raise

    def commit(self, validate: Callable[[], object] | None = None) -> None:
        self._journal("publishing")
        relocations: list[tuple[Path, Path]] = []
        for publication in self.publications:
            publication.commit(lambda _: None, relocations=tuple(relocations))
            relocations.append((publication.destination, publication.backup))
        for publication in self.publications:
            publication.guard_destination_bindings()
        if validate is not None:
            validate()
        for publication in self.publications:
            publication.guard_destination_bindings()
            publication.verify_inputs(tuple(relocations))
        for publication in self.publications:
            publication.guard_destination_bindings()
        self._journal("committed")
        for publication in self.publications:
            if not publication.keep_previous:
                publication.discard_previous()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        failure: Exception | None = None
        try:
            if self.phase != "committed":
                for publication in reversed(self.publications):
                    if publication.phase == "rollback_conflict":
                        failure = failure or (
                            exc
                            if isinstance(exc, Exception)
                            else RuntimeError("A publication member is in rollback conflict.")
                        )
                        continue
                    if publication.phase == "committed":
                        try:
                            publication.rollback()
                        except Exception as error:
                            failure = failure or error
                self._journal("conflict" if failure else "aborted")
        finally:
            self.stack.__exit__(exc_type, exc, traceback)
        if failure is not None and failure is not exc:
            raise failure from exc
