"""Executable Project named-singleton and repeated-port relationship regressions."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from plaineda import application
from plaineda.board import model as bm
from plaineda.board import source as board_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.resolution import Resolver
from plaineda.schematic import connectivity, engine
from plaineda.schematic.model import (
    Alias,
    Connection,
    ConnectionRole,
    Instance,
    OccurrenceOverride,
    Page,
    PinOverride,
    Scene,
    TerminalOccurrenceOverride,
    Wire,
)
from plaineda.symbol.model import Pin as SymbolPin
from plaineda.symbol.model import Role, Symbol, Unit, View
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory
from tests.unit.test_project_cross_domain import _mapped_schematic, write_project


def _port_symbol():
    pin = SymbolPin("contact", "PORT", 0, Point(D(0), D(0)), Point(D(0), D(0)))
    return Symbol("port", "Port", (Unit("main", (View("normal", pins=(pin,)),)),), role=Role.PORT)


def _direct_ports():
    schematic = _mapped_schematic()
    page = replace(
        schematic.pages[0],
        wires=(),
        connections=(
            Connection(ConnectionRole.PORT, "INPUT", "port", Point(D(0), D(0))),
            Connection(ConnectionRole.PORT, "OUTPUT", "port", Point(D(10), D(0))),
        ),
    )
    return replace(schematic, pages=(page,), symbols=(*schematic.symbols, _port_symbol()))


def _repeated_ports():
    schematic = _direct_ports()
    pins = tuple(
        SymbolPin(name.lower(), name, index, Point(D(index * 10), D(0)), Point(D(index * 10), D(0)))
        for index, name in enumerate(("INPUT", "OUTPUT"))
    )
    block = Symbol("block", "Block", (Unit("main", (View("normal", pins=pins),)),))
    parent = Page(
        "top",
        "Top",
        instances=tuple(
            Instance(
                f"X{index + 1}",
                "block",
                "main",
                Point(D(index * 100), D(0)),
                primitive=False,
                contents="child",
            )
            for index in range(2)
        ),
        wires=tuple(
            Wire(
                (Point(D(index * 100 + offset), D(0)), Point(D(index * 100 + offset), D(-10))),
                name=f"{name}_{index + 1}",
                aliases=(
                    Alias(f"ALIAS_{name}_{index + 1}", Point(D(index * 100 + offset), D(-10))),
                ),
            )
            for index in range(2)
            for offset, name in ((0, "A"), (10, "B"))
        ),
    )
    return replace(
        schematic,
        pages=(parent, schematic.pages[0]),
        symbols=(*schematic.symbols, block),
        scenes=(Scene("top", ("top",)), Scene("child", ("main",))),
        root="top",
        occurrence_overrides=(
            OccurrenceOverride(("top", "X1", "main", "R1"), reference="R1"),
            OccurrenceOverride(
                ("top", "X2", "main", "R1"),
                reference="R2",
                pins=(
                    TerminalOccurrenceOverride("a", number="2"),
                    TerminalOccurrenceOverride("b", number="1"),
                ),
            ),
        ),
    )


class ProjectNamedPartitionTests(unittest.TestCase):
    def _validate(self, root, schematic, board):
        path = write_project(root, schematic, board)
        return application.validate_project(path, application.Context(Resolver(())))

    def test_direct_port_named_singletons_match_exact_physical_members(self):
        with temporary_directory() as root:
            board = replace(
                component_board(root / "fixture"),
                logical=bm.BoardLogical(
                    (
                        bm.Net("INPUT", ("R1.1",)),
                        bm.Net("OUTPUT", ("R1.2",)),
                    )
                ),
            )
            schematic = _direct_ports()
            flat = connectivity.compile(schematic).flat
            self.assertIsNotNone(flat)
            self.assertEqual(
                {(net.names, tuple(pin.number for pin in net.pins)) for net in flat.nets},
                {(("INPUT",), ("1",)), (("OUTPUT",), ("2",))},
            )
            report = self._validate(root / "matched", schematic, board)
            self.assertTrue(report.require("valid"))
            self.assertEqual(report.require("nets"), 2)

    def test_repeated_ports_preserve_aliases_occurrence_remapping_and_source_fixed_point(self):
        with temporary_directory() as root:
            schematic = _repeated_ports()
            board = replace(
                component_board(root / "fixture", count=2),
                logical=bm.BoardLogical(
                    (
                        bm.Net("A_1", ("R1.1",)),
                        bm.Net("B_1", ("R1.2",)),
                        bm.Net("ALIAS_A_2", ("R2.2",)),
                        bm.Net("alias_b_2", ("R2.1",)),
                    )
                ),
            )
            project = write_project(root / "matched", schematic, board)
            report = application.validate_project(project, application.Context(Resolver(())))
            self.assertTrue(report.require("valid"))
            self.assertEqual(report.require("components"), 2)
            self.assertEqual(report.require("nets"), 4)
            before = {
                p.relative_to(project.parent): p.read_bytes()
                for p in project.parent.rglob("*.toml")
            }
            sch_path = project.parent / "schematic/design.toml"
            brd_path = project.parent / "board/board.toml"
            loaded_sch = engine.load(sch_path, Resolver(()).source_graph()).value
            loaded_board = board_source.load(brd_path, Resolver(()).source_graph()).value
            reopened = write_project(root / "reopened", loaded_sch, loaded_board)
            after = {
                p.relative_to(reopened.parent): p.read_bytes()
                for p in reopened.parent.rglob("*.toml")
            }
            self.assertEqual(before, after)
            self.assertTrue(
                application.validate_project(reopened, application.Context(Resolver(()))).require(
                    "valid"
                )
            )

    def test_named_singletons_refuse_wrong_members_and_missing_nets(self):
        with temporary_directory() as root:
            board = component_board(root / "fixture")
            cases = (
                (bm.Net("INPUT", ("R1.2",)), bm.Net("OUTPUT", ("R1.1",))),
                (bm.Net("INPUT", ("R1.1",)),),
                (),
            )
            for index, nets in enumerate(cases):
                with self.subTest(index=index):
                    with self.assertRaises(PlainEDAError) as caught:
                        self._validate(
                            root / str(index),
                            _direct_ports(),
                            replace(board, logical=bm.BoardLogical(nets)),
                        )
                    self.assertEqual(
                        caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                    )

    def test_scalar_instance_remapping_and_occurrence_precedence(self):
        with temporary_directory() as root:
            schematic = _direct_ports()
            page = schematic.pages[0]
            instance = replace(
                page.instances[0],
                pins=(PinOverride("a", number="2"), PinOverride("b", number="1")),
            )
            schematic = replace(schematic, pages=(replace(page, instances=(instance,)),))
            board = replace(
                component_board(root / "fixture"),
                logical=bm.BoardLogical((bm.Net("INPUT", ("R1.2",)), bm.Net("OUTPUT", ("R1.1",)))),
            )
            self.assertTrue(self._validate(root / "instance", schematic, board).require("valid"))
            overridden = replace(
                schematic,
                occurrence_overrides=(
                    OccurrenceOverride(
                        ("main", "R1"),
                        pins=(
                            TerminalOccurrenceOverride("a", number="1"),
                            TerminalOccurrenceOverride("b", number="2"),
                        ),
                    ),
                ),
            )
            corrected_board = replace(
                board,
                logical=bm.BoardLogical((bm.Net("INPUT", ("R1.1",)), bm.Net("OUTPUT", ("R1.2",)))),
            )
            self.assertTrue(
                self._validate(root / "occurrence", overridden, corrected_board).require("valid")
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._validate(root / "stale-board", overridden, board)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_unconnected_unnamed_singletons_remain_outside_board_nets(self):
        with temporary_directory() as root:
            schematic = _mapped_schematic()
            schematic = replace(schematic, pages=(replace(schematic.pages[0], wires=()),))
            board = component_board(root / "fixture")
            report = self._validate(root / "unconnected", schematic, board)
            self.assertTrue(report.require("valid"))
            self.assertEqual(report.require("nets"), 0)

    def test_repeated_ports_refuse_sibling_swap_ambiguous_name_and_net_merge(self):
        with temporary_directory() as root:
            board = component_board(root / "fixture", count=2)
            cases = (
                (
                    bm.Net("A_1", ("R2.2",)),
                    bm.Net("B_1", ("R1.2",)),
                    bm.Net("A_2", ("R1.1",)),
                    bm.Net("B_2", ("R2.1",)),
                ),
                (
                    bm.Net("INPUT", ("R1.1",)),
                    bm.Net("B_1", ("R1.2",)),
                    bm.Net("A_2", ("R2.2",)),
                    bm.Net("B_2", ("R2.1",)),
                ),
                (
                    bm.Net("A_1", ("R1.1", "R2.2")),
                    bm.Net("B_1", ("R1.2",)),
                    bm.Net("B_2", ("R2.1",)),
                ),
                (
                    bm.Net("A_1", ("R1.1",)),
                    bm.Net("ALIAS_A_1", ("R1.2",)),
                    bm.Net("A_2", ("R2.2",)),
                    bm.Net("B_2", ("R2.1",)),
                ),
            )
            for index, nets in enumerate(cases):
                with self.subTest(index=index):
                    with self.assertRaises(PlainEDAError) as caught:
                        self._validate(
                            root / str(index),
                            _repeated_ports(),
                            replace(board, logical=bm.BoardLogical(nets)),
                        )
                    self.assertEqual(
                        caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                    )


if __name__ == "__main__":
    unittest.main()
