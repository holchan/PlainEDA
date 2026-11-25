"""Independent native occurrence inventory and primitive FlatNet membership gate."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture.mapping import device_for
from plaineda.native.capture.runtime import Runtime, quoted
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.hierarchy import occurrence_paths
from plaineda.schematic.model import Schematic, primitive_for, symbol_for


@dataclass(frozen=True)
class Occurrence:
    id: str
    parent: str
    scene: str
    page: str
    reference: str
    device: str
    primitive: bool


@dataclass(frozen=True)
class Pin:
    owner: str
    position: int
    name: str
    number: str
    member: str
    no_connect: bool
    group: str = ""


@dataclass(frozen=True)
class Observation:
    occurrences: tuple[Occurrence, ...]
    pins: tuple[Pin, ...]
    joins: tuple[Pin, ...]


def decode(output: str) -> Observation:
    if len(output) > 32 * 1024 * 1024:
        raise PlainEDAError("NATIVE_OBSERVATION_LIMIT", "Flat topology exceeds 32 MiB.")
    occurrences: list[Occurrence] = []
    pins: list[Pin] = []
    joins: list[Pin] = []
    for line in output.splitlines():
        if not line.startswith("PLAINEDA_FLAT\t"):
            continue
        fields = line.split("\t")
        try:
            row = [bytes.fromhex(field).decode("utf-8", "strict") for field in fields[2:]]
            if len(row) != 7 or row[6 if fields[1] == "OCC" else 5] not in {"0", "1"}:
                raise ValueError("Invalid flat frame")
            if fields[1] == "OCC":
                occurrences.append(
                    Occurrence(row[0], row[1], row[2], row[3], row[4], row[5], row[6] == "1")
                )
            elif fields[1] in {"PIN", "JOIN"}:
                pin = Pin(row[0], int(row[1]), row[2], row[3], row[4], row[5] == "1", row[6])
                (pins if fields[1] == "PIN" else joins).append(pin)
            else:
                raise ValueError("Unknown flat fact")
        except (ValueError, UnicodeError) as error:
            raise PlainEDAError(
                "INVALID_NATIVE_OBSERVATION", "Invalid flat topology frame."
            ) from error
    return Observation(tuple(occurrences), tuple(pins), tuple(joins))


def observe(native: Path, runtime: Runtime, directory: Path) -> Observation:
    script = f"set pe_native {quoted(native.resolve())}\n" + Path(__file__).with_suffix(
        ".tcl"
    ).read_text(encoding="utf-8")
    return decode(runtime.run(script, directory))


def verify(value: Schematic, actual: Observation) -> None:
    compiled = compile_connectivity(value)
    expected = compiled.flat
    assert expected is not None
    authored = occurrence_paths(value)
    memberships = {page: scene.name for scene in value.memberships for page in scene.pages}
    pages = {(memberships[page.id], page.name): page for page in value.pages}
    paths: dict[str, tuple[str, ...]] = {}
    for occurrence in actual.occurrences:
        if occurrence.id in paths:
            raise PlainEDAError("NATIVE_HIERARCHY_MISMATCH", "Duplicate native occurrence.")
        if not occurrence.parent:
            path: tuple[str, ...] = ()
            if occurrence.scene != value.root or paths:
                raise PlainEDAError("NATIVE_HIERARCHY_MISMATCH", "Native root occurrence differs.")
        else:
            parent = paths.get(occurrence.parent)
            page = pages.get((occurrence.scene, occurrence.page))
            if parent is None or page is None:
                raise PlainEDAError(
                    "NATIVE_HIERARCHY_MISMATCH", "Native parent or Page is missing."
                )
            instance = next(
                (
                    i
                    for i in page.instances
                    if i.reference == occurrence.reference
                    and device_for(symbol_for(i, value.definitions), i.unit, i.device)
                    == occurrence.device
                ),
                None,
            )
            if instance is None or primitive_for(instance, value) != occurrence.primitive:
                raise PlainEDAError(
                    "NATIVE_HIERARCHY_MISMATCH", "Native instance selection differs."
                )
            path = (*parent, page.id, instance.key)
        if path in paths.values():
            raise PlainEDAError(
                "NATIVE_HIERARCHY_MISMATCH", "Native occurrence path is duplicated."
            )
        paths[occurrence.id] = path
    if set(paths.values()) != authored.keys():
        raise PlainEDAError("NATIVE_HIERARCHY_MISMATCH", "Native occurrence tree differs.")

    target_pins = {
        (pin.occurrence, pin.pin): pin
        for pin in (*expected.no_connect, *(p for net in expected.nets for p in net.pins))
    }

    def key(pin: Pin) -> tuple[tuple[str, ...], str]:
        path = paths.get(pin.owner)
        instance = authored.get(path) if path is not None else None
        if path is None or instance is None or not primitive_for(instance, value):
            raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Native leaf owner differs.")
        symbol = symbol_for(instance, value.definitions)
        view = next(
            v
            for u in symbol.units
            if u.id == instance.unit
            for v in u.views
            if v.name == instance.view
        )
        definition = next(
            (p for p in view.pins if p.position == pin.position),
            None,
        )
        if definition is None:
            raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Native leaf terminal differs.")
        identity = definition.id
        if definition.bus:
            from plaineda.schematic.model import Bus

            members = Bus.parse(definition.name).members
            if pin.member not in members:
                raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Native bus leaf member differs.")
            identity += f"/member-{members.index(pin.member)}"
        return path, identity

    inventory: dict[tuple[tuple[str, ...], str], Pin] = {}
    for pin in actual.pins:
        if pin.group:
            raise PlainEDAError(
                "NATIVE_FLAT_MISMATCH", "Native PIN inventory cannot carry a group."
            )
        selected = key(pin)
        if selected in inventory:
            raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Duplicate native leaf terminal.")
        inventory[selected] = pin
    if inventory.keys() != target_pins.keys():
        raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Native leaf inventory differs.")
    for selected, pin in target_pins.items():
        observed = inventory[selected]
        is_bus_pin = "/member-" in selected[1] and bool(observed.member)
        name_ok = observed.name == pin.name or (
            is_bus_pin and pin.name == observed.member
        )
        if (
            (not is_bus_pin and observed.member)
            or not name_ok
            or (observed.number, observed.no_connect) != (pin.number, pin.no_connect)
        ):
            raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Native leaf name, number or NC differs.")
    joins: dict[tuple[tuple[str, ...], str], str] = {}
    for pin in actual.joins:
        selected = key(pin)
        expected_pin = inventory.get(selected)
        if (
            expected_pin is None
            or selected in joins
            or not pin.group
            or (
                pin.owner,
                pin.position,
                pin.name,
                pin.number,
                pin.member,
                pin.no_connect,
            )
            != (
                expected_pin.owner,
                expected_pin.position,
                expected_pin.name,
                expected_pin.number,
                expected_pin.member,
                expected_pin.no_connect,
            )
        ):
            raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Native FlatNet membership differs.")
        joins[selected] = pin.group
    dangling_keys = {(pin.page, pin.instance, pin.pin) for pin in compiled.dangling}
    expected_net_pins = {
        (pin.occurrence, pin.pin)
        for net in expected.nets
        if (
            net.names
            or net.global_names
            or len(net.pins) >= 2
            or any((p.page, p.instance, p.pin) not in dangling_keys for p in net.pins)
        )
        for pin in net.pins
    }
    groups: dict[object, set[tuple[tuple[str, ...], str]]] = {}
    for selected, pin in inventory.items():
        if pin.no_connect and selected not in expected_net_pins:
            if selected in joins:
                raise PlainEDAError(
                    "NATIVE_FLAT_MISMATCH",
                    "NoConnect terminal cannot join a FlatNet.",
                )
        else:
            group = joins.get(selected)
            if group is None and selected in expected_net_pins:
                raise PlainEDAError(
                    "NATIVE_FLAT_MISMATCH",
                    "Expected connected or global terminal is missing a native FlatNet JOIN.",
                )
            groups.setdefault(group if group is not None else selected, set()).add(selected)
    target = {frozenset((pin.occurrence, pin.pin) for pin in net.pins) for net in expected.nets}
    if {frozenset(group) for group in groups.values()} != target:
        raise PlainEDAError("NATIVE_FLAT_MISMATCH", "Native primitive FlatNet partition differs.")
