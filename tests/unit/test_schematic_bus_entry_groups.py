"""BusEntry validation follows connected conductors rather than wire segmentation."""

import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.schematic.connectivity import compile, split_wires
from plaineda.schematic.engine import load, write_sources
from plaineda.schematic.model import (
    Alias,
    BusEntry,
    Connection,
    ConnectionRole,
    Instance,
    Page,
    Schematic,
    Wire,
    wire_selector,
)
from plaineda.symbol.model import Pin, Role, Symbol, Unit, View


def p(x: int, y: int) -> Point:
    return Point(Decimal(x), Decimal(y))


def scene(*, split_bus: bool = False, lower_case: bool = False) -> Schematic:
    bus = Wire((p(0, 0), p(100, 0)), bus=True, name="D[1..0]")
    buses = (
        (
            replace(bus, points=(p(0, 0), p(40, 0))),
            Wire((p(40, 0), p(100, 0)), bus=True),
        )
        if split_bus
        else (bus,)
    )
    return Schematic(
        "entry",
        "Entry",
        (
            Page(
                "p",
                "Page",
                wires=(
                    *buses,
                    Wire((p(60, 10), p(60, 50)), name="d0" if lower_case else "D0"),
                    Wire((p(60, 50), p(60, 90)), name="D1"),
                ),
                bus_entries=(BusEntry(p(50, 0), p(60, 10)),),
            ),
        ),
    )


def terminal_scene() -> Schematic:
    symbol = Symbol(
        "bus-pin",
        "Bus pin",
        (Unit("main", (View("normal", (Pin("p", "D[1..0]", 0, p(0, 0), p(0, 0), bus=True),)),)),),
    )
    return Schematic(
        "terminals",
        "Terminals",
        (Page(
            "p",
            "Page",
            instances=(Instance("U1", symbol.id, "main", p(0, 0)),),
            wires=(
                Wire((p(0, 0), p(100, 0)), bus=True),
                Wire((p(50, 10), p(70, 10)), name="D0"),
            ),
            bus_entries=(BusEntry(p(50, 0), p(60, 10)),),
        ),),
        symbols=(symbol,),
    )


class BusEntryGroupTests(unittest.TestCase):
    def assert_tap(self, value: Schematic, *, connected: bool) -> None:
        result = compile(value)
        scalar = next(net.id for net in result.nets if ("p", wire_selector(1)) in net.wires)
        self.assertNotEqual(scalar, result.bus_pin_nets[("p", "U1", "p", 0)])
        self.assertEqual(scalar == result.bus_pin_nets[("p", "U1", "p", 1)], connected)

    def test_declared_terminals_contact_segment_interiors(self) -> None:
        value = terminal_scene()
        page = value.pages[0]
        for entries, connected, counts in (
            (page.bus_entries, True, (2, 2)),
            ((BusEntry(p(60, 10), p(50, 0)),), False, (1, 1)),
            ((), False, (1, 1)),
        ):
            with self.subTest(entries=entries):
                candidate = replace(page, bus_entries=entries)
                self.assert_tap(replace(value, pages=(candidate,)), connected=connected)
                segments = split_wires(candidate, value.symbols)
                self.assertEqual(
                    (sum(w.bus for w in segments), sum(not w.bus for w in segments)), counts
                )
                self.assertEqual(candidate.bus_entries, entries)

    def test_each_terminal_splits_only_its_conductor_class(self) -> None:
        value = terminal_scene()
        page = value.pages[0]
        wires = (page.wires[0], replace(page.wires[1], points=(p(50, -10), p(50, 10))))
        for entry, counts in (
            (BusEntry(p(50, 0), p(60, 20)), (2, 1)),
            (BusEntry(p(60, 20), p(50, 0)), (1, 2)),
        ):
            with self.subTest(entry=entry):
                candidate = replace(page, wires=wires, bus_entries=(entry,))
                self.assert_tap(replace(value, pages=(candidate,)), connected=False)
                segments = split_wires(candidate, value.symbols)
                self.assertEqual(
                    (sum(w.bus for w in segments), sum(not w.bus for w in segments)), counts
                )

    def test_scalar_crossings_at_bus_terminal_survive_splitting(self) -> None:
        value = terminal_scene()
        page = value.pages[0]
        page = replace(page, wires=(*page.wires,
            Wire((p(40, 0), p(60, 0)), name="CTRL"),
            Wire((p(50, -5), p(50, 5)), name="EN"),
        ))
        segments = split_wires(page, value.symbols)
        self.assertEqual(len(segments), 6)
        for wires in (page.wires, segments):
            result = compile(replace(value, pages=(replace(page, wires=wires),)))
            nets = [next(net.id for net in result.nets if name in net.names)
                    for name in ("CTRL", "EN", "D0")]
            self.assertEqual(len(set(nets)), 3)
            self.assertEqual(nets[2], result.bus_pin_nets[("p", "U1", "p", 1)])

    def test_crossing_scalar_members_are_ambiguous_at_entry(self) -> None:
        value = terminal_scene()
        page = value.pages[0]
        crossing = Wire((p(60, 5), p(60, 15)), name="D1")
        for scalars in ((page.wires[1], crossing), (crossing, page.wires[1])):
            candidate = replace(page, wires=(page.wires[0], *scalars))
            without = compile(replace(value, pages=(replace(candidate, bus_entries=()),)))
            scalar_nets = [next(net.id for net in without.nets if name in net.names)
                           for name in ("D0", "D1")]
            self.assertNotEqual(*scalar_nets)
            with self.assertRaises(PlainEDAError) as caught:
                compile(replace(value, pages=(candidate,)))
            self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")
            self.assertEqual(caught.exception.diagnostic.location, "p/bus_entries[0]")

    def test_equal_member_indices_on_distinct_bus_roots_are_ambiguous(self) -> None:
        buses = (
            Wire((p(0, 0), p(100, 0)), bus=True, name="D[0..1]"),
            Wire((p(50, -20), p(50, 20)), bus=True, name="D[0..2]"),
        )
        scalar = Wire((p(50, 10), p(70, 10)), name="D0")
        for ordered_buses in (buses, tuple(reversed(buses))):
            with self.subTest(buses=ordered_buses):
                page = Page("p", "Page", wires=(*ordered_buses, scalar))
                value = Schematic("entry", "Entry", (page,))
                compile(value)
                page = replace(page, bus_entries=(BusEntry(p(50, 0), p(60, 10)),))
                with self.assertRaises(PlainEDAError) as caught:
                    compile(replace(value, pages=(page,)))
                self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")
                self.assertEqual(caught.exception.diagnostic.location, "p/bus_entries[0]")

    def test_named_bus_members_join_by_page_name_without_entry(self) -> None:
        value = terminal_scene()
        page = value.pages[0]
        page = replace(page, bus_entries=(), wires=(
            replace(page.wires[0], name="D[1..0]"), page.wires[1]
        ))
        self.assert_tap(replace(value, pages=(page,)), connected=True)

    def test_incomplete_entry_remains_authored_source(self) -> None:
        value = terminal_scene()
        page = replace(value.pages[0], wires=value.pages[0].wires[:1])
        value = replace(value, pages=(page,))
        self.assertEqual(len(split_wires(page, value.symbols)), 2)
        with TemporaryDirectory() as directory:
            source = write_sources(value, Path(directory) / "source")
            observed = load(source).value
        self.assertEqual(observed.pages[0].bus_entries, page.bus_entries)

    def test_connected_scalar_names_cannot_select_multiple_members(self) -> None:
        for split_bus in (False, True):
            for lower_case in (False, True):
                with self.subTest(split_bus=split_bus, lower_case=lower_case):
                    value = scene(split_bus=split_bus, lower_case=lower_case)
                    with self.assertRaises(PlainEDAError) as caught:
                        compile(value)
                    self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")
                    self.assertEqual(caught.exception.diagnostic.location, "p/bus_entries[0]")

    def test_case_variants_of_one_member_are_not_ambiguous(self) -> None:
        value = scene(split_bus=True)
        page = value.pages[0]
        wires = (*page.wires[:-1], replace(page.wires[-1], name="d0"))
        value = replace(value, pages=(replace(page, wires=wires),))
        result = compile(value)
        self.assertEqual(len(result.bus_wire_nets), 4)
        bus = next(net for net in result.nets if net.bus_members)
        self.assertEqual(bus.bus_members, ("D1", "D0"))

    def test_disconnected_scalar_alias_does_not_contaminate_entry(self) -> None:
        value = scene(split_bus=True)
        page = value.pages[0]
        wires = (*page.wires[:-1], replace(page.wires[-1], points=(p(200, 50), p(200, 90))))
        value = replace(value, pages=(replace(page, wires=wires),))
        result = compile(value)
        scalar = next(net for net in result.nets if ("p", wire_selector(2)) in net.wires)
        self.assertIn("D0", scalar.names)
        self.assertNotIn("D1", scalar.names)

    def test_one_wire_aliases_remain_refused(self) -> None:
        value = scene()
        page = value.pages[0]
        wires = (page.wires[0], replace(page.wires[1], aliases=(Alias("D1", p(60, 50)),)))
        with self.assertRaises(PlainEDAError) as caught:
            compile(replace(value, pages=(replace(page, wires=wires),)))
        self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")

    def test_validation_is_scoped_to_explicit_bus_entries(self) -> None:
        value = scene()
        page = value.pages[0]
        result = compile(replace(value, pages=(replace(page, bus_entries=()),)))
        self.assertTrue(any({"D0", "D1"} <= set(net.names) for net in result.nets))

    def test_ordered_bus_aliases_select_one_electrical_member(self) -> None:
        value = scene()
        page = value.pages[0]
        bus = replace(page.wires[0], aliases=(Alias("Q[1..0]", p(0, 0)),))
        scalar = replace(page.wires[1], aliases=(Alias("Q0", p(60, 50)),))
        compile(replace(value, pages=(replace(page, wires=(bus, scalar)),)))
        scalar = replace(scalar, aliases=(Alias("Q1", p(60, 50)),))
        with self.assertRaises(PlainEDAError) as caught:
            compile(replace(value, pages=(replace(page, wires=(bus, scalar)),)))
        self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")

    def test_typed_cross_page_connections_contribute_effective_scalar_names(self) -> None:
        for role, symbol_role in (
            (ConnectionRole.PORT, Role.PORT),
            (ConnectionRole.OFFPAGE, Role.OFFPAGE),
        ):
            with self.subTest(role=role):
                connector = Symbol(
                    "connector",
                    "Connector",
                    (Unit("main", (View("normal", (Pin("p", "p", 0, p(0, 0), p(0, 0)),)),)),),
                    role=symbol_role,
                )
                value = scene()
                page = value.pages[0]
                connection = Connection(role, "LINK", "connector", p(60, 50))
                first = replace(page, wires=page.wires[:-1], connections=(connection,))
                second = Page(
                    "other",
                    "Other",
                    wires=(page.wires[-1],),
                    connections=(connection,),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    compile(replace(value, pages=(first, second), symbols=(connector,)))
                self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")
                self.assertEqual(caught.exception.diagnostic.location, "p/bus_entries[0]")

    def test_crossing_requires_junction_before_names_contribute(self) -> None:
        value = scene()
        page = value.pages[0]
        crossing = replace(page.wires[-1], points=(p(40, 30), p(80, 30)))
        value = replace(value, pages=(replace(page, wires=(*page.wires[:-1], crossing)),))
        compile(value)
        crossing = replace(crossing, junctions=(p(60, 30),))
        with self.assertRaises(PlainEDAError) as caught:
            compile(replace(value, pages=(replace(page, wires=(*page.wires[:-1], crossing)),)))
        self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")

    def test_ambiguous_source_is_refused_after_roundtrip(self) -> None:
        with TemporaryDirectory() as directory:
            source = write_sources(scene(), Path(directory) / "source")
            with self.assertRaises(PlainEDAError) as caught:
                load(source)
            self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")

    def test_valid_connected_sources_relocate_and_rewrite_identically(self) -> None:
        value = scene(split_bus=True)
        page = value.pages[0]
        value = replace(value, pages=(replace(page, wires=page.wires[:-1]),))
        with TemporaryDirectory() as directory:
            first = write_sources(value, Path(directory) / "first")
            observed = load(first).value
            second = write_sources(observed, Path(directory) / "second")
            self.assertEqual(compile(value), compile(observed))
            self.assertEqual(
                {p.relative_to(first.parent): p.read_bytes() for p in first.parent.rglob("*.toml")},
                {
                    p.relative_to(second.parent): p.read_bytes()
                    for p in second.parent.rglob("*.toml")
                },
            )
