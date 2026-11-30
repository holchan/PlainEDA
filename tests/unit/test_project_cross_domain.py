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


def _mapped_schematic(
    *,
    pin_ids: tuple[str, str] = ("a", "b"),
    numbers: tuple[tuple[int, str], ...] = ((0, "1"), (1, "2")),
    excluded: tuple[int, ...] = (),
) -> Schematic:
    pins = (
        SymbolPin(pin_ids[0], "P1", 0, Point(D(0), D(0)), Point(D(0), D(0))),
        SymbolPin(pin_ids[1], "P2", 1, Point(D(10), D(0)), Point(D(10), D(0))),
    )
    symbol = Symbol(
        "part",
        "Part",
        (Unit("main", (View("normal", pins=pins),)),),
        mappings=(PhysicalMapping("main", numbers, excluded=excluded),),
        footprint="R0402",
    )
    return Schematic(
        "part-sch",
        "Part Schematic",
        (
            Page(
                "main",
                "Main",
                instances=(Instance("R1", "part", "main", Point(D(0), D(0))),),
                wires=(
                    Wire((Point(D(0), D(0)), Point(D(-10), D(0))), name="NET_A"),
                    Wire((Point(D(10), D(0)), Point(D(20), D(0))), name="NET_B"),
                ),
            ),
        ),
        symbols=(symbol,),
    )


def write_project(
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


class ProjectCrossDomainValidationTests(unittest.TestCase):
    _write_project = staticmethod(write_project)

    @unittest.skipUnless(sys.platform == "win32", "Windows path anchors")
    def test_rooted_sources_cannot_bypass_portable_project_validation(self):
        with temporary_directory() as root:
            project_path = self._write_project(
                root, _matched_schematic(), routed_component_board(root / "board_fixture")
            )
            original = project_path.read_text(encoding="utf-8")
            for field, relative in (
                ("schematic", "schematic/design.toml"),
                ("board", "board/board.toml"),
            ):
                source = root / relative
                rooted = source.as_posix()[len(source.drive) :]
                self.assertFalse(Path(rooted).is_absolute())
                project_path.write_text(
                    original.replace(f'{field} = "{relative}"', f'{field} = "{rooted}"'),
                    encoding="utf-8",
                )
                for portable in (False, True):
                    with self.subTest(field=field, portable=portable):
                        with self.assertRaises(PlainEDAError) as caught:
                            application.validate_project(
                                project_path, application.Context(Resolver(())), portable=portable
                            )
                        self.assertEqual(
                            caught.exception.diagnostic.code, "PROJECT_SOURCE_PATH_INVALID"
                        )
                self.assertEqual(cli.main(["validate", str(project_path), "--portable"]), 1)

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

    def test_fully_absolute_sources_require_nonportable_validation(self):
        with temporary_directory() as root:
            project_path = self._write_project(
                root, _matched_schematic(), routed_component_board(root / "board_fixture")
            )
            text = project_path.read_text(encoding="utf-8")
            for relative in ("schematic/design.toml", "board/board.toml"):
                text = text.replace(f'"{relative}"', f'"{(root / relative).as_posix()}"')
            project_path.write_text(text, encoding="utf-8")

            report = application.validate_project(project_path, application.Context(Resolver(())))
            self.assertTrue(report.require("valid"))
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(
                    project_path, application.Context(Resolver(())), portable=True
                )
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PATH_NOT_PORTABLE")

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

    def test_missing_mapping_is_not_supplied_by_the_logical_pin_id(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(
                root,
                _mapped_schematic(pin_ids=("a", "2"), numbers=((0, "1"),)),
                board,
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")

    def test_opaque_pin_id_does_not_change_physical_meaning(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            for name, pin_ids in (
                ("plain", ("a", "b")),
                ("opaque", ("logical-left", "opaque-name")),
            ):
                with self.subTest(name=name):
                    selected = root / name
                    selected.mkdir()
                    project_path = self._write_project(
                        selected, _mapped_schematic(pin_ids=pin_ids), board
                    )
                    result = application.validate_project(
                        project_path, application.Context(Resolver(()))
                    )
                    self.assertTrue(result.require("valid"))

    def test_scalar_pin_keys_do_not_inherit_another_terminals_wire_membership(self):
        from tests.fixtures.board_component import component_board

        with temporary_directory() as root:
            board = replace(
                component_board(root / "board_fixture"),
                logical=bm.BoardLogical((bm.Net("NET_A", ("R1.1",)),)),
            )
            for index, pin_ids in enumerate(
                (
                    ("signal", "unused"),
                    ("signal", "signal/member-0"),
                    ("signal/member-0", "signal/member-0/member-1"),
                )
            ):
                with self.subTest(pin_ids=pin_ids):
                    schematic = _mapped_schematic(pin_ids=pin_ids)
                    page = schematic.pages[0]
                    schematic = replace(schematic, pages=(replace(page, wires=page.wires[:1]),))
                    path = self._write_project(root / str(index), schematic, board)
                    report = application.validate_project(path, application.Context(Resolver(())))
                    self.assertTrue(report.require("valid"))


                    wrong_board = replace(
                        board, logical=bm.BoardLogical((bm.Net("NET_A", ("R1.2",)),))
                    )
                    wrong_path = self._write_project(
                        root / f"wrong-{index}", schematic, wrong_board
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        application.validate_project(wrong_path, application.Context(Resolver(())))
                    self.assertEqual(
                        caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                    )

    def test_bus_wire_membership_preserves_opaque_keys_and_scalar_key_collisions(self):
        from plaineda.schematic.model import OccurrenceOverride, TerminalOccurrenceOverride
        from tests.fixtures.board_component import component_board

        with temporary_directory() as root:
            board = replace(
                component_board(root / "board_fixture"),
                logical=bm.BoardLogical((bm.Net("D1", ("R1.1",)), bm.Net("D0", ("R1.2",)))),
            )
            for index, bus_key in enumerate(("data", "data/member-bank")):
                with self.subTest(bus_key=bus_key):
                    symbol = Symbol(
                        "part",
                        "Part",
                        (
                            Unit(
                                "main",
                                (
                                    View(
                                        "normal",
                                        pins=(
                                            SymbolPin(
                                                bus_key,
                                                "D[1..0]",
                                                0,
                                                Point(D(0), D(0)),
                                                Point(D(0), D(0)),
                                                bus=True,
                                            ),
                                            SymbolPin(
                                                f"{bus_key}/member-0",
                                                "UNUSED",
                                                1,
                                                Point(D(20), D(0)),
                                                Point(D(20), D(0)),
                                            ),
                                        ),
                                    ),
                                ),
                            ),
                        ),
                        mappings=(PhysicalMapping("main", ((1, "2"),)),),
                        footprint="R0402",
                    )
                    schematic = Schematic(
                        "bus-sch",
                        "Bus Schematic",
                        (
                            Page(
                                "main",
                                "Main",
                                instances=(Instance("R1", "part", "main", Point(D(0), D(0))),),
                                wires=(
                                    Wire(
                                        (Point(D(0), D(0)), Point(D(10), D(0))),
                                        bus=True,
                                        name="D[1..0]",
                                    ),
                                ),
                            ),
                        ),
                        symbols=(symbol,),
                        occurrence_overrides=(
                            OccurrenceOverride(
                                ("main", "R1"),
                                pins=(
                                    TerminalOccurrenceOverride(bus_key, member=0, number="1"),
                                    TerminalOccurrenceOverride(bus_key, member=1, number="2"),
                                ),
                            ),
                        ),
                    )
                    path = self._write_project(root / str(index), schematic, board)
                    report = application.validate_project(path, application.Context(Resolver(())))
                    self.assertTrue(report.require("valid"))


                    wrong_board = replace(
                        board,
                        logical=bm.BoardLogical(
                            (bm.Net("D1", ("R1.2",)), bm.Net("D0", ("R1.1",)))
                        ),
                    )
                    wrong_path = self._write_project(
                        root / f"wrong-{index}", schematic, wrong_board
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        application.validate_project(wrong_path, application.Context(Resolver(())))
                    self.assertEqual(
                        caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                    )

    def test_explicit_empty_physical_number_is_unnumbered(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(
                root, _mapped_schematic(numbers=((0, "1"), (1, "")), excluded=()), board
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")
            self.assertIn("schematic=['1']", caught.exception.diagnostic.message)
            self.assertIn("board=['1', '2']", caught.exception.diagnostic.message)

    def test_excluded_terminal_is_not_required_by_the_board_inventory(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(
                root,
                _mapped_schematic(numbers=((0, "1"),), excluded=(1,)),
                board,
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

    def test_device_specific_pin_mapping_and_hidden_global_pin_are_used(self):
        from plaineda.symbol.model import ElectricalType
        from tests.fixtures.board_component import component_board

        sym = Symbol(
            "ic",
            "IC",
            units=(
                Unit(
                    "u1",
                    (
                        View(
                            "normal",
                            pins=(
                                SymbolPin("1", "IN", 0, Point(D(0), D(0)), Point(D(0), D(0))),
                                SymbolPin(
                                    "vcc",
                                    "VCC",
                                    1,
                                    Point(D(0), D(10)),
                                    Point(D(0), D(10)),
                                    electrical=ElectricalType.POWER,
                                    global_=True,
                                    visible=False,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(
                PhysicalMapping("u1", ((0, "1"), (1, "2")), designator="DEV_A"),
                PhysicalMapping("u1", ((0, "2"), (1, "1")), designator="DEV_B"),
            ),
            footprint="R0402",
        )
        sch = Schematic(
            "sch",
            "Sch",
            (
                Page(
                    "p1",
                    "P1",
                    instances=(
                        Instance(
                            "R1",
                            "ic",
                            "u1",
                            Point(D(0), D(0)),
                            device="DEV_B",
                        ),
                    ),
                    wires=(Wire((Point(D(0), D(0)), Point(D(10), D(0))), name="SIG"),),
                ),
            ),
            symbols=(sym,),
        )
        with temporary_directory() as root:
            board = replace(
                component_board(root / "board_fixture"),
                logical=bm.BoardLogical(
                    (
                        bm.Net("SIG", ("R1.2",)),
                        bm.Net("VCC", ("R1.1",)),
                    )
                ),
            )
            project_path = self._write_project(root, sch, board)
            report = application.validate_project(project_path, application.Context(Resolver(())))
            self.assertTrue(report.require("valid"))

    def test_disconnected_same_named_local_nets_diagnose_connectivity_mismatch(self):
        from tests.fixtures.board_component import component_board

        sch = _matched_schematic()
        sch = Schematic(
            sch.id,
            sch.name,
            (
                Page(
                    "p1",
                    "P1",
                    instances=sch.pages[0].instances[:1],
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(-10), D(0))), name="LOCAL"),
                        Wire((Point(D(10), D(0)), Point(D(20), D(0))), name="B1"),
                    ),
                ),
                Page(
                    "p2",
                    "P2",
                    instances=(Instance("R2", "resistor", "main", Point(D(0), D(0))),),
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(-10), D(0))), name="LOCAL"),
                        Wire((Point(D(10), D(0)), Point(D(20), D(0))), name="B2"),
                    ),
                ),
            ),
            symbols=sch.symbols,
        )
        with temporary_directory() as root:
            board = replace(
                component_board(root / "board_fixture", count=2),
                logical=bm.BoardLogical(
                    (
                        bm.Net("LOCAL", ("R1.1", "R2.1")),
                        bm.Net("B1", ("R1.2",)),
                        bm.Net("B2", ("R2.2",)),
                    )
                ),
            )
            project_path = self._write_project(root, sch, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_duplicate_refdes_unit_on_primitive_occurrences_diagnoses_duplicate(self):
        sch = _matched_schematic()
        sch = Schematic(
            sch.id,
            sch.name,
            (
                Page(
                    "p1",
                    "P1",
                    instances=(sch.pages[0].instances[0],),
                    wires=sch.pages[0].wires,
                ),
                Page(
                    "p2",
                    "P2",
                    instances=(Instance("R1", "resistor", "main", Point(D(50), D(0))),),
                ),
            ),
            symbols=sch.symbols,
        )
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(root, sch, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_COMPONENT_DUPLICATE")

    def test_occurrence_footprint_override_is_checked_against_board(self):
        from plaineda.core.document import Table
        from plaineda.schematic.model import OccurrenceOverride

        sch = _matched_schematic()
        sch = Schematic(
            sch.id,
            sch.name,
            sch.pages,
            symbols=sch.symbols,
            occurrence_overrides=(
                OccurrenceOverride(("main", "R1"), properties=Table((("footprint", "R0805"),))),
            ),
        )
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(root, sch, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_FOOTPRINT_MISMATCH")

    def test_multi_unit_component_collects_nonblank_footprint_selections(self):
        from plaineda.core.document import Table

        original = _matched_schematic(footprint="")
        base_symbol = original.symbols[0]
        symbol = replace(
            base_symbol,
            units=(Unit("A", base_symbol.units[0].views), Unit("B", base_symbol.units[0].views)),
            mappings=(
                PhysicalMapping("A", ((0, "1"), (1, "2")), designator="A"),
                PhysicalMapping("B", ((0, "1"), (1, "2")), designator="B"),
            ),
        )

        def schematic(order: tuple[str, str], selections: dict[str, str]) -> Schematic:
            instances = tuple(
                Instance(
                    "R1",
                    "resistor",
                    unit,
                    Point(D(0), D(0)),
                    device=unit,
                    properties=(
                        Table((("footprint", selections[unit]),))
                        if selections.get(unit)
                        else Table()
                    ),
                )
                for unit in order
            )
            return replace(
                original,
                pages=(replace(original.pages[0], instances=instances),),
                symbols=(symbol,),
            )

        for order in (("A", "B"), ("B", "A")):
            for selected in ("A", "B"):
                with self.subTest(order=order, selected=selected), temporary_directory() as root:
                    project_path = self._write_project(
                        root,
                        schematic(order, {selected: "R0402"}),
                        routed_component_board(root / "board_fixture"),
                    )
                    result = application.validate_project(
                        project_path, application.Context(Resolver(()))
                    )
                    self.assertTrue(result.require("valid"))

        for selections, expected in (
            ({}, "PROJECT_FOOTPRINT_REQUIRED"),
            ({"A": "R0402", "B": "R0603"}, "PROJECT_FOOTPRINT_MISMATCH"),
        ):
            with self.subTest(selections=selections), temporary_directory() as root:
                project_path = self._write_project(
                    root,
                    schematic(("A", "B"), selections),
                    routed_component_board(root / "board_fixture"),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    application.validate_project(
                        project_path, application.Context(Resolver(()))
                    )
                self.assertEqual(caught.exception.diagnostic.code, expected)

    def test_project_inventory_uses_bus_member_occurrence_number_overrides(self):
        from plaineda.schematic.model import OccurrenceOverride, TerminalOccurrenceOverride

        pin = SymbolPin(
            "opaque-bus",
            "D[1..0]",
            0,
            Point(D(0), D(0)),
            Point(D(0), D(0)),
            bus=True,
        )
        symbol = Symbol(
            "bus-part",
            "Bus part",
            (Unit("main", (View("normal", pins=(pin,)),)),),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
            footprint="R0402",
        )
        schematic = Schematic(
            "bus-sch",
            "Bus schematic",
            (
                Page(
                    "main",
                    "Main",
                    instances=(Instance("R1", "bus-part", "main", Point(D(0), D(0))),),
                    wires=(
                        Wire(
                            (Point(D(0), D(0)), Point(D(10), D(0))),
                            bus=True,
                            name="D[1..0]",
                        ),
                    ),
                ),
            ),
            symbols=(symbol,),
            occurrence_overrides=(
                OccurrenceOverride(
                    ("main", "R1"),
                    pins=(
                        TerminalOccurrenceOverride("opaque-bus", member=0, number="1"),
                        TerminalOccurrenceOverride("opaque-bus", member=1, number="2"),
                    ),
                ),
            ),
        )
        with temporary_directory() as root:
            from tests.fixtures.board_component import component_board

            board = replace(
                component_board(root / "board_fixture"),
                logical=bm.BoardLogical(
                    (bm.Net("D0", ("R1.2",)), bm.Net("D1", ("R1.1",)))
                ),
            )
            project_path = self._write_project(root, schematic, board)
            report = application.validate_project(project_path, application.Context(Resolver(())))
            self.assertTrue(report.require("valid"))

    def test_project_inventory_preserves_explicit_empty_occurrence_number(self):
        from plaineda.schematic.model import OccurrenceOverride, TerminalOccurrenceOverride

        schematic = _matched_schematic()
        schematic = replace(
            schematic,
            occurrence_overrides=(
                OccurrenceOverride(
                    ("main", "R1"),
                    pins=(TerminalOccurrenceOverride("p1", number=""),),
                ),
            ),
        )
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            project_path = self._write_project(root, schematic, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")
            self.assertIn("schematic=['2']", caught.exception.diagnostic.message)


    def test_marked_global_pin_retains_board_net_membership_while_ordinary_nc_stays_excluded(
        self,
    ):
        from plaineda.schematic.model import PinOverride

        pins = (
            SymbolPin("p1", "1", 0, Point(D(0), D(0)), Point(D(0), D(0))),
            SymbolPin(
                "gnd",
                "GND",
                1,
                Point(D(20), D(0)),
                Point(D(20), D(0)),
                visible=False,
                global_=True,
            ),
        )
        sym = Symbol(
            "part",
            "Part",
            (Unit("main", (View("normal", pins=pins),)),),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
            footprint="R0402",
        )
        sch = Schematic(
            "gnd-nc",
            "GND NC",
            (
                Page(
                    "main",
                    "Main",
                    (
                        Instance(
                            "R1",
                            "part",
                            "main",
                            Point(D(0), D(0)),
                            pins=(PinOverride("gnd", True),),
                        ),
                        Instance("R2", "part", "main", Point(D(100), D(0))),
                    ),
                ),
            ),
            symbols=(sym,),
        )
        with temporary_directory() as root:
            base = routed_component_board(root / "board_fixture")
            r1 = base.placement.components[0]
            r2 = replace(r1, refdes="R2", at=replace(r1.at, x=D(20)))
            board_base = replace(
                base,
                placement=replace(base.placement, components=(r1, r2)),
                routing=bm.BoardRouting(),
                copper=bm.BoardCopper(),
            )
            full_board = replace(
                board_base,
                logical=replace(board_base.logical, nets=(bm.Net("GND", ("R1.2", "R2.2")),)),
            )
            project_path = self._write_project(root / "full", sch, full_board)
            application.validate_project(project_path, application.Context(Resolver(())))

            for sub_name, bad_nets in (
                ("reduced", (bm.Net("GND", ("R2.2",)),)),
                ("extra", (bm.Net("GND", ("R1.1", "R1.2", "R2.2")),)),
                ("wrong_partition", (bm.Net("VCC", ("R1.2", "R2.2")),)),
            ):
                with self.subTest(case=sub_name):
                    bad_board = replace(
                        board_base,
                        logical=replace(board_base.logical, nets=bad_nets),
                    )
                    bad_path = self._write_project(root / sub_name, sch, bad_board)
                    with self.assertRaises(PlainEDAError) as caught:
                        application.validate_project(bad_path, application.Context(Resolver(())))
                    self.assertEqual(
                        caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                    )

    def test_marked_global_pin_with_empty_or_display_occurrence_name_keeps_board_gnd(self):
        from plaineda.schematic.model import (
            OccurrenceOverride,
            PinOverride,
            Scene,
            TerminalOccurrenceOverride,
        )

        pins = (
            SymbolPin("p1", "1", 0, Point(D(0), D(0)), Point(D(0), D(0))),
            SymbolPin(
                "gnd",
                "GND",
                1,
                Point(D(20), D(0)),
                Point(D(20), D(0)),
                visible=False,
                global_=True,
            ),
        )
        sym = Symbol(
            "part",
            "Part",
            (Unit("main", (View("normal", pins=pins),)),),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
            footprint="R0402",
        )
        for override_name in ("", "VSS"):
            with self.subTest(override_name=override_name):
                sch = Schematic(
                    "gnd-occ-name",
                    "GND Occ Name",
                    (
                        Page(
                            "main",
                            "Main",
                            (
                                Instance(
                                    "R1",
                                    "part",
                                    "main",
                                    Point(D(0), D(0)),
                                    pins=(PinOverride("p1", True), PinOverride("gnd", True)),
                                ),
                                Instance("R2", "part", "main", Point(D(100), D(0))),
                            ),
                        ),
                    ),
                    symbols=(sym,),
                    scenes=(Scene("main", ("main",)),),
                    occurrence_overrides=(
                        OccurrenceOverride(
                            ("main", "R1"),
                            pins=(TerminalOccurrenceOverride("gnd", name=override_name),),
                        ),
                    ),
                )
                with temporary_directory() as root:
                    base = routed_component_board(root / "board_fixture")
                    r1 = base.placement.components[0]
                    r2 = replace(r1, refdes="R2", at=replace(r1.at, x=D(20)))
                    board_base = replace(
                        base,
                        placement=replace(base.placement, components=(r1, r2)),
                        routing=bm.BoardRouting(),
                        copper=bm.BoardCopper(),
                    )
                    full_board = replace(
                        board_base,
                        logical=replace(
                            board_base.logical, nets=(bm.Net("GND", ("R1.2", "R2.2")),)
                        ),
                    )
                    full_path = self._write_project(root / "full", sch, full_board)
                    application.validate_project(full_path, application.Context(Resolver(())))

                    reduced_board = replace(
                        board_base,
                        logical=replace(board_base.logical, nets=(bm.Net("GND", ("R2.2",)),)),
                    )
                    reduced_path = self._write_project(root / "reduced", sch, reduced_board)
                    with self.assertRaises(PlainEDAError) as caught:
                        application.validate_project(
                            reduced_path, application.Context(Resolver(()))
                        )
                    self.assertEqual(
                        caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
                    )

    def test_many_to_one_physical_pin_mapping_accepts_same_net_and_rejects_distinct_nets(self):
        from plaineda.symbol.model import ElectricalType
        from tests.fixtures.board_component import component_board

        scalar_pins = (
            SymbolPin("p1", "P1", 0, Point(D(0), D(0)), Point(D(0), D(0))),
            SymbolPin("p2", "P2", 1, Point(D(10), D(0)), Point(D(10), D(0))),
            SymbolPin("p3", "P3", 2, Point(D(20), D(0)), Point(D(20), D(0))),
        )
        scalar_sym = Symbol(
            "alias-scalar",
            "Alias Scalar",
            (Unit("main", (View("normal", pins=scalar_pins),)),),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "1"), (2, "2"))),),
            footprint="R0402",
        )
        shared_net_sch = Schematic(
            "alias-same-net",
            "Alias Same Net",
            (
                Page(
                    "main",
                    "Main",
                    instances=(Instance("R1", "alias-scalar", "main", Point(D(0), D(0))),),
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(10), D(0))), name="NET_A"),
                        Wire((Point(D(20), D(0)), Point(D(30), D(0))), name="NET_B"),
                    ),
                ),
            ),
            symbols=(scalar_sym,),
        )
        split_net_sch = Schematic(
            "alias-split-net",
            "Alias Split Net",
            (
                Page(
                    "main",
                    "Main",
                    instances=(Instance("R1", "alias-scalar", "main", Point(D(0), D(0))),),
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(0), D(10))), name="NET_A"),
                        Wire((Point(D(10), D(0)), Point(D(10), D(10))), name="NET_C"),
                        Wire((Point(D(20), D(0)), Point(D(30), D(0))), name="NET_B"),
                    ),
                ),
            ),
            symbols=(scalar_sym,),
        )
        shared_unit_sym = Symbol(
            "shared-unit-pin",
            "Shared Unit Pin",
            (
                Unit(
                    "A",
                    (
                        View(
                            "normal",
                            pins=(
                                SymbolPin("a", "IN_A", 0, Point(D(0), D(0)), Point(D(0), D(0))),
                                SymbolPin(
                                    "p2a",
                                    "NET_B",
                                    1,
                                    Point(D(0), D(10)),
                                    Point(D(0), D(10)),
                                    electrical=ElectricalType.POWER,
                                    global_=True,
                                    visible=False,
                                ),
                            ),
                        ),
                    ),
                ),
                Unit(
                    "B",
                    (
                        View(
                            "normal",
                            pins=(
                                SymbolPin(
                                    "p2b",
                                    "NET_B",
                                    0,
                                    Point(D(0), D(10)),
                                    Point(D(0), D(10)),
                                    electrical=ElectricalType.POWER,
                                    global_=True,
                                    visible=False,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(
                PhysicalMapping("A", ((0, "1"), (1, "2"))),
                PhysicalMapping("B", ((0, "2"),)),
            ),
            footprint="R0402",
        )
        shared_unit_sch = Schematic(
            "shared-unit-sch",
            "Shared Unit Sch",
            (
                Page(
                    "p1",
                    "P1",
                    instances=(Instance("R1", "shared-unit-pin", "A", Point(D(0), D(0))),),
                    wires=(Wire((Point(D(0), D(0)), Point(D(-10), D(0))), name="NET_A"),),
                ),
                Page(
                    "p2",
                    "P2",
                    instances=(Instance("R1", "shared-unit-pin", "B", Point(D(20), D(0))),),
                ),
            ),
            symbols=(shared_unit_sym,),
        )
        with temporary_directory() as root:
            board = replace(
                component_board(root / "board_fixture"),
                logical=bm.BoardLogical(
                    (bm.Net("NET_A", ("R1.1",)), bm.Net("NET_B", ("R1.2",)))
                ),
            )
            ok_path = self._write_project(root / "same_net", shared_net_sch, board)
            report = application.validate_project(ok_path, application.Context(Resolver(())))
            self.assertTrue(report.require("valid"))

            unit_path = self._write_project(root / "shared_unit", shared_unit_sch, board)
            unit_report = application.validate_project(
                unit_path, application.Context(Resolver(()))
            )
            self.assertTrue(unit_report.require("valid"))

            bad_path = self._write_project(root / "split_net", split_net_sch, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(bad_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_unmapped_non_excluded_pin_is_diagnosed(self):
        from tests.fixtures.board_component import component_board

        pins = (
            SymbolPin("p1", "P1", 0, Point(D(0), D(0)), Point(D(0), D(0))),
            SymbolPin("p2", "P2", 1, Point(D(10), D(0)), Point(D(10), D(0))),
            SymbolPin("p3", "P3", 2, Point(D(20), D(0)), Point(D(20), D(0))),
        )
        sym = Symbol(
            "unmapped",
            "Unmapped",
            (Unit("main", (View("normal", pins=pins),)),),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
            footprint="R0402",
        )
        sch = Schematic(
            "unmapped-sch",
            "Unmapped Sch",
            (
                Page(
                    "main",
                    "Main",
                    instances=(Instance("R1", "unmapped", "main", Point(D(0), D(0))),),
                ),
            ),
            symbols=(sym,),
        )
        with temporary_directory() as root:
            board = replace(component_board(root / "board_fixture"), logical=bm.BoardLogical())
            project_path = self._write_project(root, sch, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(project_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")

    def test_bus_pin_instance_name_override_drives_member_inventory_and_reversal(self):
        from plaineda.schematic.model import (
            OccurrenceOverride,
            PinOverride,
            TerminalOccurrenceOverride,
        )
        from tests.fixtures.board_component import component_board

        pin = SymbolPin("bus", "D[1..0]", 0, Point(D(0), D(0)), Point(D(0), D(0)), bus=True)
        sym = Symbol(
            "bus-part",
            "Bus Part",
            (Unit("main", (View("normal", pins=(pin,)),)),),
            mappings=(PhysicalMapping("main", ()),),
            footprint="R0402",
        )
        with temporary_directory() as root:
            widened_sch = Schematic(
                "widen-sch",
                "Widen Sch",
                (
                    Page(
                        "main",
                        "Main",
                        instances=(
                            Instance(
                                "R1",
                                "bus-part",
                                "main",
                                Point(D(0), D(0)),
                                pins=(PinOverride("bus", name="D[2..0]"),),
                            ),
                        ),
                    ),
                ),
                symbols=(sym,),
                occurrence_overrides=(
                    OccurrenceOverride(
                        ("main", "R1"),
                        pins=(
                            TerminalOccurrenceOverride("bus", member=0, number="1"),
                            TerminalOccurrenceOverride("bus", member=1, number="2"),
                        ),
                    ),
                ),
            )
            board = replace(component_board(root / "board_fixture"), logical=bm.BoardLogical())
            widen_path = self._write_project(root / "widen", widened_sch, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(widen_path, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_PIN_MISMATCH")

            reversed_sch = Schematic(
                "rev-sch",
                "Rev Sch",
                (
                    Page(
                        "main",
                        "Main",
                        instances=(
                            Instance(
                                "R1",
                                "bus-part",
                                "main",
                                Point(D(0), D(0)),
                                pins=(PinOverride("bus", name="D[0..1]"),),
                            ),
                        ),
                        wires=(
                            Wire(
                                (Point(D(0), D(0)), Point(D(10), D(0))),
                                bus=True,
                                name="D[1..0]",
                            ),
                        ),
                    ),
                ),
                symbols=(sym,),
                occurrence_overrides=(
                    OccurrenceOverride(
                        ("main", "R1"),
                        pins=(
                            TerminalOccurrenceOverride("bus", member=0, number="1"),
                            TerminalOccurrenceOverride("bus", member=1, number="2"),
                        ),
                    ),
                ),
            )
            rev_board = replace(
                board,
                logical=bm.BoardLogical((bm.Net("D0", ("R1.1",)), bm.Net("D1", ("R1.2",)))),
            )
            rev_path = self._write_project(root / "rev", reversed_sch, rev_board)
            report = application.validate_project(rev_path, application.Context(Resolver(())))
            self.assertTrue(report.require("valid"))

    def test_widened_and_narrowed_bus_pin_override_with_member_occurrence_overrides(self):
        from plaineda.schematic import connectivity
        from plaineda.schematic.model import (
            OccurrenceOverride,
            PinOverride,
            Scene,
            TerminalOccurrenceOverride,
        )
        from tests.fixtures.board_component import component_board

        pin = SymbolPin("bus", "D[1..0]", 0, Point(D(0), D(0)), Point(D(0), D(0)), bus=True)
        sym = Symbol(
            "bus-part",
            "Bus Part",
            (Unit("main", (View("normal", pins=(pin,)),)),),
            mappings=(PhysicalMapping("main", ()),),
            footprint="R0402",
        )
        block_sym = Symbol(
            "blk",
            "Block",
            (Unit("main", (View("normal", pins=(), contents="sub"),)),),
            footprint="",
        )
        rep_sch = Schematic(
            "rep-bus",
            "Rep Bus",
            (
                Page(
                    "top",
                    "Top",
                    instances=(
                        Instance("X1", "blk", "main", Point(D(0), D(0)), primitive=False),
                        Instance("X2", "blk", "main", Point(D(50), D(0)), primitive=False),
                    ),
                ),
                Page(
                    "sub",
                    "Sub",
                    instances=(
                        Instance(
                            "R1",
                            "bus-part",
                            "main",
                            Point(D(0), D(0)),
                            pins=(PinOverride("bus", name="D[2..0]"),),
                        ),
                    ),
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(10), D(0))), bus=True, name="D[2..0]"),
                    ),
                ),
            ),
            symbols=(sym, block_sym),
            scenes=(Scene("top", ("top",)), Scene("sub", ("sub",))),
            root="top",
            occurrence_overrides=(
                OccurrenceOverride(
                    ("top", "X1", "sub", "R1"),
                    reference="U1",
                    pins=(
                        TerminalOccurrenceOverride("bus", member=0, name="ALT_D2", number="1"),
                        TerminalOccurrenceOverride("bus", member=1, number="2"),
                        TerminalOccurrenceOverride("bus", member=2, number="1"),
                    ),
                ),
                OccurrenceOverride(
                    ("top", "X2", "sub", "R1"),
                    reference="U2",
                    pins=(
                        TerminalOccurrenceOverride("bus", member=0, number="1"),
                        TerminalOccurrenceOverride("bus", member=1, number="2"),
                        TerminalOccurrenceOverride("bus", member=2, number=""),
                    ),
                ),
            ),
        )
        compiled = connectivity.compile(rep_sch)
        assert compiled.flat is not None
        u1_pins = {
            pin.pin: (pin.name, pin.number)
            for net in compiled.flat.nets
            for pin in net.pins
            if pin.occurrence == ("top", "X1", "sub", "R1")
        }
        self.assertEqual(
            u1_pins,
            {
                "bus/member-0": ("ALT_D2", "1"),
                "bus/member-1": ("D1", "2"),
                "bus/member-2": ("D0", "1"),
            },
        )
        with temporary_directory() as root:
            from plaineda.schematic import engine as schematic_engine

            sp = write_schematic(rep_sch, root / "rep" / "design.toml")
            loaded_sch = schematic_engine.load(sp, Resolver(()).source_graph()).value
            self.assertEqual(len(loaded_sch.occurrence_overrides), 2)

            narrowed_sch = Schematic(
                "narrow-bus",
                "Narrow Bus",
                (
                    Page(
                        "main",
                        "Main",
                        instances=(
                            Instance(
                                "R1",
                                "bus-part",
                                "main",
                                Point(D(0), D(0)),
                                pins=(PinOverride("bus", name="D[0..0]"),),
                            ),
                        ),
                    ),
                ),
                symbols=(sym,),
                occurrence_overrides=(
                    OccurrenceOverride(
                        ("main", "R1"),
                        pins=(TerminalOccurrenceOverride("bus", member=1, number="2"),),
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                connectivity.compile(narrowed_sch)
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")

            board = replace(
                component_board(root / "board_fixture"),
                logical=bm.BoardLogical((bm.Net("D2", ("R1.1",)), bm.Net("D1", ("R1.2",)))),
            )
            widen_unwired = Schematic(
                "widen-unwired",
                "Widen Unwired",
                (
                    Page(
                        "main",
                        "Main",
                        instances=(
                            Instance(
                                "R1",
                                "bus-part",
                                "main",
                                Point(D(0), D(0)),
                                pins=(PinOverride("bus", name="D[2..0]"),),
                            ),
                        ),
                    ),
                ),
                symbols=(sym,),
                occurrence_overrides=(
                    OccurrenceOverride(
                        ("main", "R1"),
                        pins=(
                            TerminalOccurrenceOverride("bus", member=0, name="DISP_D2", number="1"),
                            TerminalOccurrenceOverride("bus", member=1, number="2"),
                            TerminalOccurrenceOverride("bus", member=2, number="1"),
                        ),
                    ),
                ),
            )
            unwired_board = replace(board, logical=bm.BoardLogical())
            ok_path = self._write_project(root / "widen_ok", widen_unwired, unwired_board)
            report = application.validate_project(ok_path, application.Context(Resolver(())))
            self.assertTrue(report.require("valid"))

            widen_wired = replace(
                widen_unwired,
                pages=(
                    replace(
                        widen_unwired.pages[0],
                        wires=(
                            Wire((Point(D(0), D(0)), Point(D(10), D(0))), bus=True, name="D[2..0]"),
                        ),
                    ),
                ),
            )
            bad_path = self._write_project(root / "widen_wired", widen_wired, board)
            with self.assertRaises(PlainEDAError) as caught_conn:
                application.validate_project(bad_path, application.Context(Resolver(())))
            self.assertEqual(
                caught_conn.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH"
            )


if __name__ == "__main__":
    unittest.main()
