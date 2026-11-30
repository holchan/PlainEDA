"""Authored bus alias priority and scalar ownership through public interfaces."""

from __future__ import annotations

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal, getcontext
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda import application, cli
from plaineda.board import model as bm
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.resolution import Resolver
from plaineda.schematic.connectivity import compile
from plaineda.schematic.engine import load, write_sources
from plaineda.schematic.model import (
    Alias,
    BusEntry,
    Connection,
    ConnectionRole,
    Instance,
    OccurrenceOverride,
    Page,
    Scene,
    Schematic,
    Wire,
    wire_selector,
)
from plaineda.symbol.model import PhysicalMapping, Pin, Role, Symbol, Unit, View
from tests.fixtures.board_component import component_board
from tests.unit.test_project_cross_domain import write_project


def p(x: int, y: int) -> Point:
    return Point(Decimal(x), Decimal(y))


def authored(aliases: tuple[str, ...] = ("D[1..0]", "D[0..1]")) -> Schematic:
    part = Symbol(
        "part",
        "Part",
        (
            Unit(
                "main",
                (
                    View(
                        "normal",
                        pins=(
                            Pin("a", "A", 0, p(0, 0), p(0, 0)),
                            Pin("b", "B", 1, p(20, 0), p(20, 0)),
                        ),
                    ),
                ),
            ),
        ),
        mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
        footprint="R0402",
    )
    return Schematic(
        "aliases",
        "Aliases",
        (
            Page(
                "leaf",
                "Leaf",
                instances=(Instance("R1", "part", "main", p(0, 20)),),
                wires=(
                    Wire(
                        (p(-10, 0), p(30, 0)),
                        bus=True,
                        aliases=tuple(Alias(name, p(-10, -10)) for name in aliases),
                    ),
                    Wire((p(0, 10), p(0, 20)), name="D1"),
                    Wire((p(20, 10), p(20, 20)), name="D0"),
                ),
                bus_entries=(BusEntry(p(-5, 0), p(0, 10)), BusEntry(p(15, 0), p(20, 10))),
            ),
        ),
        symbols=(part,),
    )


def repeated() -> Schematic:
    value = authored(("D[1..0]", "Q[0..1]"))
    block = Symbol("block", "Block", (Unit("main", (View("normal"),)),))
    top = Page(
        "top",
        "Top",
        instances=tuple(
            Instance(key, "block", "main", p(index * 100, 0), primitive=False, contents="middle")
            for index, key in enumerate(("X1", "X2"))
        ),
    )
    middle = Page(
        "middle",
        "Middle",
        instances=(Instance("Y", "block", "main", p(0, 0), primitive=False, contents="leaf"),),
    )
    return replace(
        value,
        pages=(top, middle, *value.pages),
        symbols=(*value.symbols, block),
        root="top",
        scenes=(Scene("top", ("top",)), Scene("middle", ("middle",)), Scene("leaf", ("leaf",))),
        occurrence_overrides=(
            OccurrenceOverride(("top", "X1", "middle", "Y", "leaf", "R1"), reference="R1"),
            OccurrenceOverride(("top", "X2", "middle", "Y", "leaf", "R1"), reference="R2"),
        ),
    )


def page_local_bus() -> Schematic:
    part = Symbol(
        "test-point",
        "Test point with unused contact",
        (
            Unit(
                "main",
                (
                    View(
                        "normal",
                        pins=(
                            Pin("contact", "CONTACT", 0, p(0, 0), p(0, 0)),
                            Pin("unused", "UNUSED", 1, p(0, 80), p(0, 80)),
                        ),
                    ),
                ),
            ),
        ),
        mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
        footprint="R0402",
    )
    port = Symbol(
        "link-port",
        "Link port",
        (
            Unit(
                "main",
                (View("normal", pins=(Pin("bus", "LINK[1..0]", 0, p(0, 0), p(0, 0), bus=True),)),),
            ),
        ),
        role=Role.PORT,
    )
    connection = Connection(ConnectionRole.PORT, "LINK[1..0]", port.id, p(0, 0))
    return Schematic(
        "page-local-bus",
        "Page-local bus",
        (
            Page(
                "A",
                "A",
                instances=(Instance("TP1", part.id, "main", p(0, 20)),),
                wires=(
                    Wire((p(0, 0), p(40, 0)), name="SENSE[1..0]", bus=True),
                    Wire((p(0, 20), p(30, 20)), name="SENSE0"),
                ),
                connections=(connection,),
            ),
            Page(
                "B",
                "B",
                instances=(
                    Instance("TP2", part.id, "main", p(0, 20)),
                    Instance("TP3", part.id, "main", p(0, 40)),
                ),
                wires=(
                    Wire((p(0, 0), p(40, 0)), bus=True),
                    Wire(
                        (p(0, 20), p(30, 20)), name="SENSE0", aliases=(Alias("MONITOR", p(0, 20)),)
                    ),
                    Wire((p(0, 40), p(30, 40)), name="LINK0"),
                ),
                connections=(connection,),
            ),
        ),
        symbols=(part, port),
    )


class PageLocalBusTests(unittest.TestCase):
    def test_public_page_local_partition_and_project_controls(self):
        value = page_local_bus()
        a, b = value.pages
        cases = (
            ("initial", value, False),
            ("reversed-pages", replace(value, pages=(b, a)), False),
            (
                "A-alias-range",
                replace(
                    value,
                    pages=(
                        replace(
                            a,
                            wires=(
                                replace(
                                    a.wires[0], name="", aliases=(Alias("SENSE[1..0]", p(0, -10)),)
                                ),
                                *a.wires[1:],
                            ),
                        ),
                        b,
                    ),
                ),
                False,
            ),
            (
                "B-casefold-alias",
                replace(
                    value,
                    pages=(
                        a,
                        replace(
                            b,
                            wires=(
                                replace(b.wires[0], aliases=(Alias("sense[1..0]", p(0, -10)),)),
                                *b.wires[1:],
                            ),
                        ),
                    ),
                ),
                True,
            ),
            (
                "explicit-entry",
                replace(value, pages=(a, replace(b, bus_entries=(BusEntry(p(10, 0), p(10, 20)),)))),
                True,
            ),
            (
                "one-unit-entry-miss",
                replace(value, pages=(a, replace(b, bus_entries=(BusEntry(p(10, 0), p(10, 19)),)))),
                False,
            ),
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base = component_board(root / "fixture", count=3)
            base = replace(
                base,
                placement=replace(
                    base.placement,
                    components=tuple(
                        replace(component, refdes=f"TP{index}")
                        for index, component in enumerate(base.placement.components, 1)
                    ),
                ),
            )
            for label, candidate, joined in cases:
                with self.subTest(case=label):
                    source = write_sources(candidate, root / label / "written")
                    reopened = load(source).value
                    result = compile(reopened)
                    self.assertIsNotNone(result.flat)
                    contact_nets = {
                        frozenset(f"{pin.instance}.{pin.number}" for pin in net.pins): net.names
                        for net in result.flat.nets
                        if net.names
                    }
                    self.assertEqual(
                        set(contact_nets),
                        (
                            {frozenset(("TP1.1", "TP2.1", "TP3.1"))}
                            if joined
                            else {frozenset(("TP1.1", "TP3.1")), frozenset(("TP2.1",))}
                        ),
                    )
                    for names in contact_nets.values():
                        self.assertIn("SENSE0", names)
                    self.assertNotEqual(
                        result.port_nets[(reopened.root, "link0")],
                        result.port_nets[(reopened.root, "link1")],
                    )
                    for page in ("A", "B"):
                        for index, member in enumerate(("link1", "link0")):
                            self.assertEqual(
                                result.bus_wire_nets[(page, wire_selector(0), index)],
                                result.port_nets[(reopened.root, member)],
                            )
                    for board_joined in (False, True):
                        nets = (
                            (bm.Net("LINK0", ("TP1.1", "TP2.1", "TP3.1")),)
                            if board_joined
                            else (
                                bm.Net("LINK0", ("TP1.1", "TP3.1")),
                                bm.Net("MONITOR", ("TP2.1",)),
                            )
                        )
                        project = write_project(
                            root / label / str(board_joined),
                            reopened,
                            replace(base, logical=bm.BoardLogical(nets)),
                        )
                        output = StringIO()
                        with redirect_stdout(output), redirect_stderr(StringIO()):
                            status = cli.main(["--json", "validate", str(project), "--portable"])
                        response = json.loads(output.getvalue())
                        with self.subTest(board_joined=board_joined):
                            if board_joined == joined:
                                self.assertEqual(status, 0, response)
                                self.assertTrue(response["valid"])
                                self.assertEqual(response["components"], 3)
                                self.assertEqual(response["nets"], 1 if joined else 2)
                            else:
                                self.assertEqual(status, 1, response)
                                self.assertEqual(response["error"], "PROJECT_CONNECTIVITY_MISMATCH")

    def test_connector_and_global_pin_expressions_keep_their_page(self):
        value = page_local_bus()
        a, b = value.pages
        unnamed = replace(a, wires=(replace(a.wires[0], name=""), *a.wires[1:]))
        for owner in ("connector", "global-pin", "ordinary-pin"):
            with self.subTest(owner=owner), TemporaryDirectory() as directory:
                candidate = replace(value, pages=(unnamed, b))
                if owner == "connector":
                    page = replace(
                        unnamed,
                        connections=(
                            *a.connections,
                            Connection(
                                ConnectionRole.PORT,
                                "SENSE[1..0]",
                                "link-port",
                                p(0, 0),
                            ),
                        ),
                    )
                else:
                    bus_part = Symbol(
                        "bus-part",
                        "Bus part",
                        (
                            Unit(
                                "main",
                                (
                                    View(
                                        "normal",
                                        pins=(
                                            Pin(
                                                "bus",
                                                "SENSE[1..0]",
                                                0,
                                                p(0, 0),
                                                p(0, 0),
                                                bus=True,
                                                global_=owner == "global-pin",
                                            ),
                                        ),
                                    ),
                                ),
                            ),
                        ),
                    )
                    candidate = replace(candidate, symbols=(*value.symbols, bus_part))
                    page = replace(
                        unnamed,
                        instances=(
                            *a.instances,
                            Instance("BUS", bus_part.id, "main", p(0, 0)),
                        ),
                    )
                candidate = replace(candidate, pages=(page, b))
                reopened = load(write_sources(candidate, Path(directory) / "source")).value
                result = compile(reopened)
                self.assertIsNotNone(result.flat)
                contacts = {
                    frozenset(pin.instance for pin in net.pins if pin.number == "1")
                    for net in result.flat.nets
                    if any(pin.number == "1" for pin in net.pins)
                }
                self.assertEqual(
                    contacts,
                    (
                        {frozenset(("TP1",)), frozenset(("TP2",)), frozenset(("TP3",))}
                        if owner == "ordinary-pin"
                        else {frozenset(("TP1", "TP3")), frozenset(("TP2",))}
                    ),
                )
                if owner != "connector":
                    for index, member in enumerate(("link1", "link0")):
                        self.assertEqual(
                            result.bus_pin_nets[("A", "BUS", "bus", index)],
                            result.port_nets[(reopened.root, member)],
                        )


class BusAliasOrderTests(unittest.TestCase):
    def test_partial_primary_retains_composite_bus_extent_order(self):
        for aliases, expected in (
            (("A[0..1]", "A[0..2]"), ("A0", "A1", "A2")),
            (("A[0..1]", "A[3..5]"), ("A3", "A4", "A5", "A0", "A1")),
            (("A[0..2]", "A[1..3]"), ("A0", "A1", "A2", "A3")),
            (
                ("A[0..1]", "B[2..3]", "B[0..7]"),
                ("A0", "A1", "B2", "B3", "B4", "B5", "B6", "B7"),
            ),
        ):
            with self.subTest(aliases=aliases):
                value = authored(aliases)
                page = replace(value.pages[0], wires=(value.pages[0].wires[0],), bus_entries=())
                result = compile(replace(value, pages=(page,)))
                self.assertEqual(
                    next(net.bus_members for net in result.nets if net.bus_members), expected
                )

    def test_first_alias_controls_unnamed_bus_order(self):
        for aliases, expected in (
            (("D[1..0]", "D[0..1]"), ("D1", "D0")),
            (("D[0..1]", "D[1..0]"), ("D0", "D1")),
        ):
            with self.subTest(aliases=aliases):
                result = compile(authored(aliases))
                bus = next(net for net in result.nets if net.bus_members)
                self.assertEqual(bus.bus_members, expected)
                by_id = {net.id: net for net in result.nets}
                self.assertEqual(
                    tuple(
                        by_id[result.bus_wire_nets[("leaf", wire_selector(0), index)]].names
                        for index in range(2)
                    ),
                    tuple((name,) for name in expected),
                )

    def test_explicit_wire_name_precedes_aliases(self):
        value = authored(("D[0..1]",))
        page = value.pages[0]
        page = replace(page, wires=(replace(page.wires[0], name="D[1..0]"), *page.wires[1:]))
        self.assertEqual(
            next(
                net.bus_members
                for net in compile(replace(value, pages=(page,))).nets
                if net.bus_members
            ),
            ("D1", "D0"),
        )

    def test_opposite_alias_bases_have_literal_scalar_memberships(self):
        result = compile(authored(("D[1..0]", "Q[0..1]")))
        self.assertIsNotNone(result.flat)
        self.assertEqual(
            {
                (net.names, tuple((pin.pin, pin.number) for pin in net.pins))
                for net in result.flat.nets
            },
            {(("D1", "Q0"), (("a", "1"),)), (("D0", "Q1"), (("b", "2"),))},
        )

    def test_connected_opposite_wire_ranges_keep_each_wire_order(self):
        value = authored(("D[1..0]",))
        page = value.pages[0]
        other = Wire((p(30, 0), p(50, 0)), bus=True, name="D[0..1]")
        result = compile(replace(value, pages=(replace(page, wires=(*page.wires, other)),)))
        by_id = {net.id: net.names for net in result.nets}
        self.assertEqual(
            next(net.bus_members for net in result.nets if net.bus_members), ("D1", "D0")
        )
        self.assertEqual(
            tuple(
                by_id[result.bus_wire_nets[("leaf", wire_selector(3), index)]] for index in range(2)
            ),
            (("D0",), ("D1",)),
        )

    def test_first_connected_alias_sets_group_order_across_opposite_ranges(self):
        value = authored(("Q[0..1]",))
        page = value.pages[0]
        other = Wire((p(30, 0), p(50, 0)), bus=True, name="D[1..0]")
        result = compile(replace(value, pages=(replace(page, wires=(*page.wires, other)),)))
        self.assertEqual(
            next(net.bus_members for net in result.nets if net.bus_members), ("Q0", "Q1")
        )
        by_id = {net.id: net.names for net in result.nets}
        self.assertEqual(
            tuple(
                by_id[result.bus_wire_nets[("leaf", wire_selector(0), index)]] for index in range(2)
            ),
            (("D1", "Q0"), ("D0", "Q1")),
        )
        self.assertEqual(
            tuple(
                by_id[result.bus_wire_nets[("leaf", wire_selector(3), index)]] for index in range(2)
            ),
            (("D1", "Q0"), ("D0", "Q1")),
        )

    def test_repeated_nested_pages_keep_scalar_groups_separate(self):
        result = compile(repeated())
        self.assertIsNotNone(result.flat)
        self.assertEqual(
            {
                (net.names, tuple((pin.occurrence, pin.pin, pin.number) for pin in net.pins))
                for net in result.flat.nets
            },
            {
                (("D1", "Q0"), ((("top", "X1", "middle", "Y", "leaf", "R1"), "a", "1"),)),
                (("D0", "Q1"), ((("top", "X1", "middle", "Y", "leaf", "R1"), "b", "2"),)),
                (("D1", "Q0"), ((("top", "X2", "middle", "Y", "leaf", "R1"), "a", "1"),)),
                (("D0", "Q1"), ((("top", "X2", "middle", "Y", "leaf", "R1"), "b", "2"),)),
            },
        )

    def test_scalar_alias_ambiguity_still_refuses(self):
        value = authored(("D[1..0]", "Q[0..1]"))
        page = value.pages[0]
        for alias, refused in (("Q0", False), ("Q1", True)):
            scalar = replace(page.wires[1], aliases=(Alias(alias, p(0, 30)),))
            candidate = replace(
                value, pages=(replace(page, wires=(page.wires[0], scalar, page.wires[2])),)
            )
            with self.subTest(alias=alias):
                if refused:
                    with self.assertRaises(PlainEDAError) as caught:
                        compile(candidate)
                    self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")
                else:
                    compile(candidate)

    def test_source_relocation_preserves_order_bytes_and_decimal_flags(self):
        value = authored()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = write_sources(value, root / "first")
            before = {
                p.relative_to(first.parent): p.read_bytes() for p in first.parent.rglob("*.toml")
            }
            getcontext().clear_flags()
            observed = load(first).value
            compiled = compile(observed)
            self.assertFalse(any(getcontext().flags.values()))
            self.assertEqual(observed.pages[0].wires[0].aliases, value.pages[0].wires[0].aliases)
            self.assertEqual(
                next(net.bus_members for net in compiled.nets if net.bus_members), ("D1", "D0")
            )
            second = write_sources(observed, root / "second")
            self.assertEqual(
                before,
                {
                    p.relative_to(second.parent): p.read_bytes()
                    for p in second.parent.rglob("*.toml")
                },
            )
            self.assertEqual(
                before,
                {p.relative_to(first.parent): p.read_bytes() for p in first.parent.rglob("*.toml")},
            )

    def test_project_accepts_literal_alias_members_and_refuses_reversed_pins(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base = component_board(root / "fixture")
            for label, nets, valid in (
                ("correct", (bm.Net("Q0", ("R1.1",)), bm.Net("Q1", ("R1.2",))), True),
                ("wrong", (bm.Net("Q0", ("R1.2",)), bm.Net("Q1", ("R1.1",))), False),
            ):
                project = write_project(
                    root / label,
                    authored(("D[1..0]", "Q[0..1]")),
                    replace(base, logical=bm.BoardLogical(nets)),
                )
                with self.subTest(label=label):
                    if valid:
                        self.assertTrue(
                            application.validate_project(
                                project, application.Context(Resolver(()))
                            ).require("valid")
                        )
                    else:
                        with self.assertRaises(PlainEDAError) as caught:
                            application.validate_project(project, application.Context(Resolver(())))
                        self.assertEqual(
                            caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                        )
