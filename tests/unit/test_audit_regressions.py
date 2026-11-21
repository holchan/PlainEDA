"""Permanent regression tests for Board audit, rectangle predicate, and shared Ref fixes."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda import application
from plaineda.board import model as bm
from plaineda.board import source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.native.allegro.board.audit import NativeObject, Observation, differences
from plaineda.native.allegro.board.drawing import _rectangle_bounds
from plaineda.native.allegro.board.routing import plan as routing_plan
from plaineda.native.capture.flat import (
    Observation as FlatObservation,
)
from plaineda.native.capture.flat import (
    Occurrence,
)
from plaineda.native.capture.flat import (
    Pin as FlatPin,
)
from plaineda.native.capture.flat import (
    verify as flat_verify,
)
from plaineda.native.capture.topology import (
    NativePin,
    NativeWire,
)
from plaineda.native.capture.topology import (
    Observation as DboObservation,
)
from plaineda.native.capture.topology import (
    verify as dbo_verify,
)
from plaineda.schematic import hierarchy
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import write_sources as write_schematic_sources
from plaineda.schematic.model import Alias, Instance, Page, Schematic, Wire, primitive_for
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.fixtures.board_connections import routed_component_board
from tests.support import temporary_directory
from tests.unit.test_project_cross_domain import (
    ProjectCrossDomainValidationTests,
    _matched_schematic,
    _resistor_symbol,
)


class AuditBoardRegressionTests(unittest.TestCase):
    def test_audit_decimal_comparison_is_exact_and_context_independent(self):
        p1 = D("1.00000000000000000000000000001")
        p2 = D("1.00000000000000000000000000002")
        a = Observation(
            "mm",
            "BOARD",
            (NativeObject("design", "", Table((("objType", "design"), ("precise", p1)))),),
            Table(),
            Table(),
        )
        b = Observation(
            "mm",
            "BOARD",
            (NativeObject("design", "", Table((("objType", "design"), ("precise", p2)))),),
            Table(),
            Table(),
        )
        with localcontext() as ctx:
            ctx.prec = 10
            self.assertTrue(differences(a, b))

    def test_degenerate_rectangle_is_not_recognized_as_filled_rectangle(self):
        retracing = GeometryPath(
            (
                Line(Point(D(0), D(0)), Point(D(1), D(0))),
                Line(Point(D(1), D(0)), Point(D(0), D(0))),
                Line(Point(D(0), D(0)), Point(D(0), D(1))),
                Line(Point(D(0), D(1)), Point(D(0), D(0))),
            ),
            closed=True,
        )
        self.assertIsNone(_rectangle_bounds(retracing))

    def test_shared_ref_attachment_mutation_rejected_and_portable_refs_rebased(self):
        with temporary_directory() as root:
            assets = root / "assets"
            assets.mkdir()
            (assets / "ext.bin").write_bytes(b"ORIGINAL")
            (assets / "design.toml").write_text(
                'schema = "plaineda/board-design/1"\norigin = [1, 2]\n', encoding="utf-8"
            )
            src_dir = root / "src"
            src_dir.mkdir()
            board_toml = src_dir / "board.toml"
            board_toml.write_text(
                'schema = "plaineda/board/1"\n'
                'id = "b1"\nname = "B1"\nunits = "mm"\naccuracy = 4\n'
                'design = { ref = "../assets/design.toml", schema = "plaineda/board-design/1" }\n'
                "[[attachments]]\n"
                'name = "note"\nmedia_type = "application/octet-stream"\n'
                'ref = "../assets/ext.bin"\n',
                encoding="utf-8",
            )
            loaded = source.load(board_toml, SourceGraph(portable=True)).value
            out_path = root / "out" / "board.toml"
            source.write_source(loaded, out_path)
            reopened = source.load(out_path, SourceGraph(portable=True)).value
            self.assertEqual(reopened.attachments[0].payload, b"ORIGINAL")
            mutated = replace(
                loaded,
                attachments=(replace(loaded.attachments[0], payload=b"CHANGED"),),
            )
            with self.assertRaises(PlainEDAError) as caught:
                source.write_source(mutated, root / "out2" / "board.toml")
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED")


class AuditRound20AndPostHandoffTests(unittest.TestCase):
    def test_a20_01_singleton_connected_flatnet_requires_join_while_isolated_allows_empty(self):
        sym = Symbol(
            "s",
            "S",
            (
                Unit(
                    "main",
                    (View("normal", (Pin("p", "P", 0, Point(D(0), D(0)), Point(D(0), D(0))),)),),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        occs = (
            Occurrence("root", "", "main", "", "", "", False),
            Occurrence("u1", "root", "main", "Page", "U1", "", True),
        )
        pin = FlatPin("u1", 0, "P", "1", "", False)
        wired = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "Page",
                    (Instance("U1", "s", "main", Point(D(0), D(0))),),
                    (Wire((Point(D(0), D(0)), Point(D(10), D(0))), name="SIGNAL"),),
                ),
            ),
            (sym,),
        )
        flat_verify(wired, FlatObservation(occs, (pin,), (replace(pin, group="native_sig"),)))
        with self.assertRaises(PlainEDAError):
            flat_verify(wired, FlatObservation(occs, (pin,), ()))
        isolated = Schematic(
            "s",
            "S",
            (Page("p", "Page", (Instance("U1", "s", "main", Point(D(0), D(0))),)),),
            (sym,),
        )
        flat_verify(isolated, FlatObservation(occs, (pin,), ()))

    def test_a20_02_dbo_wire_checks_computed_name_and_non_group_override(self):
        symbol = Symbol(
            "s",
            "S",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (Pin("p", "P", 0, Point(D(20), D(30)), Point(D(30), D(40))),),
                            bounds=(Point(D(0), D(0)), Point(D(40), D(40))),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        value = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "Page",
                    (Instance("U1", "s", "main", Point(D(100), D(100))),),
                    (Wire((Point(D(130), D(140)), Point(D(190), D(140)))),),
                ),
            ),
            (symbol,),
        )
        pin = NativePin("main", "Page", "U1", 0, "P", "1", Point(D(130), D(140)), 1, False, True)
        wire = NativeWire(
            "main", "Page", Point(D(130), D(140)), Point(D(190), D(140)), 1, "N1", "", "N1", False
        )
        dbo_verify(value, DboObservation((pin,), (wire,)))
        for bad_wire in (
            replace(wire, computed_name="INCONSISTENT"),
            replace(wire, non_group_override=True),
        ):
            with self.subTest(bad_wire=bad_wire), self.assertRaises(PlainEDAError):
                dbo_verify(value, DboObservation((pin,), (bad_wire,)))

    def test_a20_03_04_exhaustive_bus_range_matrix_and_source_roundtrip(self):
        import re

        for a in range(6):
            for b in range(6):
                for c in range(6):
                    for d in range(6):
                        sch = Schematic(
                            "s",
                            "S",
                            (
                                Page(
                                    "p",
                                    "P",
                                    wires=(
                                        Wire(
                                            (Point(D(0), D(0)), Point(D(10), D(0))),
                                            bus=True,
                                            name=f"D[{a}..{b}]",
                                        ),
                                        Wire(
                                            (Point(D(10), D(0)), Point(D(20), D(0))),
                                            bus=True,
                                            name=f"D[{c}..{d}]",
                                        ),
                                    ),
                                ),
                            ),
                        )
                        res = compile_connectivity(sch)
                        for net in res.nets:
                            if not net.bus_members:
                                d_bits = {
                                    n.casefold()
                                    for n in net.names
                                    if re.fullmatch(r"D\d+", n, re.I)
                                }
                                self.assertLessEqual(
                                    len(d_bits), 1, f"Fused {d_bits} for D[{a}..{b}]+D[{c}..{d}]"
                                )
                            else:
                                self.assertEqual(len(net.bus_members), len(set(net.bus_members)))
        with temporary_directory() as root:
            sch = Schematic(
                "s",
                "S",
                (
                    Page(
                        "p",
                        "P",
                        wires=(
                            Wire((Point(D(0), D(0)), Point(D(10), D(0))), bus=True, name="D[3..1]"),
                            Wire(
                                (Point(D(10), D(0)), Point(D(20), D(0))), bus=True, name="D[2..0]"
                            ),
                        ),
                    ),
                ),
            )
            entry = write_schematic_sources(sch, root / "sch.toml")
            reloaded = load_schematic(entry, SourceGraph(portable=True)).value
            recompiled = compile_connectivity(reloaded)
            scalar_d = {
                frozenset(n for n in net.names if re.fullmatch(r"D\d+", n))
                for net in recompiled.nets
                if not net.bus_members
            }
            self.assertEqual(scalar_d, {frozenset((f"D{i}",)) for i in range(4)})

    def test_a20_05_06_project_rejects_distinct_symbols_and_accepts_secondary_alias(self):
        with temporary_directory() as root:
            board = routed_component_board(root / "board_fixture")
            source = _resistor_symbol()
            altered_view = replace(
                source.units[0].views[0],
                pins=tuple(
                    replace(pin, name=("NET_A", "NET_B")[i], global_=True)
                    for i, pin in enumerate(source.units[0].views[0].pins)
                ),
            )
            source = replace(source, units=(replace(source.units[0], views=(altered_view,)),))
            other = replace(source, id="resistor2", name="Other")
            dup_sch = Schematic(
                "sch",
                "Two physical occurrences",
                (
                    Page("p1", "P1", (Instance("R1", source.id, "main", Point(D(0), D(0))),)),
                    Page("p2", "P2", (Instance("R1", other.id, "main", Point(D(0), D(0))),)),
                ),
                (source, other),
            )
            proj = ProjectCrossDomainValidationTests()._write_project(root / "dup", dup_sch, board)
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(proj, application.Context(Resolver(())))
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_COMPONENT_DUPLICATE")

            matched = _matched_schematic()
            first, second = matched.pages[0].wires
            alias_sch = replace(
                matched,
                pages=(
                    replace(
                        matched.pages[0],
                        wires=(
                            replace(
                                first,
                                aliases=(
                                    Alias("NET_A", Point(D(-10), D(0))),
                                    Alias("NET_EXTRA", Point(D(-10), D(0))),
                                ),
                            ),
                            second,
                        ),
                    ),
                ),
            )

            def rename(entity):
                return replace(entity, net="NET_EXTRA") if entity.net == "NET_A" else entity

            alias_brd = replace(
                board,
                logical=bm.BoardLogical(
                    (bm.Net("NET_EXTRA", ("R1.1",)), bm.Net("NET_B", ("R1.2",)))
                ),
                routing=replace(
                    board.routing,
                    routes=tuple(map(rename, board.routing.routes)),
                    vias=tuple(map(rename, board.routing.vias)),
                ),
                copper=replace(board.copper, shapes=tuple(map(rename, board.copper.shapes))),
            )
            proj_ok = ProjectCrossDomainValidationTests()._write_project(
                root / "alias", alias_sch, alias_brd
            )
            self.assertTrue(
                application.validate_project(proj_ok, application.Context(Resolver(()))).require(
                    "valid"
                )
            )

    def test_ph01_ph02_ph03_taper_length_nonprimitive_and_page_private_symbols(self):
        with temporary_directory() as root:
            base = routed_component_board(root)
            tech = bm.BoardTechnology(
                layers=(
                    bm.Layer("TOP", bm.LayerFunction.SIGNAL),
                    bm.Layer("INT1", bm.LayerFunction.SIGNAL),
                    bm.Layer("BOTTOM", bm.LayerFunction.SIGNAL),
                ),
                stackups=(bm.Stackup("PRIMARY", ("TOP", "INT1", "BOTTOM")),),
            )

            def with_taper(length: str) -> bm.Board:
                route = bm.Route(
                    "NET_A",
                    "INT1",
                    D("0.2"),
                    (
                        bm.RouteSegment(
                            Line(Point(D(10), D(10)), Point(D(12), D(10))),
                            taper=bm.Taper(D("0.15"), D(length)),
                        ),
                    ),
                )
                return replace(
                    base,
                    technology=tech,
                    copper=bm.BoardCopper(
                        (bm.CopperShape("NET_A", "INT1", Circle(Point(D(10), D(10)), D(1))),)
                    ),
                    padstacks=(),
                    routing=bm.BoardRouting(routes=(route,), vias=()),
                )

            self.assertNotEqual(routing_plan(with_taper("0.5")), routing_plan(with_taper("1.5")))
            with self.assertRaises(PlainEDAError):
                routing_plan(with_taper("3.0"))

        unit = Unit("U", (View("normal"),))
        inst = Instance("X1", unit, "U", Point(D(0), D(0)), primitive=False)
        sch_np = Schematic("s", "S", (Page("p", "P", (inst,)),))
        self.assertFalse(primitive_for(inst, sch_np))
        with self.assertRaises(PlainEDAError):
            hierarchy.occurrence_paths(sch_np)

        first = Page(
            "p1",
            "One",
            instances=(Instance("U1", "private", "main", Point(D(0), D(0))),),
            symbols=(Symbol("private", "First", (Unit("main"),)),),
        )
        second = Page(
            "p2",
            "Two",
            instances=(Instance("U2", "private", "main", Point(D(0), D(0))),),
            symbols=(Symbol("private", "Second", (Unit("main"),)),),
        )
        sch_priv = Schematic("s", "S", (first, second))
        self.assertEqual(len(compile_connectivity(sch_priv).no_connect), 0)
        self.assertEqual(len(hierarchy.occurrence_paths(sch_priv)), 3)


if __name__ == "__main__":
    unittest.main()
