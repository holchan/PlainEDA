"""Exact topology and named-scope compilation from authored Schematic scenes."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field, replace
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value
from plaineda.core.geometry import Point
from plaineda.core.values import decimal_from_fraction
from plaineda.schematic.model import (
    Bus,
    ConnectionRole,
    Instance,
    Page,
    Schematic,
    Wire,
    primitive_for,
    symbol_for,
    wire_selector,
)
from plaineda.symbol.model import Pin, Symbol, select_mapping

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
    isolated: bool = False


@dataclass(frozen=True)
class Connectivity:
    nets: tuple[Net, ...]
    dangling: tuple[ResolvedPin, ...]
    no_connect: tuple[ResolvedPin, ...]
    flat: FlatConnectivity | None = None
    bus_pin_nets: dict[tuple[str, str, str, int], str] = field(
        default_factory=lambda: dict[tuple[str, str, str, int], str]()
    )
    bus_wire_nets: dict[tuple[str, str, int], str] = field(
        default_factory=lambda: dict[tuple[str, str, int], str]()
    )
    port_nets: dict[tuple[str, str], str] = field(
        default_factory=lambda: dict[tuple[str, str], str]()
    )


def transform(
    point: Point,
    at: Point,
    rotation: int = 0,
    mirror: bool = False,
    bounds: tuple[Point, Point] | None = None,
) -> Point:
    # Placed-instance location anchors the symbol's local origin frame (0, 0)
    # under Capture's bounding-box extent (width, height) mirror/rotation rules,
    # matching Dbo GetOffsetHotSpot across all eight orientation combinations.
    x, y = Fraction(point.x), Fraction(point.y)
    minimum, maximum = bounds or (Point(Decimal(0), Decimal(0)), Point(Decimal(0), Decimal(0)))
    width = Fraction(maximum.x) - Fraction(minimum.x)
    height = Fraction(maximum.y) - Fraction(minimum.y)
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
    return Point(
        decimal_from_fraction(Fraction(at.x) + x), decimal_from_fraction(Fraction(at.y) + y)
    )


def contains(first: Point, last: Point, point: Point) -> bool:
    fx, fy = Fraction(first.x), Fraction(first.y)
    lx, ly = Fraction(last.x), Fraction(last.y)
    px, py = Fraction(point.x), Fraction(point.y)
    if (lx - fx) * (py - fy) != (ly - fy) * (px - fx):
        return False
    return min(fx, lx) <= px <= max(fx, lx) and min(fy, ly) <= py <= max(fy, ly)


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
    mapping = select_mapping(symbol, unit.id, instance.device)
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
    wire_union = Union()
    wire_names: dict[tuple[bool, str], _Node] = {}
    for idx, wire in enumerate(page.wires):
        w_node: _Node = (str(idx),)
        wire_union.root(w_node)
        for label_name in (wire.name, *(alias.name for alias in wire.aliases)):
            if label_name.strip():
                key = (wire.bus, label_name.casefold())
                if key in wire_names:
                    wire_union.join(w_node, wire_names[key])
                else:
                    wire_names[key] = w_node
    wire_bounds = [
        (
            min(p.x for p in w.points),
            max(p.x for p in w.points),
            min(p.y for p in w.points),
            max(p.y for p in w.points),
            idx,
            w,
        )
        for idx, w in enumerate(page.wires)
    ]
    wire_bounds.sort(key=lambda item: item[0])
    for idx, (_min_x, max_x, min_y, max_y, i, wire) in enumerate(wire_bounds):
        for o_min_x, _o_max_x, o_min_y, o_max_y, j, other in wire_bounds[idx + 1 :]:
            if o_min_x > max_x:
                break
            if o_max_y < min_y or o_min_y > max_y or wire.bus != other.bus:
                continue
            if (
                any(on_wire(other, pt) for pt in (wire.points[0], wire.points[-1]))
                or any(on_wire(wire, pt) for pt in (other.points[0], other.points[-1]))
                or any(
                    on_wire(wire, pt) and on_wire(other, pt)
                    for pt in (*wire.junctions, *other.junctions)
                )
            ):
                wire_union.join((str(i),), (str(j),))
    electrical_contacts: dict[bool, set[Point]] = {False: set(), True: set()}
    for instance in page.instances:
        for pin in resolve_pins(page, instance, symbol_for(instance, symbols)):
            if pin.physical and not pin.no_connect:
                electrical_contacts[pin.bus].add(pin.at)
    for connection in page.connections:
        if connection.role not in (
            ConnectionRole.GLOBAL,
            ConnectionRole.OFFPAGE,
            ConnectionRole.PORT,
        ):
            continue
        definition = definitions[connection.definition]
        view = definition.units[0].views[0]
        is_bus = Bus.recognize(connection.name) is not None
        electrical_contacts[is_bus].update(
            transform(
                pin.hotspot, connection.at, connection.rotation, connection.mirror, view.bounds
            )
            for pin in view.pins
        )
    wire_xs = [item[0] for item in wire_bounds]
    for is_bus, pts in electrical_contacts.items():
        for pt in pts:
            start = bisect_right(wire_xs, pt.x)
            touching = [
                i
                for min_x, max_x, min_y, max_y, i, wire in wire_bounds[:start]
                if min_x <= pt.x <= max_x
                and min_y <= pt.y <= max_y
                and wire.bus == is_bus
                and on_wire(wire, pt)
            ]
            for other_idx in touching[1:]:
                wire_union.join((str(touching[0]),), (str(other_idx),))
    for idx, (_min_x, max_x, min_y, max_y, i, wire) in enumerate(wire_bounds):
        for o_min_x, _o_max_x, o_min_y, o_max_y, j, other in wire_bounds[idx + 1 :]:
            if o_min_x > max_x:
                break
            if o_max_y < min_y or o_min_y > max_y or wire.bus != other.bus:
                continue
            if wire_union.root((str(i),)) == wire_union.root((str(j),)):
                continue
            for pt in wire.points[1:-1]:
                if on_wire(other, pt) and pt not in wire.junctions and pt not in other.junctions:
                    raise PlainEDAError(
                        "CAPTURE_UNJUNCTIONED_CROSSING_UNSUPPORTED",
                        "Splitting polylines at a shared un-junctioned vertex would merge nets.",
                        f"{page.id}: {pt}",
                    )
            for pt in other.points[1:-1]:
                if on_wire(wire, pt) and pt not in wire.junctions and pt not in other.junctions:
                    raise PlainEDAError(
                        "CAPTURE_UNJUNCTIONED_CROSSING_UNSUPPORTED",
                        "Splitting polylines at a shared un-junctioned vertex would merge nets.",
                        f"{page.id}: {pt}",
                    )
    cuts_by_bus = {
        is_bus: sorted(cuts[is_bus], key=lambda p: (p.x, p.y)) for is_bus in (False, True)
    }
    cuts_x_by_bus = {is_bus: [p.x for p in cuts_by_bus[is_bus]] for is_bus in (False, True)}
    interior_cuts_map: dict[tuple[bool, Point], set[int]] = {}
    result: list[Wire] = []
    for wire_idx, wire in enumerate(page.wires):
        spans: list[tuple[Point, Point]] = []
        bus_cuts = cuts_by_bus[wire.bus]
        bus_cut_xs = cuts_x_by_bus[wire.bus]
        for first, last in zip(wire.points, wire.points[1:], strict=False):
            min_x, max_x = (first.x, last.x) if first.x <= last.x else (last.x, first.x)
            min_y, max_y = (first.y, last.y) if first.y <= last.y else (last.y, first.y)
            start_idx = bisect_left(bus_cut_xs, min_x)
            end_idx = bisect_right(bus_cut_xs, max_x)
            candidate_points = [
                p
                for p in bus_cuts[start_idx:end_idx]
                if min_y <= p.y <= max_y and contains(first, last, p)
            ]
            for p in candidate_points:
                if p != wire.points[0] and p != wire.points[-1] and p not in wire.junctions:
                    interior_cuts_map.setdefault((wire.bus, p), set()).add(wire_idx)
            points = sorted(candidate_points, key=lambda p: (p.x, p.y))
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
    for (_is_bus, pt), interior_wires in interior_cuts_map.items():
        if len(interior_wires) > 1:
            roots = {wire_union.root((str(i),)) for i in interior_wires}
            if len(roots) > 1:
                raise PlainEDAError(
                    "CAPTURE_UNJUNCTIONED_CROSSING_UNSUPPORTED",
                    "Splitting polylines at an un-junctioned crossing would merge nets.",
                    f"{page.id}: {pt}",
                )
    return tuple(result)


type _Node = tuple[str, ...]


class Union:
    def __init__(self) -> None:
        self.parents: dict[_Node, _Node] = {}

    def root(self, node: _Node) -> _Node:
        self.parents.setdefault(node, node)
        cur = node
        path: list[_Node] = []
        while self.parents[cur] != cur:
            path.append(cur)
            cur = self.parents[cur]
        for item in path:
            self.parents[item] = cur
        return cur

    def join(self, left: _Node, right: _Node) -> None:
        a, b = self.root(left), self.root(right)
        self.parents[max(a, b)] = min(a, b)


def compile(schematic: Schematic) -> Connectivity:
    union = Union()
    page_groups = {page: scene.name for scene in schematic.memberships for page in scene.pages}
    wire_nodes: dict[_Node, tuple[str, str]] = {}
    pin_nodes: dict[_Node, ResolvedPin] = {}
    names: dict[_Node, set[str]] = {}
    buses: dict[_Node, tuple[str, ...]] = {}
    primary_bus_expressions: dict[_Node, tuple[int, str]] = {}
    bus_expression_order = 0
    named: dict[tuple[str, str, bool, str], _Node] = {}
    typed_connections: dict[tuple[str, ConnectionRole, bool, str], _Node] = {}
    bus_entry_links: list[tuple[_Node, tuple[_Node, ...], str]] = []
    bus_entries: list[tuple[tuple[_Node, ...], tuple[_Node, ...], str]] = []
    no_connect: list[ResolvedPin] = []
    connection_pages: dict[_Node, str] = {}
    port_conns: list[tuple[str, _Node, bool, str]] = []
    isolated_nodes: set[_Node] = set()
    global_pins: list[tuple[_Node, ResolvedPin]] = []
    global_names: dict[_Node, set[str]] = {}

    def named_join(
        node: _Node, name: str, scope: str, *, kind: str = "page", bus: bool = False
    ) -> None:
        if not name.strip():
            return
        names.setdefault(node, set()).add(name)
        selected = (kind, scope, bus, name.casefold())
        if selected in named:
            union.join(node, named[selected])
        else:
            named[selected] = node

    for page in schematic.pages:
        wires: dict[_Node, Wire] = {}
        for index, wire in enumerate(page.wires):
            for junction in wire.junctions:
                if not on_wire(wire, junction):
                    raise PlainEDAError(
                        "INVALID_JUNCTION",
                        "A wire junction must lie on its wire geometry.",
                        f"{page.id}/wires[{index}]: {junction}",
                    )
            selector = wire_selector(index)
            node: _Node = ("wire", page.id, selector)
            wires[node] = wire
            wire_nodes[node] = (page.id, selector)
        for node, wire in wires.items():
            union.root(node)
            for alias in wire.aliases:
                # The enclosing Wire owns the alias. Its location is authored
                # text presentation and need not lie on the conductor. Plain
                # names are local to one Page; cross-page links are typed below.
                named_join(node, alias.name, page.id, bus=wire.bus)
            if wire.name:
                named_join(node, wire.name, page.id, bus=wire.bus)
            if wire.bus:
                buses[node] = ()
                expression = wire.name or next(
                    (alias.name for alias in wire.aliases if alias.name.strip()), ""
                )
                if expression:
                    buses[node] = Bus.parse(expression).members
                    primary_bus_expressions[node] = (bus_expression_order, expression)
                    bus_expression_order += 1
        wire_bounds: list[tuple[Decimal, Decimal, Decimal, Decimal, _Node, Wire]] = []
        for node, wire in wires.items():
            xs = [pt.x for pt in wire.points]
            ys = [pt.y for pt in wire.points]
            wire_bounds.append((min(xs), max(xs), min(ys), max(ys), node, wire))
        wire_bounds.sort(key=lambda item: item[0])
        for idx, (_min_x, max_x, min_y, max_y, node, wire) in enumerate(wire_bounds):
            for o_min_x, _o_max_x, o_min_y, o_max_y, other_node, other in wire_bounds[idx + 1 :]:
                if o_min_x > max_x:
                    break
                if o_max_y < min_y or o_min_y > max_y or wire.bus != other.bus:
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
        page_defs = schematic.page_definitions(page)
        symbols = {symbol.id: symbol for symbol in page_defs}
        page_physical_pins: list[tuple[Decimal, Decimal, _Node, ResolvedPin]] = []
        pins_by_point: dict[tuple[Point, bool], list[_Node]] = {}
        for instance in page.instances:
            primitive = primitive_for(instance, schematic)
            for pin in resolve_pins(page, instance, symbol_for(instance, page_defs)):
                node = ("pin", page.id, instance.key, pin.pin)
                if pin.no_connect:
                    no_connect.append(pin)
                    # A native snapshot can retain a NoConnect marker where a
                    # conductor passes. Preserve both authored facts; ordinary
                    # marked terminals remain outside electrical membership,
                    # while named scalar primitive globals keep their scoped
                    # global association without geometric wire/pin contacts.
                    if not (primitive and pin.global_ and not pin.bus and pin.name.strip()):
                        continue
                pin_nodes[node] = pin
                union.root(node)
                if pin.physical and not pin.no_connect:
                    page_physical_pins.append((pin.at.x, pin.at.y, node, pin))
                    pins_by_point.setdefault((pin.at, pin.bus), []).append(node)
                if pin.global_:
                    global_pins.append((node, pin))
                elif pin.bus and pin.name.strip():
                    names.setdefault(node, set()).add(pin.name)
                if pin.bus:
                    buses[node] = Bus.parse(pin.name).members
                    primary_bus_expressions[node] = (bus_expression_order, pin.name)
                    bus_expression_order += 1
        page_physical_pins.sort(key=lambda item: item[0])
        pin_xs = [item[0] for item in page_physical_pins]
        for min_x, max_x, min_y, max_y, wire_node, wire in wire_bounds:
            start = bisect_left(pin_xs, min_x)
            end = bisect_right(pin_xs, max_x)
            for _, py, p_node, pin in page_physical_pins[start:end]:
                if min_y <= py <= max_y and wire.bus == pin.bus and on_wire(wire, pin.at):
                    union.join(p_node, wire_node)
        # Coincident electrical pins connect without a drawn wire; graphics never enter this map.
        for group in pins_by_point.values():
            if len(group) > 1:
                first = group[0]
                for other_node in group[1:]:
                    union.join(first, other_node)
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
            node = ("conn", page.id, str(index))
            connection_pages[node] = page.id
            union.root(node)
            bus = Bus.recognize(connection.name)
            is_bus = bus is not None
            if is_bus:
                buses[node] = ()
                primary_bus_expressions[node] = (bus_expression_order, connection.name)
                bus_expression_order += 1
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
            for pin_node in pins_by_point.get((at, is_bus), ()):
                union.join(node, pin_node)
            named_join(node, connection.name, page.id, bus=is_bus)
            if connection.role in {ConnectionRole.PORT, ConnectionRole.OFFPAGE}:
                isolated_nodes.add(node)
            if (
                connection.role
                in {
                    ConnectionRole.GLOBAL,
                    ConnectionRole.OFFPAGE,
                    ConnectionRole.PORT,
                }
                and connection.name.strip()
            ):
                # These names are explicitly typed electrical interfaces. A
                # plain wire label remains Page-local, while matching typed
                # connectors join only inside their enclosing Scene.
                typed_key = (
                    page_groups[page.id],
                    connection.role,
                    is_bus,
                    connection.name.casefold(),
                )
                if typed_key in typed_connections:
                    union.join(node, typed_connections[typed_key])
                else:
                    typed_connections[typed_key] = node
            if connection.role == ConnectionRole.GLOBAL and connection.name.strip():
                global_names.setdefault(node, set()).add(connection.name)
            if connection.role == ConnectionRole.PORT and connection.name.strip():
                port_conns.append((page_groups[page.id], node, is_bus, connection.name))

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
            bus_entries.append((tuple(scalar), tuple(bus_nodes), f"{page.id}/bus_entries[{index}]"))

    for node, pin in global_pins:
        if not pin.name.strip():
            continue
        scene = page_groups[pin.page]
        named_join(node, pin.name, scene, kind="scene", bus=pin.bus)
        global_key = (scene, ConnectionRole.GLOBAL, pin.bus, pin.name.casefold())
        if global_key in typed_connections:
            union.join(node, typed_connections[global_key])
        global_names.setdefault(node, set()).add(pin.name)

    # Bus containers are distinct from their scalar members. Name sources on one
    # connected bus first absorb contained ranges, then map remaining ranges in
    # their authored order. A BusEntry never invents a scalar name.
    preliminary: dict[_Node, list[_Node]] = {}
    for node in union.parents:
        preliminary.setdefault(union.root(node), []).append(node)
    group_names = {
        root: {name.casefold() for node in nodes for name in names.get(node, ())}
        for root, nodes in preliminary.items()
    }
    scalar_names = {
        node: group_names[union.root(node)]
        for scalar_nodes, _, _ in bus_entries
        for node in scalar_nodes
    }
    member_order: dict[_Node, tuple[_Node, ...]] = {}
    wire_member_order: dict[_Node, tuple[_Node, ...]] = {}
    bus_member_names: dict[_Node, tuple[str, ...]] = {}
    bus_root_by_node: dict[_Node, _Node] = {}
    member_anchors_by_root: dict[_Node, dict[str, _Node]] = {}
    entry_members: dict[_Node, dict[str, _Node]] = {}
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

        def member_node(name: str, scope: str = scope, root: _Node = root) -> _Node:
            # A bus member belongs to this connected bus group. Page-local names
            # attach only on participating pages or through an explicit BusEntry;
            # equal names elsewhere must not merge otherwise unrelated bus groups.
            node: _Node = ("member", scope, *root, name.casefold())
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
                if bus.base.casefold() == other.base.casefold():
                    continue
                for left, right in zip(bus.members, other.members, strict=False):
                    union.join(member_node(left), member_node(right))
        by_base_root: dict[tuple[str, _Node], set[str]] = {}
        for bus in expressions:
            base_key = bus.base.casefold()
            for member in bus.members:
                bucket = by_base_root.setdefault((base_key, union.root(member_node(member))), set())
                bucket.add(member.casefold())
                if len(bucket) > 1:
                    raise PlainEDAError(
                        "BUS_MEMBER_COLLISION",
                        f"Connected bus expressions short distinct members of {bus.base!r}: "
                        f"{sorted(bucket)}.",
                        bus.base,
                    )
        primary = min(
            (primary_bus_expressions[node] for node in nodes if node in primary_bus_expressions),
            default=None,
        )
        primary_bus = Bus.parse(primary[1]) if primary is not None else None
        primary_is_complete = primary_bus is not None and {
            union.root(member_node(member)) for member in primary_bus.members
        } == {union.root(member_node(member)) for bus in expressions for member in bus.members}
        selected = (
            primary_bus
            if primary_is_complete and primary_bus is not None
            else min(expressions, key=lambda bus: (-len(bus.indices), bus.name.casefold()))
        )
        ordered_members: list[str] = []
        seen_roots: set[_Node] = set()
        for bus in (selected, *expressions):
            for member in bus.members:
                member_root = union.root(member_node(member))
                if member_root not in seen_roots:
                    seen_roots.add(member_root)
                    ordered_members.append(member)
        if primary_is_complete:
            bus_member_names[root] = tuple(ordered_members)
        anchors = tuple(member_node(member) for member in ordered_members)
        member_anchors_by_root[root] = {
            member.casefold(): member_node(member) for bus in expressions for member in bus.members
        }
        # Preserve ordered bus aliases before scalar conductors can short their members.
        entry_members[root] = {
            name: union.root(anchor) for name, anchor in member_anchors_by_root[root].items()
        }
        for node in nodes:
            member_order[node] = anchors
            if node in wire_nodes and node in primary_bus_expressions:
                wire_member_order[node] = tuple(
                    member_node(member)
                    for member in Bus.parse(primary_bus_expressions[node][1]).members
                )
        if any(node in isolated_nodes for node in nodes):
            isolated_nodes.update(anchors)
        for node, member in zip(anchors, ordered_members, strict=True):
            names.setdefault(node, set()).add(member)
            # Only wire/alias/connection/global bus names join scalar nets by name on a Page;
            # non-global bus pin names alone must not short separate conductors.
            root_anchor = union.root(node)
            conductor_members = [
                m
                for bus in expressions
                if any(
                    bus.name in names.get(n, ())
                    for n in nodes
                    if (
                        n in wire_nodes
                        or n in connection_pages
                        or any(gn == n for gn, _ in global_pins)
                    )
                )
                for m in bus.members
                if union.root(member_node(m)) == root_anchor
            ]
            for page_id in group_pages:
                for cond_member in dict.fromkeys(conductor_members):
                    named_join(node, cond_member, page_id)

    before_port_roots = {
        anchor: union.root(anchor)
        for anchors in member_anchors_by_root.values()
        for anchor in anchors.values()
    }
    port_members: dict[tuple[str, str], _Node] = {}
    for scene_name, conn_node, is_bus, conn_name in port_conns:
        if is_bus:
            anchors = member_anchors_by_root.get(bus_root_by_node.get(conn_node, ()), {})
            projections = tuple(
                (member, anchors[member.casefold()])
                for member in Bus.parse(conn_name).members
                if member.casefold() in anchors
            )
        else:
            projections = ((conn_name, conn_node),)
        for member, projected_node in projections:
            key = (scene_name, member.casefold())
            previous = port_members.get(key)
            if previous is None:
                port_members[key] = projected_node
            else:
                union.join(previous, projected_node)

    for root, nodes in preliminary.items():
        if not any(node in buses for node in nodes):
            continue
        expressions = tuple(
            Bus.parse(name) for name in sorted({n for node in nodes for n in names.get(node, ())})
        )
        anchors = member_anchors_by_root.get(root, {})
        by_port_root: dict[tuple[str, _Node], dict[_Node, set[str]]] = {}
        for bus in expressions:
            base_key = bus.base.casefold()
            for member in bus.members:
                anchor = anchors.get(member.casefold())
                if anchor is None:
                    continue
                port_bucket = by_port_root.setdefault(
                    (base_key, union.root(anchor)),
                    {},
                )
                port_bucket.setdefault(before_port_roots[anchor], set()).add(member.casefold())
                if len(port_bucket) > 1:
                    collision_members = sorted(
                        name for names in port_bucket.values() for name in names
                    )
                    raise PlainEDAError(
                        "BUS_MEMBER_COLLISION",
                        f"Port connections short distinct members of {bus.base!r}: "
                        f"{collision_members}.",
                        bus.base,
                    )

    for scalar_nodes, bus_nodes, location in bus_entries:
        for scalar_node in scalar_nodes:
            matches = [
                (bus_node, name, member)
                for bus_node in bus_nodes
                for name, member in entry_members.get(
                    bus_root_by_node.get(bus_node, ()), {}
                ).items()
                if name in scalar_names[scalar_node]
            ]
            if len({member for _, _, member in matches}) > 1:
                raise PlainEDAError(
                    "BUS_MEMBER_AMBIGUOUS",
                    "A scalar entry maps to multiple bus members.",
                    location,
                )
            bus_entry_links.extend(
                (scalar_node, (bus_node,), name) for bus_node, name, _ in matches
            )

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

    groups: dict[_Node, list[_Node]] = {}
    for node in union.parents:
        groups.setdefault(union.root(node), []).append(node)
    member_names = {
        union.root(node): tuple(sorted({name for item in nodes for name in names.get(item, ())}))
        for node, nodes in groups.items()
    }
    nets: list[Net] = []
    dangling: list[ResolvedPin] = []
    net_by_root: dict[_Node, str] = {}
    for group in sorted(groups.values(), key=lambda nodes: min(nodes)):
        connected_pins = tuple(pin_nodes[node] for node in sorted(group) if node in pin_nodes)
        connected_wires = tuple(wire_nodes[node] for node in sorted(group) if node in wire_nodes)
        net_names = tuple(sorted({name for node in group for name in names.get(node, ())}))
        bus_root = next(
            (bus_root_by_node[node] for node in group if node in bus_root_by_node), None
        )
        order = next((member_order[node] for node in group if node in member_order), ())
        members = bus_member_names.get(
            bus_root or (),
            tuple(dict.fromkeys(member_names[union.root(node)][0] for node in order)),
        )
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
            scopes = {node[1] for node in group if node[0] == "member"}
        scope = next(iter(scopes)) if len(scopes) == 1 else ""
        global_sources = tuple(
            sorted({name for node in group for name in global_names.get(node, ())})
        )
        net_id = f"net-{len(nets) + 1}"
        net_by_root[union.root(group[0])] = net_id
        nets.append(
            Net(
                net_id,
                net_names,
                connected_pins,
                connected_wires,
                members,
                scope,
                global_sources,
                any(node in isolated_nodes for node in group),
            )
        )
    bus_pin_nets: dict[tuple[str, str, str, int], str] = {}
    for pin_node, resolved_pin in pin_nodes.items():
        if not resolved_pin.bus or pin_node not in bus_root_by_node:
            continue
        anchors_map = member_anchors_by_root.get(bus_root_by_node[pin_node], {})
        for idx, member in enumerate(Bus.parse(resolved_pin.name).members):
            anchor = anchors_map.get(member.casefold())
            if anchor is not None:
                net_id = net_by_root.get(union.root(anchor))
                if net_id is not None:
                    bus_pin_nets[
                        (resolved_pin.page, resolved_pin.instance, resolved_pin.pin, idx)
                    ] = net_id
    bus_wire_nets: dict[tuple[str, str, int], str] = {}
    for wire_node, (page_id, selector) in wire_nodes.items():
        if wire_node not in bus_root_by_node:
            continue
        for idx, anchor in enumerate(
            wire_member_order.get(wire_node, member_order.get(wire_node, ()))
        ):
            net_id = net_by_root.get(union.root(anchor))
            if net_id is not None:
                bus_wire_nets[(page_id, selector, idx)] = net_id
    port_nets: dict[tuple[str, str], str] = {}
    for scene_name, conn_node, is_bus, conn_name in port_conns:
        if is_bus:
            anchors_map = member_anchors_by_root.get(bus_root_by_node.get(conn_node, ()), {})
            for member in Bus.parse(conn_name).members:
                anchor = anchors_map.get(member.casefold())
                if anchor is not None:
                    net_id = net_by_root.get(union.root(anchor))
                    if net_id is not None:
                        port_nets[(scene_name, member.casefold())] = net_id
        else:
            net_id = net_by_root.get(union.root(conn_node))
            if net_id is not None:
                port_nets[(scene_name, conn_name.casefold())] = net_id
    result = Connectivity(
        tuple(nets),
        tuple(dangling),
        tuple(no_connect),
        bus_pin_nets=bus_pin_nets,
        bus_wire_nets=bus_wire_nets,
        port_nets=port_nets,
    )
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
