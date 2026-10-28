"""Explicit, fingerprinted resources admitted into isolated native sessions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.core.values import CanonicalPath


@dataclass(frozen=True)
class Resource:
    name: CanonicalPath
    source: Path
    digest: str

    def __post_init__(self) -> None:
        if Path(self.name.value).suffix.casefold() not in {
            ".pad",
            ".psm",
            ".ssm",
            ".fsm",
            ".step",
            ".stp",
        }:
            raise PlainEDAError(
                "INVALID_NATIVE_RESOURCE", "Select an explicit native library or geometry asset."
            )
        if not re.fullmatch(r"[a-f0-9]{64}", self.digest):
            raise PlainEDAError(
                "INVALID_NATIVE_RESOURCE", "A resource requires its content fingerprint."
            )

    @classmethod
    def read(cls, source: Path, name: str | None = None) -> Resource:
        if not source.is_file():
            raise PlainEDAError(
                "NATIVE_RESOURCE_NOT_FOUND", "Required native asset is absent.", str(source)
            )
        return cls(CanonicalPath(name or source.name), source.resolve(), content_digest(source))
