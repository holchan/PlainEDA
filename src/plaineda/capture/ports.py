"""Portable contracts for Capture operations and their typed observations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.schematic.model import Schematic
from plaineda.symbol.model import Library, Symbol


@dataclass(frozen=True)
class NativePin:
    scene: str
    page: str
    reference: str
    position: int
    name: str
    number: str
    at: Point
    group: int
    no_connect: bool
    primitive: bool
    device: str = ""
    excluded: bool = False


@dataclass(frozen=True)
class NativeWire:
    scene: str
    page: str
    start: Point
    end: Point
    group: int
    effective_name: str
    authored_name: str
    computed_name: str
    non_group_override: bool
    bus: bool = False


@dataclass(frozen=True)
class NativeMember:
    scene: str
    page: str
    start: Point
    end: Point
    index: int
    group: int
    effective_name: str
    authored_name: str
    computed_name: str
    non_group_override: bool


@dataclass(frozen=True)
class NativeReference:
    scene: str
    page: str
    reference: str
    device: str
    fixed: bool


@dataclass(frozen=True)
class TopologyObservation:
    pins: tuple[NativePin, ...]
    wires: tuple[NativeWire, ...]
    members: tuple[NativeMember, ...] = ()
    references: tuple[NativeReference, ...] = ()


@dataclass(frozen=True)
class SchematicObservation:
    value: Schematic
    topology: TopologyObservation


class CapturePort(Protocol):
    def plan_symbols(self, value: Library, path: Path) -> Library: ...

    def materialize_symbols(
        self, value: Library, plan: Path, native: Path, directory: Path
    ) -> None: ...

    def observe_symbols(self, native: Path, directory: Path) -> Library: ...

    def plan_schematic(self, value: Schematic, path: Path) -> Schematic: ...

    def materialize_schematic(
        self, value: Schematic, plan: Path, native: Path, directory: Path
    ) -> None: ...

    def observe_schematic(self, native: Path, directory: Path) -> SchematicObservation: ...

    def verify_topology(self, expected: Schematic, observed: SchematicObservation) -> None: ...

    def verify_flat(self, expected: Schematic, native: Path, directory: Path) -> None: ...


class SymbolProjection(Protocol):
    def __call__(self, value: Symbol, *, expected: Symbol | None = None) -> Table: ...


class SchematicProjection(Protocol):
    def __call__(self, value: Schematic, *, expected: Schematic | None = None) -> Table: ...


@dataclass(frozen=True)
class CaptureBindings:
    connect: Callable[[Path | None, int], CapturePort]
    symbol_projection: SymbolProjection
    schematic_projection: SchematicProjection
