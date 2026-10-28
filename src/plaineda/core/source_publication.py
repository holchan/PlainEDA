"""Publish a file-root source, owned children and optional index update together."""

from collections.abc import Callable
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.library import Index, Registration
from plaineda.core.package_layout import PackageLayout
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.resolution import Resolver
from plaineda.core.source_clone import Clone
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication


def publish(
    candidate: Clone,
    destination: Path,
    state: Path,
    resolver: Resolver,
    loader: Callable[[Path, SourceGraph], object],
    *,
    registration: Registration | None = None,
) -> None:
    children = PackageLayout.source(destination).bundle
    payloads = dict(candidate.files)
    publication = Publication(destination, state, inputs=candidate.snapshot.publication_inputs)
    owned = (
        Publication(
            destination.parent / children, state, inputs=candidate.snapshot.publication_inputs
        )
        if len(payloads) > 1
        else None
    )
    membership = registration.publication(state) if registration else None
    members = (publication, *((owned,) if owned else ()), *((membership,) if membership else ()))
    with PublicationGroup(members) as group:
        publication.staged.write_bytes(payloads.pop(candidate.root))
        locations = [(publication.staged, destination)]
        if owned:
            owned.staged.mkdir()
            for relative, payload in payloads.items():
                path = owned.staged / Path(relative).relative_to(children)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
            locations.append((owned.staged, destination.parent / children))
        if registration is not None and membership is not None:
            registration.stage(membership.staged)
            locations.append((membership.staged, registration.path))
        loader(publication.staged, resolver.source_graph(locations=tuple(locations)))
        candidate.snapshot.verify()

        def validate() -> None:
            loader(destination, resolver.source_graph())
            if (
                registration is not None
                and Index.read(load(registration.path)) != registration.index
            ):
                raise PlainEDAError(
                    "CANDIDATE_CHANGED",
                    "The library index changed before commit.",
                    str(registration.path),
                )

        group.commit(validate)
