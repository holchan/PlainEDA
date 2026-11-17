"""Publish a file-root source, owned children and optional index update together."""

from collections.abc import Callable
from pathlib import Path, PurePosixPath

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.library import Index, Registration
from plaineda.core.package_layout import PackageLayout
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.resolution import Resolver
from plaineda.core.source_clone import Clone, StagingTree, staging_member_path
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication
from plaineda.core.values import CanonicalPath

_StagingTree = StagingTree  # Kept as an internal test hook for race orchestration.


def _candidate_members(
    candidate: Clone, destination: Path, children: str
) -> tuple[tuple[str, bytes], ...]:
    """Validate a clone's complete file set before entering a publication transaction."""
    try:
        root = CanonicalPath(candidate.root).value
    except PlainEDAError as exc:
        raise PlainEDAError(
            "INVALID_CLONE", "The clone root must be a canonical file name."
        ) from exc
    if "/" in root or root != destination.name:
        raise PlainEDAError(
            "INVALID_CLONE", "The clone root must match the publication destination.", root
        )
    if not candidate.files:
        raise PlainEDAError("INVALID_CLONE", "A clone must contain at least one file.")

    names: set[str] = set()
    roots: list[tuple[str, bytes]] = []
    members: list[tuple[str, bytes]] = []
    for relative, payload in candidate.files:
        canonical = CanonicalPath(relative).value
        folded = canonical.casefold()
        if folded in names:
            raise PlainEDAError(
                "CLONE_PATH_COLLISION", "Clone members select the same package path.", relative
            )
        if type(payload) is not bytes:
            raise PlainEDAError("INVALID_CLONE", "Clone member payloads must be bytes.", relative)
        names.add(folded)
        parts = PurePosixPath(canonical).parts
        if canonical == root:
            roots.append((canonical, payload))
        elif len(parts) > 1 and parts[0] == children:
            members.append((canonical, payload))
        else:
            raise PlainEDAError(
                "INVALID_CLONE",
                "Clone children must stay inside the owned source bundle.",
                relative,
            )
    if len(roots) != 1:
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
    return (*roots, *members)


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
    candidate_files = _candidate_members(candidate, destination, children)
    payloads = dict(candidate_files)
    publication = Publication(
        destination,
        state,
        inputs=candidate.snapshot.publication_inputs,
        input_guard=candidate.snapshot.verify_bindings,
    )
    owned = (
        Publication(
            destination.parent / children,
            state,
            inputs=candidate.snapshot.publication_inputs,
            input_guard=candidate.snapshot.verify_bindings,
        )
        if len(payloads) > 1
        else None
    )
    membership = (
        registration.publication(state, input_guard=candidate.snapshot.verify_bindings)
        if registration
        else None
    )
    members = (publication, *((owned,) if owned else ()), *((membership,) if membership else ()))
    with PublicationGroup(members) as group:
        publication.staged.write_bytes(payloads.pop(candidate.root))
        locations = [(publication.staged, destination)]
        if owned:
            tree = StagingTree(owned.staged)
            try:
                tree.open()
                for relative in payloads:
                    suffix = PurePosixPath(relative).parts[1:]
                    tree.ensure_parent(PurePosixPath(*suffix).as_posix())
                for relative, payload in payloads.items():
                    suffix = PurePosixPath(relative).parts[1:]
                    tree.write_member(PurePosixPath(*suffix).as_posix(), payload)
                for relative in payloads:
                    suffix = PurePosixPath(relative).parts[1:]
                    staging_member_path(owned.staged, PurePosixPath(*suffix).as_posix())
            except BaseException:
                tree.remove_written()
                raise
            finally:
                tree.close()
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
