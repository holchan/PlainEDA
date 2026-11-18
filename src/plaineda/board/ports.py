"""Semantic native boundary; adapters own scripts and host lifecycle, not source meaning."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from plaineda.board.capabilities import Feature, Profile

if TYPE_CHECKING:
    from plaineda.board.model import Board, BoardTechnology


@dataclass(frozen=True)
class UnknownPersistent:
    location: str
    category: str
    reason: str


@dataclass(frozen=True)
class BoardObservation:
    board: Board
    profile: str
    unknowns: tuple[UnknownPersistent, ...] = ()
    technology_defaults: BoardTechnology | None = None


@dataclass(frozen=True)
class BoardBuildPlan:
    board: Board
    source_digest: str
    required: tuple[Feature, ...]


class BoardPort(Protocol):
    @property
    def profile(self) -> Profile: ...

    def preflight(self, board: Board) -> None: ...

    def inspect_native(self, native: Path, staging: Path) -> BoardObservation: ...

    def materialize(self, plan: BoardBuildPlan, staging: Path) -> Path: ...

    def observe_reopened(self, native: Path, staging: Path) -> BoardObservation: ...
