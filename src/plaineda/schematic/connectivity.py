"""Exact topology and named-scope compilation from authored Schematic scenes."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value
from plaineda.core.geometry import Point
from plaineda.schematic.model import (
    Bus,
    ConnectionRole,
    Instance,
    Page,
    Schematic,
    Wire,
    symbol_for,
    wire_selector,
)
from plaineda.symbol.model import Pin, Symbol

if TYPE_CHECKING:
    from plaineda.schematic.hierarchy import FlatConnectivity


@dataclass(frozen=True)
class ResolvedPin:
    page: str
    instance: str
    pin: str
    name: str
    number: str
    at: Point
    bus: bool
    no_connect: bool
    global_: bool
    physical: bool = True
    occurrence: tuple[str, ...] = ()
    excluded: bool = False


@dataclass(frozen=True)
class Net:
    id: str
    names: tuple[str, ...]
    pins: tuple[ResolvedPin, ...]
    wires: tuple[tuple[str, str], ...]
    bus_members: tuple[str, ...] = ()
    scope: str = ""
    global_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class Connectivity:
    nets: tuple[Net, ...]
    dangling: tuple[ResolvedPin, ...]
    no_connect: tuple[ResolvedPin, ...]
    flat: FlatConnectivity | None = None


def transform(
    point: Point,
    at: Point,
    rotation: int = 0,
    mirror: bool = False,
    bounds: tuple[Point, Point] | None = None,
) -> Point:
    # Placed-instance location anchors the transformed bounding rectangle. Dbo
    # GetOffsetHotSpot independently characterizes the resulting corner translation.
    x, y = point.x, point.y
    minimum, maximum = bounds or (Point(Decimal(0), Decimal(0)), Point(Decimal(0), Decimal(0)))
    width, height = maximum.x - minimum.x, maximum.y - minimum.y
    if mirror:
        x = width - x
    if rotation == 90:
        x, y = y, width - x
    elif rotation == 180:
        x, y = width - x, height - y
    elif rotation == 270:
        x, y = height - y, x
    elif rotation != 0:
        raise PlainEDAError("INVALID_ROTATION", "Capture rotation is a quarter turn.")
    return Point(at.x + x, at.y + y)


def contains(first: Point, last: Point, point: Point) -> bool:
    if (last.x - first.x) * (point.y - first.y) != (last.y - first.y) * (point.x - first.x):
        return False
    return min(first.x, last.x) <= point.x <= max(first.x, last.x) and min(
        first.y, last.y
    ) <= point.y <= max(first.y, last.y)


def on_wire(wire: Wire, point: Point) -> bool:
    return any(
        contains(first, last, point)
        for first, last in zip(wire.points, wire.points[1:], strict=False)
    )


def resolve_pins(
    page: Page, instance: Instance, symbol: Symbol, *, include_excluded: bool = False
) -> tuple[ResolvedPin, ...]:
    unit = next(unit for unit in symbol.units if unit.id == instance.unit)
    view = next(view for view in unit.views if view.name == instance.view)
    mapping = next(
        (
            mapping
            for mapping in symbol.mappings
            if mapping.unit == unit.id and mapping.designator == instance.device
        ),
        None,
    )
    if mapping is None:
        candidates = [mapping for mapping in symbol.mappings if mapping.unit == unit.id]
        if len(candidates) > 1:
            raise PlainEDAError(
                "PHYSICAL_MAPPING_AMBIGUOUS",
                "Select the instance's device mapping.",
                instance.key,
            )
        mapping = candidates[0] if candidates else None
    numbers = dict(mapping.numbers) if mapping is not None else {}
    excluded: set[int] = set(mapping.excluded) if mapping is not None else set()
    overrides = {override.pin: override for override in instance.pins}
    result: list[ResolvedPin] = []
    for pin in view.pins:
        inactive = pin.position in excluded
        if inactive and not include_excluded:
            continue
        override = overrides.get(pin.id)
        name = override.name if override is not None and override.name is not None else pin.name
        number = (
            override.number
            if override is not None and override.number is not None
            else numbers.get(pin.position, "")
        )
        no_connect = (
            override.no_connect
            if override is not None and override.no_connect is not None
            else pin.no_connect
        )
        result.append(
            ResolvedPin(
                page.id,
                instance.key,
                pin.id,
                name,
                number,
                transform(
                    pin.hotspot, instance.at, instance.rotation, instance.mirror, view.bounds
                ),
                pin.bus,
                no_connect,
                pin.global_,
                not inactive and (not pin.global_ or pin.visible or instance.power_pins_visible),
                excluded=inactive,
            )
        )
    return tuple(result)


def split_wires(page: Page, symbols: tuple[Symbol, ...]) -> tuple[Wire, ...]:
    """Split exact paths at same-class electrical contacts and BusEntry terminals."""
    definitions = {symbol.id: symbol for symbol in symbols}
    entry_points = {p for entry in page.bus_entries for p in (entry.start, entry.end)}
    # A BusEntry physically meets one scalar and one bus conductor at its terminals.
    cuts: dict[bool, set[Point]] = {False: set(entry_points), True: set(entry_points)}
    for wire in page.wires:
        cuts[wire.bus].update((*wire.points, *wire.junctions))
    for instance in page.instances:
        for pin in resolve_pins(page, instance, symbol_for(instance, symbols)):
            if pin.physical and not pin.no_connect:
                cuts[pin.bus].add(pin.at)
    for connection in page.connections:
        # Match compile(): ERC, bookmark, and title-block symbols do not define nets.
        if connection.role not in (
            ConnectionRole.GLOBAL,
            ConnectionRole.OFFPAGE,
            ConnectionRole.PORT,
        ):
            continue
        definition = definitions[connection.definition]
        view = definition.units[0].views[0]
        is_bus = Bus.recognize(connection.name) is not None
        cuts[is_bus].update(
            transform(
                pin.hotspot, connection.at, connection.rotation, connection.mirror, view.bounds
            )
            for pin in view.pins
        )
    result: list[Wire] = []
    for wire in page.wires:
        spans: list[tuple[Point, Point]] = []
        for first, last in zip(wire.points, wire.points[1:], strict=False):
            points = sorted(
                (p for p in cuts[wire.bus] if contains(first, last, p)),
                key=lambda p: (p.x, p.y),
            )
            spans.extend(zip(points, points[1:], strict=False))
        spans.sort(key=lambda pair: tuple((p.x, p.y) for p in pair))
        for index, span in enumerate(spans):
            aliases = tuple(
                alias
                for alias in wire.aliases
                if index
                == next((i for i, pair in enumerate(spans) if contains(*pair, alias.at)), 0)
            )
            result.append(
                replace(
                    wire,
                    points=span,
                    aliases=aliases,
                    junctions=tuple(p for p in wire.junctions if p in span),
                )
            )
    return tuple(result)


class Union:
    def __init__(self) -> None:
        self.parents: dict[str, str] = {}

    def root(self, node: str) -> str:
        self.parents.setdefault(node, node)
        parent = self.parents[node]
        if parent != node:
            self.parents[node] = self.root(parent)
        return self.parents[node]

    def join(self, left: str, right: str) -> None:
        a, b = self.root(left), self.root(right)
        self.parents[max(a, b)] = min(a, b)


def compile(schematic: Schematic) -> Connectivity:
    union = Union()
    page_groups = {page: scene.name for scene in schematic.memberships for page in scene.pages}
    symbols = {symbol.id: symbol for symbol in schematic.definitions}
    wire_nodes: dict[str, tuple[str, str]] = {}
    pin_nodes: dict[str, ResolvedPin] = {}
    names: dict[str, set[str]] = {}
    buses: dict[str, tuple[str, ...]] = {}
    named: dict[tuple[str, str], str] = {}
    typed_connections: dict[tuple[str, ConnectionRole, str], str] = {}
    bus_entry_links: list[tuple[str, tuple[str, ...], str]] = []
    no_connect: list[ResolvedPin] = []
    connection_pages: dict[str, str] = {}
    global_pins: list[tuple[str, ResolvedPin]] = []
    global_names: dict[str, set[str]] = {}

    def named_join(node: str, name: str, scope: str) -> None:
        names.setdefault(node, set()).add(name)
        selected = (scope, name.casefold())
        if selected in named:
            union.join(node, named[selected])
        else:
            named[selected] = node

    for page in schematic.pages:
        wires: dict[str, Wire] = {}
        for index, wire in enumerate(page.wires):
            selector = wire_selector(index)
            node = f"{page.id}/{selector}"
            wires[node] = wire
            wire_nodes[node] = (page.id, selector)
        for node, wire in wires.items():
            union.root(node)
            for alias in wire.aliases:
                # The enclosing Wire owns the alias. Its location is authored
                # text presentation and need not lie on the conductor. Plain
                # names are local to one Page; cross-page links are typed below.
                named_join(node, alias.name, page.id)
            if wire.name:
                named_join(node, wire.name, page.id)
            if wire.bus:
                buses[node] = ()
                expression = wire.name or next((alias.name for alias in wire.aliases), "")
                if expression:
                    buses[node] = Bus.parse(expression).members
        for node, wire in wires.items():
            for other_node, other in wires.items():
                if other_node <= node or wire.bus != other.bus:
                    continue
                # Interior crossings require an authored/native junction, never mere appearance.
                contact = any(on_wire(other, point) for point in (wire.points[0], wire.points[-1]))
                contact = contact or any(
                    on_wire(wire, point) for point in (other.points[0], other.points[-1])
                )
                junction = any(
                    on_wire(wire, point) and on_wire(other, point)
                    for point in (*wire.junctions, *other.junctions)
                )
                if contact or junction:
                    union.join(node, other_node)
        for instance in page.instances:
            for pin in resolve_pins(page, instance, symbol_for(instance, schematic.definitions)):
                node = f"{page.id}/pin/{instance.key}/{pin.pin}"
                if pin.no_connect:
                    no_connect.append(pin)
                    # A native snapshot can retain a NoConnect marker where a
                    # conductor passes. Preserve both authored facts; the
                    # marked terminal remains outside electrical membership.
                    continue
                pin_nodes[node] = pin
                union.root(node)
                for wire_node, wire in wires.items():
                    if pin.physical and wire.bus == pin.bus and on_wire(wire, pin.at):
                        union.join(node, wire_node)
                if pin.global_:
                    global_pins.append((node, pin))
                elif pin.bus:
                    named_join(node, pin.name, page.id)
                if pin.bus:
                    buses[node] = Bus.parse(pin.name).members
        # Coincident electrical pins connect without a drawn wire; graphics never enter this map.
        local_pins = [
            (node, pin) for node, pin in pin_nodes.items() if pin.page == page.id and pin.physical
        ]
        for node, pin in local_pins:
            for other_node, other in local_pins:
                if other_node > node and pin.at == other.at and pin.bus == other.bus:
                    union.join(node, other_node)
        for index, connection in enumerate(page.connections):
            if connection.role not in (
                ConnectionRole.GLOBAL,
                ConnectionRole.OFFPAGE,
                ConnectionRole.PORT,
            ):
                continue
            definition = symbols[connection.definition]
            pins: tuple[Pin, ...] = definition.units[0].views[0].pins
            if len(pins) != 1:
                raise PlainEDAError(
                    "CONNECTION_INTERFACE_UNSUPPORTED",
                    "A semantic connector requires one connection pin.",
                    f"{page.id}/connections[{index}]",
                )
            node = f"{page.id}/connections[{index}]"
            connection_pages[node] = page.id
            union.root(node)
            bus = Bus.recognize(connection.name)
            is_bus = bus is not None
            if is_bus:
                buses[node] = ()
            at = transform(
                pins[0].hotspot,
                connection.at,
                connection.rotation,
                connection.mirror,
                definition.units[0].views[0].bounds,
            )
            for wire_node, wire in wires.items():
                if wire.bus == is_bus and on_wire(wire, at):
                    union.join(node, wire_node)
            for pin_node, pin in local_pins:
                if pin.bus == is_bus and pin.at == at:
                    union.join(node, pin_node)
            named_join(node, connection.name, page.id)
            if connection.role in {
                ConnectionRole.GLOBAL,
                ConnectionRole.OFFPAGE,
                ConnectionRole.PORT,
            }:
                # These names are explicitly typed electrical interfaces. A
                # plain wire label remains Page-local, while matching typed
                # connectors join only inside their enclosing Scene.
                typed_key = (
                    page_groups[page.id],
                    connection.role,
                    connection.name.casefold(),
                )
                if typed_key in typed_connections:
                    union.join(node, typed_connections[typed_key])
                else:
                    typed_connections[typed_key] = node
            if connection.role == ConnectionRole.GLOBAL:
                global_names.setdefault(node, set()).add(connection.name)

        for index, entry in enumerate(page.bus_entries):
            scalar = [
                node
                for node, wire in wires.items()
                if not wire.bus and (on_wire(wire, entry.start) or on_wire(wire, entry.end))
            ]
            bus_nodes = [
                node
                for node, wire in wires.items()
                if wire.bus and (on_wire(wire, entry.start) or on_wire(wire, entry.end))
            ]
            for scalar_node in scalar:
                members = {name for bus_node in bus_nodes for name in buses.get(bus_node, ())}
                member_names = names.get(scalar_node, set())
                matching = member_names & members
                if len(matching) > 1:
                    raise PlainEDAError(
                        "BUS_MEMBER_AMBIGUOUS",
                        "A scalar entry maps to multiple bus members.",
                        f"{page.id}/bus_entries[{index}]",
                    )
                for name in matching:
                    associated_buses = tuple(
                        bus_node for bus_node in bus_nodes if name in buses.get(bus_node, ())
                    )
                    if associated_buses:
                        bus_entry_links.append((scalar_node, associated_buses, name))

    for node, pin in global_pins:
        physically_connected = pin.physical and any(
            other != node and union.root(other) == union.root(node)
            for other in (
                *wire_nodes,
                *connection_pages,
                *(n for n, p in pin_nodes.items() if p.physical),
            )
        )
        if not physically_connected:
            named_join(node, pin.name, page_groups[pin.page])
            global_names.setdefault(node, set()).add(pin.name)

    # Bus containers are distinct from their scalar members. Name sources on one
    # connected bus first absorb contained ranges, then map remaining ranges in
    # their authored order. A BusEntry never invents a scalar name.
    preliminary: dict[str, list[str]] = {}
    for node in union.parents:
        preliminary.setdefault(union.root(node), []).append(node)
    member_order: dict[str, tuple[str, ...]] = {}
    bus_root_by_node: dict[str, str] = {}
    member_anchors_by_root: dict[str, dict[str, str]] = {}
    for root, nodes in preliminary.items():
        if not any(node in buses for node in nodes):
            continue
        bus_root_by_node.update((node, root) for node in nodes if node in buses)
        expressions = tuple(
            Bus.parse(name) for name in sorted({n for node in nodes for n in names.get(node, ())})
        )
        if not expressions:
            continue
        active = tuple(
            bus
            for bus in expressions
            if not any(
                bus.base.casefold() == other.base.casefold()
                and set(bus.indices) < set(other.indices)
                for other in expressions
            )
        )
        page_key = next(
            wire_nodes[node][0]
            if node in wire_nodes
            else pin_nodes[node].page
            if node in pin_nodes
            else connection_pages[node]
            for node in nodes
            if node in wire_nodes or node in pin_nodes or node in connection_pages
        )
        scope = page_groups[page_key]
        group_pages = {
            wire_nodes[node][0]
            if node in wire_nodes
            else pin_nodes[node].page
            if node in pin_nodes
            else connection_pages[node]
            for node in nodes
            if node in wire_nodes or node in pin_nodes or node in connection_pages
        }

        def member_node(name: str, scope: str = scope, root: str = root) -> str:
            # A bus member belongs to this connected bus group. Page-local names
            # attach only on participating pages or through an explicit BusEntry;
            # equal names elsewhere must not merge otherwise unrelated bus groups.
            node = f"{scope}/member/{root}/{name.casefold()}"
            union.root(node)
            names.setdefault(node, set()).add(name)
            return node

        for bus in expressions:
            for member in bus.members:
                member_node(member)
        for name in {name for node in nodes for name in global_names.get(node, ())}:
            bus = Bus.recognize(name)
            if bus is not None:
                for member in bus.members:
                    global_names.setdefault(member_node(member), set()).add(member)
        for index, bus in enumerate(active):
            for other in active[index + 1 :]:
                for left, right in zip(bus.members, other.members, strict=False):
                    union.join(member_node(left), member_node(right))
        selected = min(expressions, key=lambda bus: (-len(bus.indices), bus.name.casefold()))
        anchors = tuple(member_node(member) for member in selected.members)
        member_anchors_by_root[root] = {
            member.casefold(): node for member, node in zip(selected.members, anchors, strict=True)
        }
        for node in nodes:
            member_order[node] = anchors
        for node, member in zip(anchors, selected.members, strict=True):
            for page_id in group_pages:
                named_join(node, member, page_id)

    for scalar_node, bus_nodes, name in bus_entry_links:
        for bus_node in bus_nodes:
            root = bus_root_by_node.get(bus_node)
            if root is None:
                continue
            anchors = member_anchors_by_root.get(root)
            if anchors is None:
                continue
            anchor = anchors.get(name.casefold())
            if anchor is not None:
                union.join(scalar_node, anchor)

    groups: dict[str, list[str]] = {}
    for node in union.parents:
        groups.setdefault(union.root(node), []).append(node)
    member_names = {
        union.root(node): tuple(sorted({name for item in nodes for name in names.get(item, ())}))
        for node, nodes in groups.items()
    }
    nets: list[Net] = []
    dangling: list[ResolvedPin] = []
    for group in sorted(groups.values(), key=lambda nodes: min(nodes)):
        connected_pins = tuple(pin_nodes[node] for node in sorted(group) if node in pin_nodes)
        connected_wires = tuple(wire_nodes[node] for node in sorted(group) if node in wire_nodes)
        net_names = tuple(sorted({name for node in group for name in names.get(node, ())}))
        order = next((member_order[node] for node in group if node in member_order), ())
        members = tuple(member_names[union.root(node)][0] for node in order)
        if not connected_wires and not net_names and len(connected_pins) <= 1:
            dangling.extend(connected_pins)
            continue
        scopes = {
            page_groups[wire_nodes[node][0]]
            if node in wire_nodes
            else page_groups[pin_nodes[node].page]
            if node in pin_nodes
            else page_groups[connection_pages[node]]
            for node in group
            if node in wire_nodes or node in pin_nodes or node in connection_pages
        }
        if not scopes:
            scopes = {node.split("/member/", 1)[0] for node in group if "/member/" in node}
        scope = next(iter(scopes)) if len(scopes) == 1 else ""
        global_sources = tuple(
            sorted({name for node in group for name in global_names.get(node, ())})
        )
        nets.append(
            Net(
                f"net-{len(nets) + 1}",
                net_names,
                connected_pins,
                connected_wires,
                members,
                scope,
                global_sources,
            )
        )
    result = Connectivity(tuple(nets), tuple(dangling), tuple(no_connect))
    from plaineda.schematic.hierarchy import resolve

    return replace(result, flat=resolve(schematic, result))


def data(value: Connectivity) -> Table:
    def pin_data(pin: ResolvedPin) -> Table:
        return Table(
            tuple(
                sorted(
                    (
                        ("page", pin.page),
                        ("instance", pin.instance),
                        ("pin", pin.pin),
                        ("name", pin.name),
                        ("number", pin.number),
                        ("at", (pin.at.x, pin.at.y)),
                        ("bus", pin.bus),
                        ("no_connect", pin.no_connect),
                        ("global", pin.global_),
                        ("physical", pin.physical),
                        ("occurrence", pin.occurrence),
                    )
                )
            )
        )

    nets: list[Value] = []
    for net in value.nets:
        nets.append(
            Table(
                (
                    ("bus_members", net.bus_members),
                    ("id", net.id),
                    ("names", net.names),
                    ("scope", net.scope),
                    ("globals", net.global_names),
                    ("pins", tuple(pin_data(pin) for pin in net.pins)),
                    ("wires", tuple((page, wire) for page, wire in net.wires)),
                )
            )
        )
    from plaineda.schematic.hierarchy import data as flat_data

    return Table(
        (
            ("dangling", tuple(pin_data(pin) for pin in value.dangling)),
            ("nets", tuple(nets)),
            ("no_connect", tuple(pin_data(pin) for pin in value.no_connect)),
            ("flat", flat_data(value.flat) if value.flat is not None else Table()),
        )
    )
