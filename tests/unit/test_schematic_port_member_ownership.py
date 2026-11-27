"""Explicit Port members identify Scene-scoped electrical interfaces."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal, getcontext
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import plaineda
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.engine import load, write_sources
from plaineda.schematic.model import (
    BusEntry,
    Connection,
    ConnectionRole,
    Instance,
    Page,
    PinOverride,
    Scene,
    Schematic,
    Wire,
)
from plaineda.symbol.model import Pin, Role, Symbol, Unit, View


def point(x: int, y: int = 0) -> Point:
    return Point(Decimal(x), Decimal(y))


def schematic(
    *,
    second_range: str = "D[2..0]",
    second_page_first: bool = False,
    scene_page_first: bool = False,
    reverse_connectors: bool = False,
    case_variant: bool = False,
    identical_ports: bool = False,
    scalar_member_port: str = "",
    wrong_port: bool = False,
    no_connect: bool = False,
) -> Schematic:
    bus_pin = Pin("bus", "D[1..0]", 0, point(0), point(0), bus=True)
    scalar_pin = Pin("pin", "END", 0, point(0), point(0))
    block = Symbol("block", "Block", (Unit("main", (View("normal", pins=(bus_pin,)),)),))
    terminal = Symbol(
        "terminal", "Terminal", (Unit("main", (View("normal", pins=(scalar_pin,)),)),)
    )
    port = Symbol(
        "port", "Port", (Unit("main", (View("normal", pins=(bus_pin,)),)),), role=Role.PORT
    )
    scalar_port_pin = replace(scalar_pin, name="D0")
    scalar_port = Symbol(
        "scalar-port",
        "Scalar Port",
        (Unit("main", (View("normal", pins=(scalar_port_pin,)),)),),
        role=Role.PORT,
    )
    part_pins = (
        replace(scalar_pin, id="a", name="A", hotspot=point(0), start=point(0)),
        replace(scalar_pin, id="b", name="B", position=1, hotspot=point(20), start=point(20)),
        replace(scalar_pin, id="c", name="C", position=2, hotspot=point(40), start=point(40)),
    )
    part = Symbol("part", "Part", (Unit("main", (View("normal", pins=part_pins),)),))

    top_instances = []
    top_wires = []
    top_entries = []
    for key, offset, prefix in (("X1", 0, "A"), ("X2", 100, "B")):
        top_instances.append(
            Instance(key, "block", "main", point(offset), primitive=False, contents="middle")
        )
        top_wires.append(
            Wire((point(offset), point(offset + 40)), bus=True, name=f"{prefix}[1..0]")
        )
        for member in (1, 0):
            x = offset + 10 + 20 * (1 - member)
            top_instances.append(Instance(f"{prefix}{member}", "terminal", "main", point(x, 20)))
            top_wires.append(Wire((point(x, 10), point(x, 20)), name=f"{prefix}{member}"))
            top_entries.append(BusEntry(point(x - 5), point(x, 10)))
    top = Page(
        "top",
        "Top",
        instances=tuple(top_instances),
        wires=tuple(top_wires),
        bus_entries=tuple(top_entries),
    )
    middle = Page(
        "middle",
        "Middle",
        instances=(Instance("Y", "block", "main", point(0), primitive=False, contents="leaf"),),
        wires=(Wire((point(-10), point(10)), bus=True, name="D[1..0]"),),
        connections=(Connection(ConnectionRole.PORT, "D[1..0]", "port", point(-10)),),
    )

    def leaf_page(
        page_id: str, page_name: str, reference: str, expression: str, port_name: str
    ) -> Page:
        connections = [Connection(ConnectionRole.PORT, port_name, "port", point(-10))]
        if page_id == "second":
            connector_base = port_name[0] if wrong_port else expression[0]
            connections.append(
                Connection(ConnectionRole.PORT, f"{connector_base}[0..1]", "port", point(-10))
            )
        if page_id == "leaf" and scalar_member_port == "scalar":
            connections.append(Connection(ConnectionRole.PORT, "D0", "scalar-port", point(20, 10)))
        if reverse_connectors:
            connections.reverse()
        wires = (
            Wire((point(-10), point(50)), bus=True, name=expression),
            Wire((point(0, 10), point(0, 20)), name="D1"),
            Wire((point(20, 10), point(20, 20)), name="D0"),
        )
        entries = (BusEntry(point(-5), point(0, 10)), BusEntry(point(15), point(20, 10)))
        if "2" in expression:
            wires = (*wires, Wire((point(40, 10), point(40, 20)), name="D2"))
            entries = (*entries, BusEntry(point(35, 10), point(40, 10)))
        instances = (Instance(reference, "part", "main", point(0, 20)),)
        return Page(
            page_id,
            page_name,
            instances=instances,
            wires=tuple(wires),
            bus_entries=tuple(entries),
            connections=tuple(connections),
        )

    first_port = "E[1..0]" if wrong_port else "D[1..0]"
    second_base = "d" if case_variant else "D"
    selected_range = "D[1..0]" if identical_ports else second_range
    second_expression = selected_range.replace("D", second_base, 1)
    second_port = "E[2..0]" if wrong_port else second_expression
    first = leaf_page("leaf", "Leaf", "R", "D[1..0]", first_port)
    second = leaf_page("second", "Second leaf", "R2", second_expression, second_port)
    child_pages = (second, first) if second_page_first else (first, second)
    scene_pages = ("second", "leaf") if scene_page_first else ("leaf", "second")
    if scalar_member_port == "collision":
        bridge = Page(
            "bridge",
            "Bridge",
            wires=(Wire((point(-20, 10), point(-20, 20)), name="COMMON"),),
            connections=(
                Connection(ConnectionRole.PORT, "D0", "scalar-port", point(-20, 10)),
                Connection(ConnectionRole.PORT, "D1", "scalar-port", point(-20, 10)),
            ),
        )
        child_pages = (*child_pages, bridge)
        scene_pages = (*scene_pages, "bridge")
    elif scalar_member_port == "separate":
        scalar_page = Page(
            "scalar",
            "Scalar child",
            instances=(Instance("S", "terminal", "main", point(0)),),
            connections=(Connection(ConnectionRole.PORT, "d0", "scalar-port", point(0)),),
        )
        child_pages = (*child_pages, scalar_page)
        scene_pages = (*scene_pages, "scalar")
    if no_connect:
        top = replace(
            top,
            instances=tuple(
                replace(instance, pins=(PinOverride("pin", no_connect=True),))
                if instance.reference == "A1"
                else instance
                for instance in top.instances
            ),
        )
    return Schematic(
        "port-members",
        "Port members",
        (top, middle, *child_pages),
        symbols=(block, terminal, port, scalar_port, part),
        root="top",
        scenes=(Scene("top", ("top",)), Scene("middle", ("middle",)), Scene("leaf", scene_pages)),
    )


def partitions(value: Schematic) -> frozenset[frozenset[tuple[tuple[str, ...], str]]]:
    getcontext().clear_flags()
    compiled = compile_connectivity(value)
    if any(getcontext().flags.values()):
        raise AssertionError("Decimal flags changed during connectivity compilation")
    if compiled.flat is None:
        raise AssertionError("Hierarchy did not produce flat connectivity")
    return frozenset(
        frozenset((pin.occurrence, pin.pin) for pin in net.pins) for net in compiled.flat.nets
    )


def literal_partitions(
    *, omit_a1: bool = False
) -> frozenset[frozenset[tuple[tuple[str, ...], str]]]:
    expected: set[frozenset[tuple[tuple[str, ...], str]]] = set()
    for occurrence, prefix in (("X1", "A"), ("X2", "B")):
        for parent_pin, child_pin in ((f"{prefix}1", "a"), (f"{prefix}0", "b")):
            connected = {
                (("top", occurrence, "middle", "Y", "leaf", "R"), child_pin),
                (("top", occurrence, "middle", "Y", "second", "R2"), child_pin),
            }
            if not (omit_a1 and parent_pin == "A1"):
                connected.add((("top", parent_pin), "pin"))
            expected.add(frozenset(connected))
        for page, reference in (("leaf", "R"), ("second", "R2")):
            expected.add(frozenset(((("top", occurrence, "middle", "Y", page, reference), "c"),)))
    return frozenset(expected)


def literal_wrong_port_partitions() -> frozenset[frozenset[tuple[tuple[str, ...], str]]]:
    expected: set[frozenset[tuple[tuple[str, ...], str]]] = set()
    for occurrence, prefix in (("X1", "A"), ("X2", "B")):
        expected.add(frozenset(((("top", f"{prefix}1"), "pin"),)))
        expected.add(frozenset(((("top", f"{prefix}0"), "pin"),)))
        for child_pin in ("a", "b"):
            expected.add(
                frozenset(
                    (
                        (("top", occurrence, "middle", "Y", "leaf", "R"), child_pin),
                        (("top", occurrence, "middle", "Y", "second", "R2"), child_pin),
                    )
                )
            )
        for page, reference in (("leaf", "R"), ("second", "R2")):
            expected.add(frozenset(((("top", occurrence, "middle", "Y", page, reference), "c"),)))
    return frozenset(expected)


def source_bytes(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*.toml"))
    }


def source_digests(directory: Path) -> dict[str, str]:
    return {name: sha256(content).hexdigest() for name, content in source_bytes(directory).items()}


def compile_source(value: Schematic, directory: Path):
    path = write_sources(value, directory)
    before = source_bytes(directory)
    digests = source_digests(directory)
    loaded = load(path).value
    getcontext().clear_flags()
    result = compile_connectivity(loaded)
    if any(getcontext().flags.values()):
        raise AssertionError(
            f"Decimal flags leaked from source load and compilation: {getcontext().flags}"
        )
    if source_digests(directory) != digests:
        raise AssertionError("Public source load or compile modified authored TOML")
    return path, loaded, result, before


class SchematicPortMemberOwnershipTests(unittest.TestCase):
    def test_named_member_projection_is_order_independent_and_fixed_point(self) -> None:
        repository = Path(__file__).resolve().parents[2]
        self.assertTrue(Path(plaineda.__file__).resolve().is_relative_to(repository / "src"))
        expected = literal_partitions()
        cases = (
            schematic(),
            schematic(second_range="D[0..2]", second_page_first=True),
            schematic(second_range="D[0..2]", scene_page_first=True, reverse_connectors=True),
            schematic(second_range="D[0..2]", case_variant=True, reverse_connectors=True),
            schematic(identical_ports=True, second_page_first=True, reverse_connectors=True),
            schematic(second_range="D[0..2]", scalar_member_port="scalar"),
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            canonical_sources: dict[str, bytes] | None = None
            for index, value in enumerate(cases):
                path, loaded, result, raw = compile_source(value, root / f"case-{index}")
                self.assertIsNotNone(result.flat)
                self.assertEqual(partitions(loaded), expected)
                self.assertEqual(result.flat.unbound, ())
                if index == 2:
                    source_files = {
                        item.relative_to(path.parent).as_posix()
                        for item in path.parent.rglob("*")
                        if item.is_file()
                    }
                    self.assertEqual(source_files, set(raw))
                    canonical_path = write_sources(loaded, root / "canonical")
                    canonical_sources = source_bytes(canonical_path.parent)
                    self.assertEqual(canonical_sources, raw)
                    fixed_path = write_sources(load(canonical_path).value, root / "fixed")
                    self.assertEqual(source_bytes(fixed_path.parent), canonical_sources)
                    relocated = root / "relocated"
                    for relative, content in raw.items():
                        destination = relocated / relative
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        destination.write_bytes(content)
                    relocated_path = relocated / path.relative_to(path.parent)
                    retired = root / "original-unavailable"
                    path.parent.rename(retired)
                    relocated_before = source_bytes(relocated)
                    relocated_digests = source_digests(relocated)
                    relocated_value = load(relocated_path).value
                    relocated_result = compile_connectivity(relocated_value)
                    self.assertEqual(partitions(relocated_value), expected)
                    self.assertEqual(relocated_result.flat.unbound, ())
                    self.assertEqual(source_bytes(relocated), relocated_before)
                    self.assertEqual(source_digests(relocated), relocated_digests)
                    relocated_files = {
                        item.relative_to(relocated).as_posix()
                        for item in relocated.rglob("*")
                        if item.is_file()
                    }
                    self.assertEqual(relocated_files, set(relocated_before))
                    self.assertEqual(source_bytes(retired), raw)
            self.assertIsNotNone(canonical_sources)

    def test_scalar_port_on_an_independent_page_joins_only_its_scene_member(self) -> None:
        value = schematic(scalar_member_port="separate")
        expected = set(literal_partitions())
        for occurrence, parent in (("X1", "A0"), ("X2", "B0")):
            group = next(group for group in expected if (("top", parent), "pin") in group)
            expected.remove(group)
            expected.add(
                group | frozenset(((("top", occurrence, "middle", "Y", "scalar", "S"), "pin"),))
            )
        with TemporaryDirectory() as temporary:
            _, loaded, result, _ = compile_source(value, Path(temporary) / "source")
            self.assertEqual(partitions(loaded), frozenset(expected))
            self.assertEqual(result.flat.unbound, ())

    def test_equal_port_members_in_another_scene_remain_separate(self) -> None:
        value = schematic()
        isolated = Page(
            "isolated",
            "Isolated",
            instances=(Instance("T", "terminal", "main", point(0)),),
            connections=(Connection(ConnectionRole.PORT, "D0", "scalar-port", point(0)),),
        )
        value = replace(
            value,
            pages=(*value.pages, isolated),
            scenes=(*value.scenes, Scene("isolated", ("isolated",))),
        )
        with TemporaryDirectory() as temporary:
            _, loaded, result, _ = compile_source(value, Path(temporary) / "source")
            self.assertNotEqual(
                result.port_nets[("leaf", "d0")], result.port_nets[("isolated", "d0")]
            )
            self.assertEqual(partitions(loaded), literal_partitions())

    def test_wrong_port_name_does_not_bind_and_no_connect_stays_excluded(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, _, result, _ = compile_source(
                schematic(second_range="D[2..0]", wrong_port=True), root / "wrong-port"
            )
            self.assertIsNotNone(result.flat)
            self.assertEqual(
                set(result.flat.unbound),
                {
                    (("top", occurrence, "middle", "Y"), name)
                    for occurrence in ("X1", "X2")
                    for name in ("D1", "D0")
                },
            )
            self.assertEqual(
                frozenset(
                    frozenset((pin.occurrence, pin.pin) for pin in net.pins)
                    for net in result.flat.nets
                ),
                literal_wrong_port_partitions(),
            )
            parent_pins = {("top", reference) for reference in ("A1", "A0", "B1", "B0")}
            for net in result.flat.nets:
                has_parent = any(pin.occurrence in parent_pins for pin in net.pins)
                has_child = any("Y" in pin.occurrence for pin in net.pins)
                self.assertFalse(has_parent and has_child)

            _, disconnected, nc_result, _ = compile_source(
                schematic(no_connect=True), root / "no-connect"
            )
            self.assertEqual(partitions(disconnected), literal_partitions(omit_a1=True))
            self.assertTrue(
                any(
                    pin.occurrence == ("top", "A1") and pin.pin == "pin"
                    for pin in nc_result.flat.no_connect
                )
            )

    def test_port_projection_refuses_a_short_between_distinct_members(self) -> None:
        with TemporaryDirectory() as temporary:
            path = write_sources(
                schematic(second_range="D[2..0]", scalar_member_port="collision"),
                Path(temporary) / "collision",
            )
            getcontext().clear_flags()
            with self.assertRaises(PlainEDAError) as error:
                load(path)
            self.assertEqual(error.exception.diagnostic.code, "BUS_MEMBER_COLLISION")
            self.assertFalse(any(getcontext().flags.values()))

    def test_port_does_not_reject_preexisting_alias_contacts_without_bus_entries(self) -> None:
        connector = Symbol(
            "port",
            "Port",
            (Unit("main", (View("normal", pins=(Pin("p", "P", 0, point(0), point(0)),)),)),),
            role=Role.PORT,
        )
        value = Schematic(
            "existing-aliases",
            "Existing aliases",
            (
                Page(
                    "p",
                    "Page",
                    wires=(
                        Wire((point(0), point(100)), bus=True, name="D[1..0]"),
                        Wire((point(60, 10), point(60, 50)), name="D0"),
                        Wire((point(60, 50), point(60, 90)), name="D1"),
                    ),
                    connections=(Connection(ConnectionRole.PORT, "D0", "port", point(60, 10)),),
                ),
            ),
            symbols=(connector,),
        )
        with TemporaryDirectory() as temporary:
            _, _, result, _ = compile_source(value, Path(temporary) / "source")
            self.assertTrue(any({"D0", "D1"} <= set(net.names) for net in result.nets))


if __name__ == "__main__":
    unittest.main()
