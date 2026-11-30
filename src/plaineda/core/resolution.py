"""Resolve logical artifact references without arbitrary search-order selection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import CanonicalPath
from plaineda.core.workspace import Workspace

DOMAINS = frozenset({"footprint", "symbol", "schematic", "board", "project", "analysis"})
PROVIDER_NAME = r"[A-Za-z][A-Za-z0-9_-]*"


def logical_reference(value: str) -> bool:
    """Recognize a logical source independently of the configured providers."""
    prefix, separator, _ = value.partition(":")
    return bool(separator) and prefix.partition("@")[0] in DOMAINS


@dataclass(frozen=True)
class ArtifactName:
    """A logical name has no filesystem interpretation or Windows device-name rules."""

    value: str

    def __post_init__(self) -> None:
        if (
            not self.value
            or len(self.value) > 1024
            or any(part in {"", ".", ".."} for part in self.value.split("/"))
            or any(ord(char) < 32 or ord(char) == 127 or char in "\\#" for char in self.value)
        ):
            raise PlainEDAError("INVALID_REFERENCE", "Invalid logical artifact name.", self.value)


@dataclass(frozen=True)
class Reference:
    domain: str
    path: ArtifactName
    section: str = ""
    provider: str = ""

    @classmethod
    def parse(cls, value: str) -> Reference:
        prefix, separator, rest = value.partition(":")
        domain, qualified, provider = prefix.partition("@")
        if (
            not separator
            or domain not in DOMAINS
            or qualified
            and not re.fullmatch(PROVIDER_NAME, provider)
        ):
            raise PlainEDAError("INVALID_REFERENCE", f"Invalid artifact reference {value!r}.")
        locator, delimiter, section = rest.partition("#")
        if delimiter and (not section or not section.replace("_", "").isalnum() or "#" in section):
            raise PlainEDAError("INVALID_REFERENCE", "Invalid artifact subresource.")
        return cls(domain, ArtifactName(locator), section, provider)


@dataclass(frozen=True)
class Provider:
    name: str
    root: Path

    def __post_init__(self) -> None:
        if not re.fullmatch(PROVIDER_NAME, self.name):
            raise PlainEDAError(
                "INVALID_PROVIDER",
                "A provider name requires letters, digits, underscores, or hyphens.",
            )
        CanonicalPath(self.name)


@dataclass(frozen=True)
class LibraryBinding:
    """Identify one explicit declaration independently of its target source."""

    index: Path
    identity: str
    target: Path


@dataclass(frozen=True)
class Resolver:
    providers: tuple[Provider, ...]

    def select(self, value: str | Path, graph: SourceGraph) -> Path:
        """Select a complete source and retain its library choice in the operation snapshot."""
        locator = value.as_posix() if isinstance(value, Path) else value
        if logical_reference(locator):
            reference = Reference.parse(locator)
            if reference.section:
                raise PlainEDAError(
                    "ARTIFACT_REFERENCE_REQUIRED", "Select a complete artifact, without #section."
                )
            return self.artifact(reference, graph)
        return graph.physical(Path(value))

    def source_graph(
        self, *, portable: bool = False, locations: tuple[tuple[Path, Path], ...] = ()
    ) -> SourceGraph:
        """Give all domains the same declared library context and closure tracking."""

        def resolve_reference(value: str, graph: SourceGraph) -> Path:
            reference = Reference.parse(value)
            if reference.section:
                raise PlainEDAError(
                    "ARTIFACT_REFERENCE_REQUIRED",
                    "Use a Ref section field to select an artifact subresource.",
                    value,
                )
            return self.artifact(reference, graph)

        return SourceGraph(portable=portable, locations=locations, references=resolve_reference)

    @classmethod
    def workspace(
        cls, workspace: Workspace | None, additional: tuple[Provider, ...] = ()
    ) -> Resolver:
        providers = (
            ()
            if workspace is None
            else tuple(
                Provider(mount.name, workspace.root / mount.path) for mount in workspace.mounts
            )
        )
        names = [provider.name.casefold() for provider in additional]
        if len(names) != len(set(names)):
            raise PlainEDAError("PROVIDER_COLLISION", "Library provider names must be unique.")
        # Explicit command context overrides matching workspace providers.
        combined = (
            *additional,
            *(provider for provider in providers if provider.name.casefold() not in names),
        )
        return cls(combined)

    def artifact(self, reference: Reference, graph: SourceGraph | None = None) -> Path:
        return self.binding(reference, graph).target

    def binding(self, reference: Reference, graph: SourceGraph | None = None) -> LibraryBinding:
        """Select the declaration and its source on the same operation graph."""
        from plaineda.core.library import Index

        selected = tuple(
            provider
            for provider in self.providers
            if not reference.provider or provider.name.casefold() == reference.provider.casefold()
        )
        if reference.provider and not selected:
            raise PlainEDAError(
                "PROVIDER_NOT_FOUND",
                "The reference selects an unavailable library provider.",
                reference.provider,
                remedy="Select this provider with --library NAME=PATH or update the reference.",
            )
        relative = reference.path.value
        matches: list[LibraryBinding] = []
        for provider in selected:
            index = provider.root / "plaineda-library.toml"
            selected_index = graph.physical(index) if graph is not None else index
            if not selected_index.is_file():
                if graph is not None:
                    graph.observe(index, allow_absent=True)
                continue
            document = graph.document(index) if graph is not None else load(index)
            declared = Index.read(document)
            for entry in declared.entries:
                if entry.identity == reference.domain + ":" + relative:
                    locator = Path(entry.locator)
                    if graph is not None and graph.portable and locator.is_absolute():
                        raise PlainEDAError(
                            "NONPORTABLE_REFERENCE",
                            "Absolute library artifact locator.",
                            str(locator),
                        )
                    candidate = locator if locator.is_absolute() else index.parent / locator
                    if graph is not None:
                        candidate = graph.physical(candidate)
                    else:
                        candidate = candidate.resolve()
                    if not candidate.is_file():
                        raise PlainEDAError(
                            "REFERENCE_NOT_FOUND", "Declared artifact is missing.", str(candidate)
                        )
                    matches.append(
                        LibraryBinding(selected_index.resolve(), entry.identity, candidate)
                    )
                    if graph is not None:
                        graph.record(str(graph.physical(index)), str(candidate), "library")
        if not matches:
            raise PlainEDAError(
                "REFERENCE_NOT_FOUND",
                f"Artifact {reference.domain}:{reference.path.value} was not found.",
                remedy="Select a workspace/library provider or use an explicit artifact path.",
            )
        if len(matches) > 1:
            raise PlainEDAError(
                "REFERENCE_AMBIGUOUS",
                "Several library providers contain this artifact.",
                remedy=f"Use {reference.domain}@PROVIDER:{relative} to select one provider.",
            )
        return matches[0]


EMPTY_RESOLVER = Resolver(())
