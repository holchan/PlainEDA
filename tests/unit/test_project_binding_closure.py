"""Project retains physical singleton partitions at explicit bus interfaces."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda import application
from plaineda.board import model as bm
from plaineda.board import source as board_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.resolution import Resolver
from plaineda.schematic import engine
from plaineda.schematic.model import (
    Connection,
    ConnectionRole,
    Instance,
    OccurrenceOverride,
    Page,
    Schematic,
    TerminalOccurrenceOverride,
)
from plaineda.symbol.model import PhysicalMapping, Pin, Role, Symbol, Unit, View
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory
from tests.unit.test_project_cross_domain import write_project


def _bus_interface(role: ConnectionRole | None) -> Schematic:
    zero = Point(D(0), D(0))
    symbol = Symbol(
        "bus-part",
        "Bus Part",
        (
            Unit(
                "logic",
                (
                    View(
                        "normal",
                        pins=(Pin("data/member-bank", "D[1..0]", 7, zero, zero, bus=True),),
                    ),
                ),
            ),
        ),
        mappings=(PhysicalMapping("logic", ()),),
        footprint="R0402",
    )
    connector = Symbol(
        "connector",
        "Connector",
        (
            Unit(
                "interface",
                (View("normal", pins=(Pin("port", "PORT", 0, zero, zero, bus=True),)),),
            ),
        ),
        role=Role(role.value) if role is not None else Role.PORT,
    )
    return Schematic(
        "bus",
        "Explicit bus interface",
        (
            Page(
                "main",
                "Main",
                instances=(Instance("R1", "bus-part", "logic", zero),),
                connections=(Connection(role, "D[1..0]", "connector", zero),) if role else (),
            ),
        ),
        symbols=(symbol, connector),
        occurrence_overrides=(
            OccurrenceOverride(
                ("main", "R1"),
                pins=(
                    TerminalOccurrenceOverride("data/member-bank", member=0, number="1"),
                    TerminalOccurrenceOverride("data/member-bank", member=1, number="2"),
                ),
            ),
        ),
    )


def _validate(path):
    return application.validate_project(path, application.Context(Resolver(())), portable=True)


class ProjectBindingClosureTests(unittest.TestCase):
    def test_named_bus_interfaces_retain_each_physical_singleton(self):
        with temporary_directory() as root:
            board = replace(
                component_board(root / "fixture"),
                logical=bm.BoardLogical((bm.Net("D1", ("R1.1",)), bm.Net("D0", ("R1.2",)))),
            )
            for role in (ConnectionRole.PORT, ConnectionRole.OFFPAGE):
                with self.subTest(role=role):
                    project = write_project(root / role.value, _bus_interface(role), board)
                    self.assertEqual(_validate(project).require("nets"), 2)

    def test_named_bus_interfaces_refuse_missing_or_swapped_physical_members(self):
        with temporary_directory() as root:
            board = component_board(root / "fixture")
            for role in (ConnectionRole.PORT, ConnectionRole.OFFPAGE):
                for index, nets in enumerate(
                    (
                        (),
                        (bm.Net("D1", ("R1.1",)),),
                        (bm.Net("D1", ("R1.2",)), bm.Net("D0", ("R1.1",))),
                        (bm.Net("D1", ("R1.1", "R1.2")),),
                    )
                ):
                    with self.subTest(role=role, index=index):
                        project = write_project(
                            root / f"{role.value}-{index}",
                            _bus_interface(role),
                            replace(board, logical=bm.BoardLogical(nets)),
                        )
                        with self.assertRaises(PlainEDAError) as caught:
                            _validate(project)
                        self.assertEqual(
                            caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                        )

    def test_unwired_bus_pin_name_alone_does_not_require_board_nets(self):
        with temporary_directory() as root:
            project = write_project(
                root / "bare", _bus_interface(None), component_board(root / "fixture")
            )
            self.assertEqual(_validate(project).require("nets"), 0)

    def test_named_bus_interface_reconstructs_from_relocated_sources_only(self):
        with temporary_directory() as root:
            board = replace(
                component_board(root / "fixture"),
                logical=bm.BoardLogical((bm.Net("D1", ("R1.1",)), bm.Net("D0", ("R1.2",)))),
            )
            original = write_project(root / "original", _bus_interface(ConnectionRole.PORT), board)
            authored = {
                p.relative_to(original.parent): p.read_bytes()
                for p in original.parent.rglob("*.toml")
            }
            for relative, content in authored.items():
                path = root / "relocated" / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            original.parent.rename(root / "unavailable")
            project = root / "relocated/project.toml"
            self.assertTrue(_validate(project).require("valid"))
            schematic = engine.load(project.parent / "schematic/design.toml").value
            reopened_board = board_source.load(project.parent / "board/board.toml").value
            rewritten = write_project(root / "rewritten", schematic, reopened_board)
            self.assertEqual(
                authored,
                {
                    p.relative_to(rewritten.parent): p.read_bytes()
                    for p in rewritten.parent.rglob("*.toml")
                },
            )
            self.assertTrue(_validate(rewritten).require("valid"))
