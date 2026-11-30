"""Project compares numbered package terminals without discarding logical terminals."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda import application, cli
from plaineda.board import model as bm
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.core.resolution import Resolver
from plaineda.footprint.contacts import Pin as FootprintPin
from plaineda.schematic import connectivity, engine, hierarchy
from plaineda.schematic.model import (
    Instance,
    OccurrenceOverride,
    Page,
    PinOverride,
    Schematic,
    TerminalOccurrenceOverride,
    Wire,
)
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.fixtures.board_connections import connected_component_board
from tests.support import temporary_directory
from tests.unit.test_project_cross_domain import write_project


def _schematic(owner="mapping", state="unconnected", private=False, number=""):
    def point(x, y=0):
        return Point(D(x), D(y))

    extra = Pin(
        "extra",
        "AUX",
        2,
        point(30, 20),
        point(30, 20),
        global_=state in {"global", "global_nc"},
        visible=state not in {"global", "global_nc"},
        no_connect=state in {"nc", "global_nc"},
    )
    pins = (
        Pin("a", "A", 0, point(0), point(0)),
        Pin("b", "B", 1, point(10), point(10)),
        extra,
    )
    numbers = ((0, "1"), (1, "2"))
    if owner != "missing":
        numbers += ((2, number if owner == "mapping" else "3"),)
    selected = PhysicalMapping(
        "main", numbers, designator="E", excluded=(2,) if owner == "excluded" else ()
    )
    symbol = Symbol(
        "part",
        "Part",
        (
            Unit(
                "main",
                (
                    View("normal", pins=(Pin("decoy", "DECOY", 7, point(0), point(0)),)),
                    View("convert", pins=pins),
                ),
            ),
        ),
        mappings=(
            PhysicalMapping("main", ((0, "7"), (1, "8"), (2, "9")), designator="D"),
            replace(selected, numbers=(*selected.numbers, (7, "99"))),
        ),
        footprint="R0402",
    )
    instance = Instance(
        "R1",
        "part",
        "main",
        point(0),
        view="convert",
        device="E",
        pins=(PinOverride("extra", number=number),) if owner == "instance" else (),
    )
    wires = (
        Wire((point(0), point(-10)), name="NET_A"),
        Wire((point(10), point(20)), name="NET_B"),
    )
    if state == "connected":
        wires += (Wire((point(30, 20), point(-10, 20), point(-10))),)
    return Schematic(
        "unnumbered",
        "Unnumbered terminal",
        (
            Page(
                "main",
                "Main",
                instances=(instance,),
                wires=wires,
                symbols=(symbol,) if private else (),
            ),
        ),
        symbols=() if private else (symbol,),
        occurrence_overrides=(
            OccurrenceOverride(
                ("main", "R1.E"), pins=(TerminalOccurrenceOverride("extra", number=number),)
            ),
        )
        if owner == "occurrence"
        else (),
    )


def _validate(path):
    return application.validate_project(path, application.Context(Resolver(())), portable=True)


class ProjectUnnumberedTests(unittest.TestCase):
    def test_extra_empty_terminal_preserves_logical_facts_and_two_numbered_nets(self):
        with temporary_directory() as root:
            board = connected_component_board(root / "fixture")
            self.assertEqual(
                {
                    pin.number
                    for pin in FootprintPin.read_all(board.footprints[0].footprint.section("pins"))
                    if pin.kind == "NUMBERED"
                },
                {"1", "2"},
            )
            self.assertEqual(
                {net.name: set(net.pins) for net in board.logical.nets},
                {"NET_A": {"R1.1"}, "NET_B": {"R1.2"}},
            )
            for owner in ("mapping", "instance", "occurrence"):
                for state in ("unconnected", "connected", "global", "nc", "global_nc"):
                    for private in (False, True):
                        with self.subTest(owner=owner, state=state, private=private):
                            schematic = _schematic(owner, state, private)
                            path = write_project(
                                root / f"{owner}-{state}-{private}", schematic, board
                            )
                            before = {p: p.read_bytes() for p in path.parent.rglob("*.toml")}
                            loaded = engine.load(path.parent / "schematic/design.toml").value
                            self.assertEqual(loaded, schematic)
                            flat = hierarchy.resolve(loaded, connectivity.compile(loaded))
                            self.assertEqual(
                                {p.pin: p.number for n in flat.nets for p in n.pins},
                                {"a": "1", "b": "2"}
                                if state == "nc"
                                else {"a": "1", "b": "2", "extra": ""},
                            )
                            self.assertEqual(
                                {n.names[0]: {p.pin for p in n.pins} for n in flat.nets if n.names},
                                {
                                    "NET_A": {"a", "extra"} if state == "connected" else {"a"},
                                    "NET_B": {"b"},
                                    **(
                                        {"AUX": {"extra"}}
                                        if state in {"global", "global_nc"}
                                        else {}
                                    ),
                                },
                            )
                            self.assertEqual(
                                {p.pin: p.number for p in flat.no_connect},
                                {"extra": ""} if state in {"nc", "global_nc"} else {},
                            )
                            self.assertEqual(
                                {
                                    n.names[0]: {f"R1.{p.number}" for p in n.pins if p.number}
                                    for n in flat.nets
                                    if n.names
                                },
                                {
                                    "NET_A": {"R1.1"},
                                    "NET_B": {"R1.2"},
                                    **({"AUX": set()} if state in {"global", "global_nc"} else {}),
                                },
                            )
                            report = _validate(path)
                            self.assertEqual(
                                (
                                    report.require("valid"),
                                    report.require("components"),
                                    report.require("nets"),
                                ),
                                (True, 1, 2),
                            )
                            self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_missing_mapping_still_refuses_but_excluded_terminal_is_absent(self):
        with temporary_directory() as root:
            board = connected_component_board(root / "fixture")
            for state in ("unconnected", "connected", "global", "nc", "global_nc"):
                with self.subTest(state=state):
                    missing = write_project(
                        root / f"missing-{state}", _schematic("missing", state), board
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        _validate(missing)
                    self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")
                    self.assertIn(
                        "unmapped non-excluded logical terminals",
                        caught.exception.diagnostic.message,
                    )
                    excluded = write_project(
                        root / f"excluded-{state}", _schematic("excluded", state), board
                    )
                    self.assertTrue(_validate(excluded).require("valid"))

    def test_sparse_overrides_distinguish_empty_from_inheritance_and_exclusion(self):
        with temporary_directory() as root:
            board = connected_component_board(root / "fixture")
            for owner in ("instance", "occurrence"):
                for excluded in (False, True):
                    with self.subTest(owner=owner, excluded=excluded):
                        base = _schematic(owner)
                        symbol = base.symbols[0]
                        mapping = symbol.mappings[1]
                        mapping = replace(
                            mapping,
                            numbers=tuple((p, n) for p, n in mapping.numbers if p != 2),
                            excluded=(2,) if excluded else (),
                        )
                        base = replace(
                            base,
                            symbols=(
                                replace(
                                    symbol,
                                    mappings=(
                                        symbol.mappings[0],
                                        mapping,
                                    ),
                                ),
                            ),
                        )
                        path = write_project(root / f"{owner}-{excluded}", base, board)
                        self.assertTrue(_validate(path).require("valid"))
            base = _schematic()
            instance = replace(
                base.pages[0].instances[0], pins=(PinOverride("extra", number=None),)
            )
            inherited = replace(
                base,
                pages=(replace(base.pages[0], instances=(instance,)),),
                occurrence_overrides=(
                    OccurrenceOverride(
                        ("main", "R1.E"), pins=(TerminalOccurrenceOverride("extra", number=None),)
                    ),
                ),
            )
            path = write_project(root / "inherit-empty", inherited, board)
            self.assertTrue(_validate(path).require("valid"))

    def test_empty_terminal_cannot_mask_numbered_inventory_or_net_errors(self):
        with temporary_directory() as root:
            board = connected_component_board(root / "fixture")
            for owner in ("mapping", "instance", "occurrence"):
                with self.subTest(owner=owner):
                    numbered = write_project(
                        root / f"numbered-{owner}", _schematic(owner, number="3"), board
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        _validate(numbered)
                    self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")
                    wrong = replace(
                        board,
                        logical=bm.BoardLogical(
                            (
                                bm.Net("NET_A", ("R1.2",)),
                                bm.Net("NET_B", ("R1.1",)),
                            )
                        ),
                    )
                    path = write_project(
                        root / f"swapped-{owner}", _schematic(owner, "connected"), wrong
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        _validate(path)
                    self.assertEqual(
                        caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                    )

    def test_bus_member_empty_override_keeps_other_numbered_members(self):
        with temporary_directory() as root:
            base = _schematic()
            point = Point(D(0), D(0))
            symbol = replace(
                base.symbols[0],
                units=(
                    Unit(
                        "main",
                        (View("normal", pins=(Pin("bus", "D[2..0]", 0, point, point, bus=True),)),),
                    ),
                ),
                mappings=(PhysicalMapping("main", ((0, "9"),)),),
            )
            base = replace(
                base,
                symbols=(symbol,),
                pages=(
                    Page(
                        "main",
                        "Main",
                        instances=(Instance("R1", "part", "main", point),),
                        wires=(Wire((point, Point(D(10), D(0))), bus=True, name="D[2..0]"),),
                    ),
                ),
                occurrence_overrides=(
                    OccurrenceOverride(
                        ("main", "R1"),
                        pins=(
                            TerminalOccurrenceOverride("bus", number=""),
                            TerminalOccurrenceOverride("bus", member=0, number="1"),
                            TerminalOccurrenceOverride("bus", member=1, number="2"),
                            TerminalOccurrenceOverride("bus", member=2, name="AUX"),
                        ),
                    ),
                ),
            )
            board = replace(
                connected_component_board(root / "fixture"),
                logical=bm.BoardLogical(
                    (
                        bm.Net("D2", ("R1.1",)),
                        bm.Net("D1", ("R1.2",)),
                    )
                ),
            )
            path = write_project(root / "bus", base, board)
            loaded = engine.load(path.parent / "schematic/design.toml").value
            self.assertEqual(loaded, base)
            flat = hierarchy.resolve(loaded, connectivity.compile(loaded))
            self.assertEqual(
                {p.name: p.number for n in flat.nets for p in n.pins},
                {"D2": "1", "D1": "2", "AUX": ""},
            )
            self.assertEqual(
                {
                    name: {f"R1.{pin.number}" for pin in net.pins if pin.number}
                    for net in flat.nets
                    for name in net.names
                },
                {"D2": {"R1.1"}, "D1": {"R1.2"}, "D0": set()},
            )
            self.assertTrue(_validate(path).require("valid"))

            reordered = replace(
                base,
                occurrence_overrides=(
                    replace(
                        base.occurrence_overrides[0],
                        pins=tuple(reversed(base.occurrence_overrides[0].pins)),
                    ),
                ),
            )
            reordered_path = write_project(root / "bus-reordered", reordered, board)
            reordered_schematic = engine.load(
                reordered_path.parent / "schematic/design.toml"
            ).value
            reordered_flat = hierarchy.resolve(
                reordered_schematic, connectivity.compile(reordered_schematic)
            )
            self.assertEqual(
                {(net.names, pin.name, pin.number) for net in flat.nets for pin in net.pins},
                {
                    (net.names, pin.name, pin.number)
                    for net in reordered_flat.nets
                    for pin in net.pins
                },
            )
            self.assertTrue(_validate(reordered_path).require("valid"))

            override = base.occurrence_overrides[0]
            inherited = replace(
                base,
                occurrence_overrides=(
                    replace(
                        override,
                        pins=(
                            TerminalOccurrenceOverride("bus", member=0, number="1"),
                            TerminalOccurrenceOverride("bus", member=1, number="2"),
                            TerminalOccurrenceOverride("bus", member=2, name="AUX"),
                        ),
                    ),
                ),
            )
            path = write_project(root / "bus-inherited", inherited, board)
            with self.assertRaises(PlainEDAError) as caught:
                _validate(path)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")

            restored = replace(
                base,
                occurrence_overrides=(
                    replace(
                        override,
                        pins=(
                            TerminalOccurrenceOverride("bus", member=2, name="AUX"),
                            TerminalOccurrenceOverride("bus", member=1, number="2"),
                            TerminalOccurrenceOverride("bus", number=""),
                            TerminalOccurrenceOverride("bus", member=0, number="1"),
                        ),
                    ),
                ),
            )
            swapped = replace(
                board,
                logical=bm.BoardLogical(
                    (
                        bm.Net("D2", ("R1.2",)),
                        bm.Net("D1", ("R1.1",)),
                    )
                ),
            )
            path = write_project(root / "bus-swapped", restored, swapped)
            with self.assertRaises(PlainEDAError) as caught:
                _validate(path)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_public_cli_validates_retained_empty_terminal_source(self):
        with temporary_directory() as root:
            path = write_project(
                root,
                _schematic("occurrence", "connected"),
                connected_component_board(root / "fixture"),
            )
            self.assertEqual(cli.main(["validate", str(path), "--portable"]), 0)

    def test_sparse_bus_fields_inherit_independently_and_do_not_cross_occurrences(self):
        point = Point(D(0), D(0))
        bus = Pin("bus", "D[2..0]", 0, point, point, bus=True)
        base = _schematic()
        symbol = replace(
            base.symbols[0],
            units=(Unit("main", (View("normal", pins=(bus,)),)),),
            mappings=(PhysicalMapping("main", ((0, "9"),)),),
        )
        page = replace(
            base.pages[0],
            instances=(
                Instance("R1", "part", "main", point),
                Instance("R2", "part", "main", Point(D(100), D(0))),
            ),
            wires=(Wire((point, Point(D(10), D(0))), bus=True, name="D[2..0]"),),
        )
        occurrence = OccurrenceOverride(
            ("main", "R1"),
            pins=(
                TerminalOccurrenceOverride("bus", name="DISPLAY"),
                TerminalOccurrenceOverride("bus", member=0, number="1"),
                TerminalOccurrenceOverride(
                    "bus", member=2, properties=Table((("Marker", "x"),))
                ),
            ),
        )
        second = OccurrenceOverride(
            ("main", "R2"),
            pins=(TerminalOccurrenceOverride("bus", member=0, number="7"),),
        )
        schematic = replace(
            base,
            symbols=(symbol,),
            pages=(page,),
            occurrence_overrides=(occurrence, second),
        )
        flat = hierarchy.resolve(schematic, connectivity.compile(schematic))
        pins = {}
        for net in flat.nets:
            for pin in net.pins:
                pins.setdefault(pin.occurrence, []).append((pin.pin, pin.name, pin.number))
        self.assertEqual(
            sorted(pins[("main", "R1")]),
            [
                ("bus/member-0", "DISPLAY", "1"),
                ("bus/member-1", "DISPLAY", "9"),
                ("bus/member-2", "DISPLAY", "9"),
            ],
        )
        self.assertEqual(
            sorted(pins[("main", "R2")]),
            [
                ("bus/member-0", "D2", "7"),
                ("bus/member-1", "D1", "9"),
                ("bus/member-2", "D0", "9"),
            ],
        )
