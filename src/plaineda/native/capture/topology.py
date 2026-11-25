"""Independent Dbo electrical membership and transformed pin observations."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import number
from plaineda.native.capture.mapping import device_for
from plaineda.native.capture.runtime import Runtime, quoted
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.connectivity import contains, resolve_pins
from plaineda.schematic.model import Schematic, primitive_for, symbol_for, wire_selector
from plaineda.schematic.spans import merged, overlap
from plaineda.symbol.model import Unit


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
class Observation:
    pins: tuple[NativePin, ...]
    wires: tuple[NativeWire, ...]
    members: tuple[NativeMember, ...] = ()
    references: tuple[NativeReference, ...] = ()


def decode(output: str) -> Observation:
    if len(output) > 32 * 1024 * 1024:
        raise PlainEDAError("NATIVE_OBSERVATION_LIMIT", "Topology facts exceed 32 MiB.")
    groups: dict[str, int] = {"": 0}
    pins: list[NativePin] = []
    wires: list[NativeWire] = []
    legacy_wires: set[int] = set()
    members: list[NativeMember] = []
    references: list[NativeReference] = []

    def group(value: str) -> int:
        if value not in groups:
            groups[value] = len(groups)
        return groups[value]

    def flag(value: str) -> bool:
        if value not in {"0", "1"}:
            raise ValueError("Invalid native boolean")
        return value == "1"

    for line in output.splitlines():
        if not line.startswith("PLAINEDA_FACT\t"):
            continue
        raw = line.split("\t")
        try:
            row = [bytes.fromhex(field).decode("utf-8", "strict") for field in raw[2:]]
            if raw[1] == "REFERENCE" and len(row) == 5:
                references.append(NativeReference(row[0], row[1], row[2], row[3], flag(row[4])))
            elif raw[1] == "PIN" and len(row) == 13:
                pins.append(
                    NativePin(
                        row[0],
                        row[1],
                        row[2],
                        int(row[3]),
                        row[4],
                        row[5],
                        Point(number(row[6]), number(row[7])),
                        group(row[8]),
                        flag(row[9]),
                        flag(row[10]),
                        row[11],
                        flag(row[12]),
                    )
                )
            elif raw[1] == "WIRE" and len(row) in {11, 12}:
                if len(row) == 11:
                    legacy_wires.add(len(wires))
                wires.append(
                    NativeWire(
                        row[0],
                        row[1],
                        Point(number(row[2]), number(row[3])),
                        Point(number(row[4]), number(row[5])),
                        group(row[6]),
                        row[7],
                        row[8],
                        row[9],
                        flag(row[10]),
                        flag(row[11]) if len(row) == 12 else False,
                    )
                )
            elif raw[1] == "MEMBER" and len(row) == 12:
                members.append(
                    NativeMember(
                        row[0],
                        row[1],
                        Point(number(row[2]), number(row[3])),
                        Point(number(row[4]), number(row[5])),
                        int(row[6]),
                        group(row[7]),
                        row[8],
                        row[9],
                        row[10],
                        flag(row[11]),
                    )
                )
            else:
                raise ValueError("Unknown topology fact or arity")
        except (ValueError, UnicodeError) as exc:
            raise PlainEDAError("INVALID_NATIVE_OBSERVATION", "Invalid topology frame.") from exc
    # Older proof frames identify bus class by an independently observed member
    # collection. Current transport also emits the native wire object's class.
    bus_spans = {(member.scene, member.page, member.start, member.end) for member in members}
    return Observation(
        tuple(pins),
        tuple(
            replace(wire, bus=True)
            if index in legacy_wires and (wire.scene, wire.page, wire.start, wire.end) in bus_spans
            else wire
            for index, wire in enumerate(wires)
        ),
        tuple(members),
        tuple(references),
    )


def _verify_span_coverage(
    points: tuple[Point, ...], pieces: list[tuple[Point, Point]], location: str
) -> None:
    if not pieces or any(
        not any(contains(start, end, point) for start, end in pieces) for point in points
    ):
        raise PlainEDAError(
            "NATIVE_TOPOLOGY_MISMATCH",
            "Native wire coverage is incomplete.",
            location,
        )
    if any(
        not any(
            contains(first, last, start) and contains(first, last, end)
            for first, last in zip(points, points[1:], strict=False)
        )
        for start, end in pieces
    ):
        raise PlainEDAError(
            "NATIVE_TOPOLOGY_MISMATCH",
            "Native wire extends outside authored span.",
            location,
        )
    # Every authored straight span must be covered continuously; endpoint
    # coincidence alone cannot conceal a missing middle segment.
    for first, last in zip(points, points[1:], strict=False):
        x_axis = first.x != last.x
        low, high = sorted((first.x, last.x) if x_axis else (first.y, last.y))
        intervals = sorted(
            tuple(sorted((start.x, end.x) if x_axis else (start.y, end.y)))
            for start, end in pieces
            if contains(first, last, start) and contains(first, last, end)
        )
        cursor = low
        for begin, end in intervals:
            if begin > cursor:
                break
            cursor = max(cursor, end)
        if cursor != high:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH",
                "Native wire has a gap or extra extent.",
                location,
            )


def observe(native: Path, runtime: Runtime, directory: Path) -> Observation:
    script = f"set pe_native {quoted(native.resolve())}\n" + Path(__file__).with_suffix(
        ".tcl"
    ).read_text(encoding="utf-8")
    return decode(runtime.run(script, directory))


def verify(value: Schematic, observed: Observation) -> None:
    """Compare native pin positions/numbers and net partitions, without XML compiler feedback."""
    memberships = {page: scene.name for scene in value.memberships for page in scene.pages}
    pages = {(memberships[page.id], page.name): page for page in value.pages}
    expected = compile_connectivity(value)
    expected_pins = {
        (
            memberships[pin.page],
            next(page.name for page in value.pages if page.id == pin.page),
            pin.instance,
            pin.pin,
        ): pin
        for page in value.pages
        for instance in page.instances
        for pin in resolve_pins(
            page, instance, symbol_for(instance, value.definitions), include_excluded=True
        )
    }
    expected_primitives = {
        (page.id, instance.key): primitive_for(instance, value)
        for page in value.pages
        for instance in page.instances
    }
    facts: dict[tuple[str, str, str, str], NativePin] = {}
    for pin in observed.pins:
        page = pages.get((pin.scene, pin.page))
        if page is None:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH", "Native pin belongs to an undeclared Page."
            )
        instance = next(
            (
                instance
                for instance in page.instances
                if instance.reference == pin.reference
                and device_for(
                    symbol_for(instance, value.definitions), instance.unit, instance.device
                )
                == pin.device
            ),
            None,
        )
        if instance is None:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH", "Native instance is undeclared.", pin.reference
            )
        symbol = symbol_for(instance, value.definitions)
        view = next(
            view
            for unit in symbol.units
            if unit.id == instance.unit
            for view in unit.views
            if view.name == instance.view
        )
        definition = next(
            (
                definition
                for definition in view.pins
                if definition.position == pin.position
                and (not isinstance(instance.definition, Unit) or definition.name == pin.name)
            ),
            None,
        )
        if definition is None:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH", "Native pin position is undeclared.", pin.reference
            )
        key = (pin.scene, pin.page, instance.key, definition.id)
        if key in facts:
            raise PlainEDAError("NATIVE_TOPOLOGY_MISMATCH", "Duplicate native pin fact.")
        facts[key] = pin
    if facts.keys() != expected_pins.keys():
        raise PlainEDAError(
            "NATIVE_TOPOLOGY_MISMATCH", "Native pin inventory differs from resolved interfaces."
        )
    for key, pin in expected_pins.items():
        actual = facts[key]
        if (
            actual.at,
            actual.name,
            actual.number,
            actual.no_connect,
            actual.excluded,
            actual.primitive,
        ) != (
            pin.at,
            pin.name,
            pin.number,
            pin.no_connect,
            pin.excluded,
            expected_primitives[(pin.page, pin.instance)],
        ):
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH",
                "Native pin coordinate, number, NoConnect, primitivity or device differs.",
                "/".join(key),
            )

    # Native SchematicNet groups compare the partition of actual pin membership.
    # An unconnected pin has no native group and is its own singleton.
    def label(pin_page: str, reference: str, pin: str) -> tuple[str, str, str, str]:
        return (
            memberships[pin_page],
            next(page.name for page in value.pages if page.id == pin_page),
            reference,
            pin,
        )

    def wire_label(page_id: str, wire: str) -> tuple[str, str, str]:
        return ("wire", page_id, wire)

    def member_label(page_id: str, wire: str, index: int) -> tuple[str, str, str, str]:
        return ("member", page_id, wire, str(index))

    target: set[frozenset[tuple[str, str, str, str] | tuple[str, str, str]]] = {
        frozenset(
            (
                *[label(pin.page, pin.instance, pin.pin) for pin in net.pins],
                *[wire_label(page, wire) for page, wire in net.wires],
            )
        )
        for net in expected.nets
        if net.pins or net.wires
    }
    dangling_labels = {label(pin.page, pin.instance, pin.pin) for pin in expected.dangling}
    target.update(frozenset((item,)) for item in dangling_labels)
    native_groups: dict[object, set[tuple[str, str, str, str] | tuple[str, str, str]]] = {}
    for key, pin in facts.items():
        expected_pin = expected_pins[key]
        is_global_nc = (
            pin.no_connect
            and expected_pin.global_
            and not expected_pin.bus
            and bool(expected_pin.name.strip())
            and expected_primitives[(expected_pin.page, expected_pin.instance)]
        )
        if pin.excluded or (pin.no_connect and not is_global_nc):
            continue
        if key in dangling_labels and pin.group:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH",
                "Dangling native pin cannot carry a net group.",
                pin.reference,
            )
        native_groups.setdefault(pin.group or key, set()).add(key)
    wire_facts: dict[tuple[str, str], list[NativeWire]] = {}
    seen_wire_facts: set[NativeWire] = set()
    for fact in observed.wires:
        if fact in seen_wire_facts:
            raise PlainEDAError("NATIVE_TOPOLOGY_MISMATCH", "Duplicate native wire fact.")
        seen_wire_facts.add(fact)
        page = pages.get((fact.scene, fact.page))
        candidates = (
            []
            if page is None
            else [
                (wire_selector(index), clipped)
                for index, wire in enumerate(page.wires)
                if wire.bus == fact.bus
                for first, last in zip(wire.points, wire.points[1:], strict=False)
                if (clipped := overlap((fact.start, fact.end), (first, last))) is not None
            ]
        )
        if not candidates or merged(tuple(span for _, span in candidates)) != merged(
            ((fact.start, fact.end),)
        ):
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH", "Native wire does not select one authored path."
            )
        if page is None:
            raise PlainEDAError("NATIVE_TOPOLOGY_MISMATCH", "Native wire Page is missing.")
        for selector, clipped in candidates:
            wire_facts.setdefault((page.id, selector), []).append(
                replace(
                    fact,
                    start=clipped[0],
                    end=clipped[1],
                )
            )
            key = wire_label(page.id, selector)
            native_groups.setdefault(fact.group or key, set()).add(key)
    for page in value.pages:
        for index, wire in enumerate(page.wires):
            selector = wire_selector(index)
            pieces = wire_facts.get((page.id, selector), [])
            if any(
                (
                    piece.group,
                    piece.effective_name,
                    piece.authored_name,
                    piece.computed_name,
                    piece.non_group_override,
                )
                != (
                    pieces[0].group,
                    pieces[0].effective_name,
                    pieces[0].authored_name,
                    pieces[0].computed_name,
                    pieces[0].non_group_override,
                )
                for piece in pieces[1:]
            ):
                raise PlainEDAError(
                    "NATIVE_TOPOLOGY_MISMATCH",
                    "Conflicting native wire facts on one conductor.",
                    f"{page.id}/{selector}",
                )
            _verify_span_coverage(
                wire.points,
                [(piece.start, piece.end) for piece in pieces],
                f"{page.id}/{selector}",
            )
    wire_nets = {
        (page_key, wire_key): net for net in expected.nets for page_key, wire_key in net.wires
    }
    authored_scope_names: dict[str, set[str]] = {}
    for net in expected.nets:
        if net.names:
            authored_scope_names.setdefault(net.scope, set()).update(
                name.casefold() for name in net.names
            )
    for (page_id, selector), pieces in wire_facts.items():
        net = wire_nets.get((page_id, selector))
        if net is None:
            continue
        expected_names = {name.casefold() for name in net.names}
        forbidden_names = authored_scope_names.get(net.scope, set())
        for piece in pieces:
            if piece.non_group_override:
                raise PlainEDAError(
                    "NATIVE_TOPOLOGY_MISMATCH",
                    "Native wire has an unauthored non-group override.",
                    f"{page_id}/{selector}",
                )
            if not piece.authored_name and piece.computed_name != piece.effective_name:
                raise PlainEDAError(
                    "NATIVE_TOPOLOGY_MISMATCH",
                    "Native wire computed name disagrees with its effective net name.",
                    f"{page_id}/{selector}",
                )
            actual_name = piece.effective_name.casefold()
            if expected_names:
                if actual_name not in expected_names or (
                    piece.authored_name and piece.authored_name.casefold() not in expected_names
                ):
                    raise PlainEDAError(
                        "NATIVE_TOPOLOGY_MISMATCH",
                        "Native wire net name differs from authored ownership.",
                        f"{page_id}/{selector}",
                    )
            elif piece.authored_name or actual_name in forbidden_names:
                raise PlainEDAError(
                    "NATIVE_TOPOLOGY_MISMATCH",
                    "Unnamed native wire claims an authored net name.",
                    f"{page_id}/{selector}",
                )
    member_facts: dict[tuple[str, str], dict[int, list[NativeMember]]] = {}
    seen_member_facts: set[NativeMember] = set()
    for fact in observed.members:
        if fact in seen_member_facts:
            raise PlainEDAError("NATIVE_TOPOLOGY_MISMATCH", "Duplicate native bus member fact.")
        seen_member_facts.add(fact)
        if fact.non_group_override:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH",
                "Native bus member has an unauthored non-group override.",
            )
        page = pages.get((fact.scene, fact.page))
        candidates = (
            []
            if page is None
            else [
                wire_selector(index)
                for index, wire in enumerate(page.wires)
                if wire.bus
                and any(
                    overlap((fact.start, fact.end), (first, last)) is not None
                    for first, last in zip(wire.points, wire.points[1:], strict=False)
                )
            ]
        )
        if page is None or not candidates:
            raise PlainEDAError("NATIVE_TOPOLOGY_MISMATCH", "Native bus member owner differs.")
        for selector in candidates:
            selected = member_facts.setdefault((page.id, selector), {})
            bucket = selected.setdefault(fact.index, [])
            if bucket and (
                bucket[0].group,
                bucket[0].effective_name,
                bucket[0].authored_name,
                bucket[0].computed_name,
                bucket[0].non_group_override,
            ) != (
                fact.group,
                fact.effective_name,
                fact.authored_name,
                fact.computed_name,
                fact.non_group_override,
            ):
                raise PlainEDAError("NATIVE_TOPOLOGY_MISMATCH", "Split bus member facts disagree.")
            bucket.append(fact)
    member_targets: dict[str, set[tuple[str, str, str, str] | tuple[str, str, str]]] = {}
    authored_wires = {
        (page.id, wire_selector(index)): wire
        for page in value.pages
        for index, wire in enumerate(page.wires)
    }
    nets_by_id = {net.id: net for net in expected.nets}
    for net in expected.nets:
        for page_key, wire_key in net.wires:
            wire = authored_wires[page_key, wire_key]
            if not wire.bus:
                continue
            selected = member_facts.pop((page_key, wire_key), {})
            if set(selected) != set(range(len(net.bus_members))):
                raise PlainEDAError(
                    "NATIVE_TOPOLOGY_MISMATCH",
                    "Native bus width differs.",
                    f"{page_key}/{wire_key}: {len(selected)} != {len(net.bus_members)}",
                )
            for index, member in enumerate(net.bus_members):
                scalar_id = expected.bus_wire_nets.get((page_key, wire_key, index))
                scalar = nets_by_id[scalar_id] if scalar_id is not None else next(
                    n
                    for n in expected.nets
                    if member in n.names and not n.bus_members and n.scope == net.scope
                )
                fragments = selected[index]
                _verify_span_coverage(
                    wire.points,
                    [(fragment.start, fragment.end) for fragment in fragments],
                    f"{page_key}/{wire_key}[{index}]",
                )
                fact = fragments[0]
                if (
                    fact.effective_name not in scalar.names
                    or fact.computed_name not in scalar.names
                    or fact.authored_name
                ):
                    raise PlainEDAError(
                        "NATIVE_TOPOLOGY_MISMATCH",
                        "Native bus member name differs.",
                        repr((page_key, wire_key, index, scalar.names, fact)),
                    )
                key = member_label(page_key, wire_key, index)
                member_targets.setdefault(scalar.id, set()).add(key)
                native_groups.setdefault(fact.group or key, set()).add(key)
    for scalar_id, keys in member_targets.items():
        scalar = nets_by_id[scalar_id]
        attached = next(
            (
                group
                for group in target
                if any(label(p.page, p.instance, p.pin) in group for p in scalar.pins)
                or any(wire_label(p, w) in group for p, w in scalar.wires)
            ),
            frozenset[tuple[str, str, str, str] | tuple[str, str, str]](),
        )
        target.discard(attached)
        target.add(attached | keys)
    if member_facts:
        raise PlainEDAError("NATIVE_TOPOLOGY_MISMATCH", "Native bus member inventory differs.")
    seen_references: set[tuple[str, str, str, str]] = set()
    for ref in observed.references:
        page = pages.get((ref.scene, ref.page))
        if page is None:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH", "Native reference Page is missing.", ref.reference
            )
        ref_key = (ref.scene, ref.page, ref.reference, ref.device)
        if ref_key in seen_references:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH", "Duplicate native reference fact.", ref.reference
            )
        seen_references.add(ref_key)
        page_defs = value.page_definitions(page)
        matched_inst = next(
            (
                inst
                for inst in page.instances
                if inst.reference == ref.reference
                and device_for(symbol_for(inst, page_defs), inst.unit, inst.device) == ref.device
                and inst.reference_fixed == ref.fixed
            ),
            None,
        )
        if matched_inst is None:
            raise PlainEDAError(
                "NATIVE_TOPOLOGY_MISMATCH",
                "Native reference disagrees with authored instance state.",
                ref.reference,
            )
    expected_references = {
        (
            scene_name,
            page.name,
            inst.reference,
            device_for(symbol_for(inst, value.page_definitions(page)), inst.unit, inst.device),
        )
        for scene_name, page in ((memberships[p.id], p) for p in value.pages)
        for inst in page.instances
    }
    if seen_references != expected_references:
        raise PlainEDAError(
            "NATIVE_TOPOLOGY_MISMATCH",
            "Native reference inventory differs from authored instances.",
        )
    actual = {frozenset(group) for group in native_groups.values()}
    if actual != target:
        raise PlainEDAError(
            "NATIVE_TOPOLOGY_MISMATCH",
            "Native pin net membership differs from compiled topology.",
            repr(
                {
                    "expected_only": [sorted(g) for g in target - actual][:2],
                    "native_only": [sorted(g) for g in actual - target][:2],
                }
            ),
        )
