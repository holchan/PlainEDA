"""Occurrence expansion and flat electrical views derived from authored scene interfaces."""

from __future__ import annotations

from dataclasses import dataclass, replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.schematic.connectivity import Connectivity, ResolvedPin, Union, resolve_pins
from plaineda.schematic.model import (
    Bus,
    ConnectionRole,
    Instance,
    PinOverride,
    Schematic,
    TerminalOccurrenceOverride,
    contents_for,
    primitive_for,
    symbol_for,
)
from plaineda.symbol.model import Pin, select_mapping


@dataclass(frozen=True)
class FlatNet:
    id: str
    names: tuple[str, ...]
    pins: tuple[ResolvedPin, ...]
    global_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class FlatTerminal:
    """Correspondence between a primitive terminal and its assigned flat pin ID."""

    occurrence: tuple[str, ...]
    position: int
    member: int | None
    member_name: str
    pin: str


@dataclass(frozen=True)
class FlatConnectivity:
    nets: tuple[FlatNet, ...]
    no_connect: tuple[ResolvedPin, ...]
    occurrences: tuple[tuple[str, ...], ...]
    unbound: tuple[tuple[tuple[str, ...], str], ...] = ()
    terminals: tuple[FlatTerminal, ...] = ()


@dataclass(frozen=True)
class TerminalFields:
    """Effective sparse display fields for one Schematic terminal occurrence."""

    name: str
    number: str | None


def terminal_fields(
    pin: Pin,
    member: int | None,
    *,
    instance_override: PinOverride | None,
    occurrence_pins: tuple[TerminalOccurrenceOverride, ...],
    mapping_number: str | None,
) -> TerminalFields:
    """Resolve name and number independently through the occurrence scopes.

    A bus member's explicit fields take precedence over the whole-pin occurrence;
    omission then continues independently to the instance and Symbol mapping.
    ``None`` remains distinct from an explicit empty number for Project capture.
    """

    effective_name = (
        instance_override.name
        if instance_override is not None and instance_override.name is not None
        else pin.name
    )
    member_names = Bus.parse(effective_name).members if pin.bus else (effective_name,)
    whole = next(
        (item for item in occurrence_pins if item.pin == pin.id and item.member is None),
        None,
    )
    specific = (
        next(
            (item for item in occurrence_pins if item.pin == pin.id and item.member == member),
            None,
        )
        if member is not None
        else whole
    )

    def selected(field: str, fallback: str | None) -> str | None:
        for override in (specific, whole if member is not None else None):
            if override is not None:
                value = getattr(override, field)
                if value is not None:
                    return value
        return fallback

    name = selected("name", member_names[member] if member is not None else member_names[0])
    number_fallback = (
        instance_override.number
        if instance_override is not None and instance_override.number is not None
        else mapping_number
    )
    number = selected("number", number_fallback)
    assert name is not None
    return TerminalFields(name, number)


def occurrence_paths(value: Schematic) -> dict[tuple[str, ...], Instance | None]:
    result: dict[tuple[str, ...], Instance | None] = {(): None}
    scenes = {scene.name: scene for scene in value.memberships}
    pages = {page.id: page for page in value.pages}

    def visit(scene: str, path: tuple[str, ...], stack: tuple[str, ...]) -> None:
        if scene in stack:
            raise PlainEDAError(
                "HIERARCHY_CYCLE", "Recursive hierarchy cannot be materialized.", scene
            )
        if scene not in scenes:
            raise PlainEDAError("REFERENCE_NOT_FOUND", "Hierarchy scene is missing.", scene)
        for page_key in scenes[scene].pages:
            for instance in pages[page_key].instances:
                selected = (*path, page_key, instance.key)
                result[selected] = instance
                if not primitive_for(instance, value):
                    visit(
                        contents_for(instance, value.page_definitions(pages[page_key])),
                        selected,
                        (*stack, scene),
                    )

    visit(value.root, (), ())
    return result


def resolve(value: Schematic, base: Connectivity) -> FlatConnectivity:
    occurrences = occurrence_paths(value)
    overrides = {override.path: override for override in value.occurrence_overrides}
    for override in value.occurrence_overrides:
        if override.path not in occurrences:
            raise PlainEDAError("REFERENCE_NOT_FOUND", "An override targets an unknown occurrence.")
        instance = occurrences[override.path]
        if (override.pins or override.reference is not None or override.value is not None) and (
            instance is None
        ):
            raise PlainEDAError(
                "REFERENCE_NOT_FOUND",
                "The root occurrence has no instance reference, value, or terminal interface.",
            )
        if instance is not None:
            symbol = symbol_for(instance, value.instance_definitions(instance))
            view = next(
                v
                for u in symbol.units
                if u.id == instance.unit
                for v in u.views
                if v.name == instance.view
            )
            pin_names = {pin.pin: pin.name for pin in instance.pins if pin.name is not None}
            for terminal in override.pins:
                pin = next((p for p in view.pins if p.id == terminal.pin), None)
                if pin is None or (
                    terminal.member is not None
                    and (
                        not pin.bus
                        or terminal.member
                        >= len(Bus.parse(pin_names.get(pin.id, pin.name)).members)
                    )
                ):
                    raise PlainEDAError("REFERENCE_NOT_FOUND", "An occurrence terminal is missing.")
    levels: dict[tuple[str, ...], str] = {(): value.root}
    for path, instance in occurrences.items():
        if instance is not None and not primitive_for(instance, value):
            levels[path] = contents_for(instance, value.instance_definitions(instance))
    pages = {page.id: page for page in value.pages}
    scope = {page: scene.name for scene in value.memberships for page in scene.pages}
    union = Union()
    selected: dict[tuple[tuple[str, ...], object], tuple[str, ...]] = {}
    source_names: dict[tuple[str, ...], tuple[str, ...]] = {}
    global_names: dict[tuple[str, ...], tuple[str, ...]] = {}
    globals_: dict[str, tuple[str, ...]] = {}
    pins: dict[tuple[str, ...], list[ResolvedPin]] = {}
    interfaces: dict[str, set[str]] = {scene.name: set() for scene in value.memberships}
    isolated_names: dict[str, set[str]] = {scene.name: set() for scene in value.memberships}
    for page in value.pages:
        for connection in page.connections:
            if connection.role not in {ConnectionRole.PORT, ConnectionRole.OFFPAGE}:
                continue
            names = (
                Bus.parse(connection.name).members
                if Bus.recognize(connection.name)
                else (connection.name,)
            )
            isolated_names[scope[page.id]].update(name.casefold() for name in names)
            if connection.role == ConnectionRole.PORT:
                interfaces[scope[page.id]].update(name.casefold() for name in names)

    def node(path: tuple[str, ...], net: object) -> tuple[str, ...]:
        key = path, net
        if key not in selected:
            selected[key] = (f"flat-{len(selected) + 1}",)
            union.root(selected[key])
        return selected[key]

    for path, scene in levels.items():
        for net in base.nets:
            if net.scope != scene:
                continue
            owner = node(path, ("net", net.id))
            source_names[owner] = net.names
            # A Port or OffPage connector isolates its whole scoped net from
            # global joining, including power objects on other Pages of that
            # net. This remains true when connector and power names match;
            # an alias or explicit wire name alone does not isolate the net.
            exposed = net.isolated
            global_names[owner] = () if exposed else net.global_names
            for name in global_names[owner]:
                key = name.casefold()
                if key in globals_:
                    union.join(owner, globals_[key])
                else:
                    globals_[key] = owner

    net_by_id = {net.id: net for net in base.nets}
    pin_nets = {(pin.page, pin.instance, pin.pin): net for net in base.nets for pin in net.pins}

    def named_net(scene: str, name: str):
        # Only a net that owns a ConnectionRole.PORT interface in `scene` can satisfy a child Port.
        port_net_id = base.port_nets.get((scene, name.casefold()))
        if port_net_id is not None:
            return net_by_id.get(port_net_id)
        return None

    unbound: list[tuple[tuple[str, ...], str]] = []
    no_connect: list[ResolvedPin] = []
    terminals: list[FlatTerminal] = []
    for path, instance in occurrences.items():
        if instance is None:
            continue
        page_key = path[-2]
        parent_path = path[:-2]
        page = pages[page_key]
        scene = scope[page_key]
        primitive = primitive_for(instance, value)
        page_defs = value.page_definitions(page)
        child_scene = contents_for(instance, page_defs)
        override = overrides.get(path)
        inst_pins = resolve_pins(page, instance, symbol_for(instance, page_defs))
        symbol = symbol_for(instance, page_defs)
        view = next(
            view
            for unit in symbol.units
            if unit.id == instance.unit
            for view in unit.views
            if view.name == instance.view
        )
        source_pins = {source_pin.id: source_pin for source_pin in view.pins}
        mapping = select_mapping(symbol, instance.unit, instance.device)
        mapping_numbers = dict(mapping.numbers) if mapping is not None else {}
        instance_overrides = {item.pin: item for item in instance.pins}
        authored_pin_ids = {p.pin for p in inst_pins if not p.bus}
        used_pin_ids: set[str] = set()
        for pin in inst_pins:
            source_pin = source_pins[pin.pin]
            instance_override = instance_overrides.get(source_pin.id)
            names = Bus.parse(pin.name).members if pin.bus else (pin.name,)
            for index, name in enumerate(names):
                fields = terminal_fields(
                    source_pin,
                    index if pin.bus else None,
                    instance_override=instance_override,
                    occurrence_pins=override.pins if override is not None else (),
                    mapping_number=mapping_numbers.get(source_pin.position),
                )
                if pin.bus:
                    candidate = f"{pin.pin}/member-{index}"
                    suffix = 1
                    while candidate in authored_pin_ids or candidate in used_pin_ids:
                        candidate = f"{pin.pin}/member-{index}#{suffix}"
                        suffix += 1
                    pin_key = candidate
                else:
                    pin_key = pin.pin
                used_pin_ids.add(pin_key)
                if primitive:
                    terminals.append(
                        FlatTerminal(
                            path,
                            source_pin.position,
                            index if pin.bus else None,
                            name if pin.bus else "",
                            pin_key,
                        )
                    )
                resolved = replace(
                    pin,
                    occurrence=path,
                    pin=pin_key,
                    name=fields.name,
                    number=fields.number if fields.number is not None else "",
                    bus=False,
                )
                if pin.no_connect:
                    if primitive:
                        no_connect.append(resolved)
                    if not (primitive and pin.global_ and not pin.bus and pin.name.strip()):
                        continue
                net = (
                    net_by_id.get(
                        base.bus_pin_nets.get((pin.page, pin.instance, pin.pin, index), "")
                    )
                    if pin.bus
                    else pin_nets.get((pin.page, pin.instance, pin.pin))
                )
                owner = node(
                    parent_path,
                    ("net", net.id)
                    if net is not None
                    else ("dangling", page_key, instance.key, resolved.pin),
                )
                if primitive:
                    pins.setdefault(owner, []).append(resolved)
                elif name.casefold() not in interfaces[child_scene]:
                    unbound.append((path, name))
                else:
                    target = named_net(child_scene, name)
                    if target is not None:
                        union.join(owner, node(path, ("net", target.id)))

    groups: dict[tuple[str, ...], list[tuple[str, ...]]] = {}
    for item in union.parents:
        groups.setdefault(union.root(item), []).append(item)
    nets: list[FlatNet] = []
    for group in groups.values():
        members = tuple(pin for item in group for pin in pins.get(item, ()))
        if not members:
            continue
        nets.append(
            FlatNet(
                f"flat-net-{len(nets) + 1}",
                tuple(sorted({name for item in group for name in source_names.get(item, ())})),
                members,
                tuple(sorted({name for item in group for name in global_names.get(item, ())})),
            )
        )
    return FlatConnectivity(
        tuple(nets), tuple(no_connect), tuple(occurrences), tuple(unbound), tuple(terminals)
    )


def data(value: FlatConnectivity) -> Table:
    def pin_data(pin: ResolvedPin) -> Table:
        return Table(
            (
                ("instance", pin.instance),
                ("name", pin.name),
                ("number", pin.number),
                ("occurrence", pin.occurrence),
                ("page", pin.page),
                ("pin", pin.pin),
            )
        )

    return Table(
        (
            (
                "nets",
                tuple(
                    Table(
                        (
                            ("globals", net.global_names),
                            ("id", net.id),
                            ("names", net.names),
                            ("pins", tuple(pin_data(pin) for pin in net.pins)),
                        )
                    )
                    for net in value.nets
                ),
            ),
            ("no_connect", tuple(pin_data(pin) for pin in value.no_connect)),
            ("occurrences", value.occurrences),
            (
                "unbound",
                tuple(Table((("path", path), ("terminal", name))) for path, name in value.unbound),
            ),
        )
    )
