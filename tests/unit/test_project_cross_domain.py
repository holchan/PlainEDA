"""Unit tests for project.toml cross-domain Schematic <-> Board validation."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda import application, cli
from plaineda.board import model as bm
from plaineda.board.source import write_source as write_board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.project import Project, load_project
from plaineda.core.resolution import Resolver
from plaineda.schematic.engine import write_source as write_schematic
from plaineda.schematic.model import Alias, Instance, Page, Schematic, Wire
from plaineda.symbol.model import PhysicalMapping, Symbol, Unit, View
from plaineda.symbol.model import Pin as SymbolPin
from tests.fixtures.board_connections import routed_component_board
from tests.support import temporary_directory


def _resistor_symbol(footprint: str = "R0402", pin_numbers: tuple[str, ...] = ("1", "2")) -> Symbol:
    pins = tuple(
        SymbolPin(
            id=f"p{num}",
            name=f"P{num}",
            position=index,
            start=Point(D(index * 10), D(0)),
            hotspot=Point(D(index * 10), D(0)),
        )
        for index, num in enumerate(pin_numbers)
    )
    mapping = PhysicalMapping(
        unit="main",
        numbers=tuple((index, num) for index, num in enumerate(pin_numbers)),
    )
    return Symbol(
        "resistor",
        "Resistor",
        (Unit("main", (View("normal", pins=pins),)),),
        mappings=(mapping,),
        footprint=footprint,
    )


def _matched_schematic(
    footprint: str = "R0402",
    pin_numbers: tuple[str, ...] = ("1", "2"),
    net_a: str = "NET_A",
    net_b: str = "NET_B",
) -> Schematic:
    symbol = _resistor_symbol(footprint=footprint, pin_numbers=pin_numbers)
    page = Page(
        "main",
        "Main",
        instances=(Instance("R1", "resistor", "main", Point(D(0), D(0))),),
        wires=(
            Wire(
                (Point(D(0), D(0)), Point(D(-10), D(0))),
                aliases=(Alias(net_a, Point(D(-10), D(0))),),
            ),
            Wire(
                (Point(D(10), D(0)), Point(D(20), D(0))),
                aliases=(Alias(net_b, Point(D(20), D(0))),),
            ),
        ),
    )
    return Schematic("sch-1", "Matched Schematic", (page,), symbols=(symbol,))


class ProjectCrossDomainValidationTests(unittest.TestCase):
    def _write_project(
        self,
        root: Path,
        schematic: Schematic,
        board: bm.Board,
    ) -> Path:
        sch_path = write_schematic(schematic, root / "schematic" / "design.toml")
        brd_path = write_board(board, root / "board" / "board.toml")
        project_path = root / "project.toml"
        project_path.write_text(
            'schema = "plaineda/project/1"\n'
            'name = "Cross Domain"\n'
            f'schematic = "{sch_path.relative_to(root).as_posix()}"\n'
            f'board = "{brd_path.relative_to(root).as_posix()}"\n',
            encoding="utf-8",
        )
        return project_path

    def test_project_loads_optional_schematic_and_board_paths(self):
        with temporary_directory() as root:
            manifest = root / "project.toml"
            manifest.write_text(
                'schema = "plaineda/project/1"\n'
                'name = "Test"\n'
                'schematic = "sch/design.toml"\n'
                'board = "brd/board.toml"\n',
                encoding="utf-8",
            )
            project = load_project(manifest)
            self.assertEqual(
                project,
                Project(
                    manifest.resolve(),
                    "Test",
                    schematic="sch/design.toml",
                    board="brd/board.toml",
                ),
            )

    def test_valid_project_passes_application_and_cli_validation(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(root, _matched_schematic(), board)
            result = application.validate_project(project_path, application.Context(Resolver(())))
            self.assertTrue(result.require("valid"))
            self.assertEqual(result.require("components"), 1)
            self.assertEqual(result.require("nets"), 2)
            self.assertEqual(cli.main(["validate", str(project_path)]), 0)

    def test_component_refdes_mismatch_is_diagnosed(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            sch = _matched_schematic()
            renamed = replace(
                sch,
                pages=(
                    replace(
                        sch.pages[0],
                        instances=(Instance("R2", "resistor", "main", Point(D(0), D(0))),),
                    ),
                ),
            )
            project_path = self._write_project(root, renamed, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_COMPONENT_MISMATCH")

    def test_footprint_mismatch_is_diagnosed(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(root, _matched_schematic(footprint="R0603"), board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_FOOTPRINT_MISMATCH")

    def test_pin_count_or_number_mismatch_is_diagnosed(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(
                root, _matched_schematic(pin_numbers=("1", "3")), board
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")

    def test_net_to_pin_connectivity_mismatch_is_diagnosed(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(
                root, _matched_schematic(net_a="NET_A", net_b="NET_OTHER"), board
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_incomplete_project_without_both_paths_is_diagnosed(self):
        with temporary_directory() as root:
            manifest = root / "project.toml"
            manifest.write_text(
                'schema = "plaineda/project/1"\nname = "Incomplete"\n',
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(manifest, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CROSS_DOMAIN_INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
