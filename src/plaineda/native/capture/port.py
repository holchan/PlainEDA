"""Public Capture boundary: planning, native writes and independent observations."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture import (
    flat,
    materialize,
    reference_assignment,
    schematics,
    symbols,
    topology,
)
from plaineda.native.capture.mapping import resolve_native_device
from plaineda.native.capture.runtime import Runtime
from plaineda.native.capture.semantics import schematic_state as schematic_state
from plaineda.native.capture.semantics import symbol_state as symbol_state
from plaineda.schematic.model import Instance, Schematic, symbol_for
from plaineda.symbol.model import Library, Symbol


@dataclass(frozen=True)
class SchematicObservation:
    value: Schematic
    topology: topology.Observation


def _semantic_device(
    value: Schematic, scene: str, page_name: str, reference: str, native: str
) -> str:
    if not native:
        return native
    memberships = {page: scene.name for scene in value.memberships for page in scene.pages}
    matching: list[tuple[Instance, Symbol]] = []
    for page in value.pages:
        if page.name != page_name or memberships[page.id] != scene:
            continue
        for instance in page.instances:
            if instance.reference == reference:
                matching.append((instance, symbol_for(instance, value.definitions)))
    if not any(symbol.numbering == 0 for _, symbol in matching):
        return native
    selectors: set[str] = set()
    for instance, symbol in matching:
        if symbol.numbering != 0:
            continue
        try:
            mapping, semantic = resolve_native_device(symbol, native)
        except PlainEDAError:
            continue
        if mapping.unit == instance.unit:
            selectors.add(semantic)
    if len(selectors) == 1:
        return next(iter(selectors))
    raise PlainEDAError(
        "NATIVE_HIERARCHY_MISMATCH",
        "Native numeric device slot does not resolve unambiguously.",
        f"{page_name}/{reference}/{native}",
    )


def _semantic_device_facts(
    value: Schematic, observed: topology.Observation
) -> topology.Observation:
    return replace(
        observed,
        pins=tuple(
            replace(
                pin,
                device=_semantic_device(value, pin.scene, pin.page, pin.reference, pin.device),
            )
            for pin in observed.pins
        ),
        references=tuple(
            replace(
                reference,
                device=_semantic_device(
                    value,
                    reference.scene, reference.page, reference.reference, reference.device
                ),
            )
            for reference in observed.references
        ),
    )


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


@dataclass(frozen=True)
class NativeCapture:
    """Adapt one selected runtime; observations always reopen the native artifact."""

    runtime: Runtime

    def plan_symbols(self, value: Library, path: Path) -> Library:
        symbols.write_library(value, path)
        return symbols.read_library(path)

    def materialize_symbols(
        self, value: Library, plan: Path, native: Path, directory: Path
    ) -> None:
        projection = directory / "materialization.xml"
        materialize.symbol_projection(plan, projection)
        self.runtime.materialize(projection, native, directory / "writer")
        materialize.finish_library(value, native, self.runtime, directory / "field-writer")

    def observe_symbols(self, native: Path, directory: Path) -> Library:
        directory.mkdir(parents=True, exist_ok=True)
        xml = directory / "observed.xml"
        self.runtime.export(native, xml, directory / "runtime")
        return symbols.read_library(xml)

    def plan_schematic(self, value: Schematic, path: Path) -> Schematic:
        for page in value.pages:
            for instance in page.instances:
                if isinstance(instance.definition, str) and instance.properties.get("Value") == "":
                    raise PlainEDAError(
                        "CAPTURE_EMPTY_INSTANCE_VALUE_UNSUPPORTED",
                        "Capture does not preserve an empty placed Value after save and reopen.",
                        f"{page.name}/{instance.reference}",
                    )
        schematics.write_design(value, path)
        return reference_assignment.plan(value, schematics.read_design(path))

    def materialize_schematic(
        self, value: Schematic, plan: Path, native: Path, directory: Path
    ) -> None:
        projection = directory / "materialization.xml"
        materialize.symbol_projection(plan, projection, design=True)
        self.runtime.materialize(projection, native, directory / "writer")
        materialize.finish_library(
            Library(value.definitions),
            native,
            self.runtime,
            directory / "field-writer",
            schematic=value,
        )

    def observe_schematic(self, native: Path, directory: Path) -> SchematicObservation:
        directory.mkdir(parents=True, exist_ok=True)
        xml = directory / "observed.xml"
        self.runtime.export(native, xml, directory / "runtime")
        observed = topology.observe(native, self.runtime, directory / "topology")
        decoded = schematics.read_design(xml, observed)
        observed = _semantic_device_facts(decoded, observed)
        value = reference_assignment.observed(decoded, observed.references)
        return SchematicObservation(value, observed)

    def verify_topology(self, expected: Schematic, observed: SchematicObservation) -> None:
        topology.verify(expected, observed.topology)

    def verify_flat(self, expected: Schematic, native: Path, directory: Path) -> None:
        observed = flat.observe(native, self.runtime, directory)
        observed = replace(
            observed,
            occurrences=tuple(
                replace(
                    occurrence,
                    device=_semantic_device(
                        expected,
                        occurrence.scene,
                        occurrence.page,
                        occurrence.reference,
                        occurrence.device,
                    ),
                )
                for occurrence in observed.occurrences
            ),
        )
        flat.verify(expected, observed)


def connect(root: Path | None = None, timeout: int = 120) -> CapturePort:
    """Discover the runtime once at the application boundary."""
    return NativeCapture(Runtime.discover(root, timeout))
