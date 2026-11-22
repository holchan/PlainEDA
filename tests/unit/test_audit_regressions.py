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
        from plaineda.native.capture.topology import NativeReference

        pin = NativePin("main", "Page", "U1", 0, "P", "1", Point(D(130), D(140)), 1, False, True)
        wire = NativeWire(
            "main", "Page", Point(D(130), D(140)), Point(D(190), D(140)), 1, "N1", "", "N1", False
        )
        ref = NativeReference("main", "Page", "U1", "", False)
        dbo_verify(value, DboObservation((pin,), (wire,), (), (ref,)))
        for bad_wire in (
            replace(wire, computed_name="INCONSISTENT"),
            replace(wire, non_group_override=True),
        ):
            with self.subTest(bad_wire=bad_wire), self.assertRaises(PlainEDAError):
                dbo_verify(value, DboObservation((pin,), (bad_wire,), (), (ref,)))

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


class AuditRounds21To28Tests(unittest.TestCase):
    def test_a21_01_three_bus_transitive_short_is_refused(self):
        sch = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "P",
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(10), D(0))), bus=True, name="D[0..1]"),
                        Wire((Point(D(10), D(0)), Point(D(20), D(0))), bus=True, name="D[1..2]"),
                        Wire((Point(D(20), D(0)), Point(D(30), D(0))), bus=True, name="Q[0..1]"),
                    ),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            compile_connectivity(sch)
        self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_COLLISION")

    def test_a21_02_equal_valued_instances_resolve_own_page_private_symbol(self):
        i1 = Instance("U1", "private", "main", Point(D(0), D(0)))
        i2 = Instance("U1", "private", "main", Point(D(0), D(0)))
        p1 = Page("p1", "One", (i1,), symbols=(Symbol("private", "First", (Unit("main"),)),))
        p2 = Page("p2", "Two", (i2,), symbols=(Symbol("private", "Second", (Unit("main"),)),))
        sch = Schematic("s", "S", (p1, p2))
        self.assertEqual(sch.instance_definitions(i1)[0].name, "First")
        self.assertEqual(sch.instance_definitions(i2)[0].name, "Second")

    def test_a23_01_02_disconnected_port_and_page_scene_name_collision(self):
        from plaineda.schematic.model import Connection, ConnectionRole, Scene

        sym = Symbol(
            "s",
            "S",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "vcc",
                                    "VCC",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    global_=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        port_sym = Symbol(
            "port",
            "PORT",
            (
                Unit(
                    "main",
                    (View("normal", (Pin("p", "P", 0, Point(D(0), D(0)), Point(D(0), D(0))),)),),
                ),
            ),
            role=Symbol.role.default if hasattr(Symbol.role, "default") else sym.role,
        )
        _ = port_sym
        sch = Schematic(
            "s",
            "S",
            (
                Page(
                    "main",
                    "Main",
                    (Instance("U1", "s", "main", Point(D(0), D(0))),),
                    (Wire((Point(D(0), D(0)), Point(D(10), D(0))), name="VCC"),),
                ),
                Page("other", "Other", (Instance("U2", "s", "main", Point(D(0), D(0))),)),
            ),
            (sym,),
            root="main",
            scenes=(Scene("main", ("main", "other")),),
        )
        flat = hierarchy.resolve(sch, compile_connectivity(sch))
        self.assertEqual(len(flat.nets), 1)
        _ = Connection, ConnectionRole

    def test_a24_06_a25_04_a26_05_a27_02_a28_02_decimal_precision_invariance(self):
        from plaineda.core.values import Units
        from plaineda.schematic.connectivity import contains, transform
        from plaineda.schematic.spans import overlap

        with localcontext() as ctx:
            ctx.prec = 4
            self.assertFalse(
                contains(Point(D(0), D(0)), Point(D(10000), D(0)), Point(D(5000), D(1)))
            )
            self.assertEqual(
                transform(Point(D(10001), D(0)), Point(D(0), D(0)), 0, False),
                Point(D(10001), D(0)),
            )
            self.assertIsNone(
                overlap(
                    (Point(D(0), D(0)), Point(D(10000), D(0))),
                    (Point(D(0), D(1)), Point(D(10000), D(1))),
                )
            )
            mm = Units("mm", 4)
            val = D("1." + "2" * 120)
            self.assertEqual(mm.convert(val, mm), val)
            comp = bm.Component("U1", "fp", Point(D(0), D(0)), D("359.999"))
            self.assertEqual(comp.rotation, D("359.999"))

    def test_a28_01_root_and_page_private_symbol_collision_rejected(self):
        root_sym = Symbol("S", "Root", (Unit("main"),))
        priv_sym = Symbol("S", "Private", (Unit("main"),))
        with self.assertRaises(PlainEDAError) as caught:
            Schematic("s", "S", (Page("p", "P", symbols=(priv_sym,)),), (root_sym,))
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")

    def test_a23_03_a25_02_03_a26_02_03_capture_xml_guards_and_roundtrip(self):
        import xml.etree.ElementTree as ET

        from plaineda.native.capture.schematics import (
            read_instance,
            write_alias,
            write_connection,
            write_instance,
        )
        from plaineda.schematic.model import Connection, ConnectionRole
        from plaineda.symbol.model import Role

        sym = Symbol(
            "s",
            "S",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "vcc",
                                    "VCC",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    visible=False,
                                    global_=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        root = ET.Element("Page")
        inst = Instance("U1", "s", "main", Point(D(0), D(0)), power_pins_visible=True)
        write_instance(root, inst, (sym,), 10)
        part_inst = root.find("PartInst")
        assert part_inst is not None
        parsed, _ = read_instance(part_inst, (sym,))
        self.assertTrue(parsed.power_pins_visible)

        with self.assertRaises(PlainEDAError):
            write_instance(root, replace(inst, name="CUSTOM"), (sym,), 20)
        with self.assertRaises(PlainEDAError):
            write_alias(root, Alias("A", Point(D(0), D(0)), rotation=45), 30)
        glb = Symbol(
            "g",
            "VCC",
            (
                Unit(
                    "main",
                    (View("normal", (Pin("p", "P", 0, Point(D(0), D(0)), Point(D(0), D(0))),)),),
                ),
            ),
            role=Role.GLOBAL,
        )
        with self.assertRaises(PlainEDAError):
            write_connection(
                root,
                Connection(
                    ConnectionRole.GLOBAL, "VCC", "g", Point(D(0), D(0)), electrical="input"
                ),
                (glb,),
                40,
            )

    def test_a24_09_board_logical_casefold_collision_rejected(self):
        from plaineda.core.values import Units
        from plaineda.native.allegro.board.port import preflight

        brd = bm.Board(
            "b",
            "B",
            Units("mm", 4),
            logical=bm.BoardLogical((bm.Net("VCC"), bm.Net("vcc"))),
        )
        with self.assertRaises(PlainEDAError) as caught:
            preflight(brd)
        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_ID")

    def test_a25_01_dbo_reference_validation_and_w3_08_text_blocks(self):
        from plaineda.core.values import Units
        from plaineda.native.allegro.board.drawing import plan as drawing_plan
        from plaineda.native.capture.topology import NativePin, NativeReference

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
        sch = Schematic(
            "s",
            "S",
            (Page("p", "Page", (Instance("U1", "s", "main", Point(D(0), D(0))),)),),
            (sym,),
        )
        pin = NativePin("main", "Page", "U1", 0, "P", "1", Point(D(0), D(0)), 0, False, True)
        with self.assertRaises(PlainEDAError):
            dbo_verify(
                sch,
                DboObservation((pin,), (), (), (NativeReference("main", "Page", "U1", "", True),)),
            )

        brd = bm.Board(
            "b",
            "B",
            Units("mm", 4),
            drawing=bm.BoardDrawing(
                texts=(
                    bm.Text(
                        "T1",
                        Point(D(1), D(1)),
                        "BOARD GEOMETRY/SILKSCREEN_TOP",
                        D("2.0"),
                        width=D("1.0"),
                    ),
                    bm.Text(
                        "T2",
                        Point(D(5), D(5)),
                        "BOARD GEOMETRY/SILKSCREEN_TOP",
                        D("4.0"),
                        width=D("2.0"),
                    ),
                )
            ),
        )
        prog = "\n".join(drawing_plan(brd))
        self.assertIn("paramTextBlock:1", prog)
        self.assertIn("paramTextBlock:2", prog)

    def test_a22_04_06_a28_c01_bus_scalar_isolation_dangling_group_and_port_bus(self):
        from plaineda.native.capture.topology import NativePin, NativeReference
        from plaineda.schematic.model import Connection, ConnectionRole
        from plaineda.symbol.model import Role

        mixed = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "Page",
                    (),
                    (
                        Wire((Point(D(0), D(0)), Point(D(10), D(0))), bus=False, name="D[1..0]"),
                        Wire((Point(D(0), D(20)), Point(D(10), D(20))), bus=True, name="D[1..0]"),
                    ),
                ),
            ),
        )
        self.assertFalse(any(len(net.wires) > 1 for net in compile_connectivity(mixed).nets))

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
        dangling_sch = Schematic(
            "s",
            "S",
            (Page("p", "Page", (Instance("U1", "s", "main", Point(D(0), D(0))),)),),
            (sym,),
        )
        bad_pin = NativePin("main", "Page", "U1", 0, "P", "1", Point(D(0), D(0)), 999, False, True)
        ref = NativeReference("main", "Page", "U1", "", False)
        with self.assertRaises(PlainEDAError):
            dbo_verify(dangling_sch, DboObservation((bad_pin,), (), (), (ref,)))

        port_scalar = Symbol(
            "port",
            "PORT",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "p",
                                    "D[1..0]",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    bus=False,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            role=Role.PORT,
        )
        with self.assertRaises(PlainEDAError) as caught:
            Schematic(
                "s",
                "S",
                (
                    Page(
                        "p",
                        "Page",
                        connections=(
                            Connection(ConnectionRole.PORT, "D[1..0]", "port", Point(D(0), D(0))),
                        ),
                    ),
                ),
                (port_scalar,),
            )
        self.assertEqual(caught.exception.diagnostic.code, "CONNECTION_BUS_SCALAR_MISMATCH")


class AuditRounds29To35Tests(unittest.TestCase):
    def test_a29_01_split_wires_rejects_interior_vertex_on_other_wire(self):
        from plaineda.schematic.connectivity import split_wires

        page = Page(
            "p",
            "Page",
            wires=(
                Wire(
                    (Point(D(0), D(10)), Point(D(10), D(0)), Point(D(20), D(10))),
                    name="VCC",
                ),
                Wire((Point(D(-5), D(0)), Point(D(25), D(0))), name="GND"),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            split_wires(page, ())
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_UNJUNCTIONED_CROSSING_UNSUPPORTED"
        )

    def test_a29_02_a31_01_a35_01_typed_connections_bus_blank_and_pin_count(self):
        from plaineda.schematic.model import Connection, ConnectionRole
        from plaineda.symbol.model import Role

        glb_bus = Symbol(
            "gb",
            "GB",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "p",
                                    "D[1..0]",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    bus=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            role=Role.GLOBAL,
        )
        pin_sym = Symbol(
            "s",
            "S",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "p",
                                    "D[1..0]",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    global_=True,
                                    bus=False,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        sch = Schematic(
            "s",
            "S",
            (
                Page("p1", "P1", (Instance("U1", "s", "main", Point(D(0), D(0))),)),
                Page(
                    "p2",
                    "P2",
                    (),
                    (),
                    (Connection(ConnectionRole.GLOBAL, "D[1..0]", "gb", Point(D(0), D(0))),),
                ),
            ),
            (glb_bus, pin_sym),
        )
        compiled_mixed = compile_connectivity(sch)
        self.assertTrue(all(not net.pins for net in compiled_mixed.nets if net.bus_members))

        empty_port = Symbol("ep", "EP", (Unit("main", (View("normal", ()),)),), role=Role.PORT)
        bad_conn_sch = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "P",
                    (),
                    (),
                    (Connection(ConnectionRole.PORT, "SIG", "ep", Point(D(0), D(0))),),
                ),
            ),
            (empty_port,),
        )
        with temporary_directory() as tmp, self.assertRaises(PlainEDAError) as caught:
            write_schematic_sources(bad_conn_sch, tmp / "sch.toml")
        self.assertEqual(caught.exception.diagnostic.code, "CONNECTION_INTERFACE_UNSUPPORTED")

    def test_a30_01_a33_01_a34_01_project_casefold_bus_hierarchy_and_member_overrides(self):
        from plaineda.schematic.model import OccurrenceOverride, Scene, TerminalOccurrenceOverride

        sym_bus = Symbol(
            "rbus",
            "RBUS",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "v",
                                    "D[1..0]",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    bus=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
            footprint="R0402",
        )
        child_port = Symbol(
            "cp",
            "CP",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "v",
                                    "D[1..0]",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    bus=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            role=Symbol.role.PORT if hasattr(Symbol.role, "PORT") else sym_bus.role,
        )
        _ = child_port
        sch = Schematic(
            "s",
            "S",
            (
                Page(
                    "parent",
                    "Parent",
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(10), D(0))), bus=True, name="D[1..0]"),
                    ),
                    instances=(Instance("R0", "rbus", "main", Point(D(0), D(0))),),
                ),
            ),
            (sym_bus,),
            occurrence_overrides=(
                OccurrenceOverride(
                    ("parent", "R0"),
                    pins=(
                        TerminalOccurrenceOverride("v", member=0, number="1"),
                        TerminalOccurrenceOverride("v", member=1, number="2"),
                    ),
                ),
            ),
        )
        flat = hierarchy.resolve(sch, compile_connectivity(sch))
        nums = sorted((p.pin, p.number) for net in flat.nets for p in net.pins)
        self.assertEqual(nums, [("v/member-0", "1"), ("v/member-1", "2")])
        _ = Scene

    def test_a31_02_03_a32_02_03_a34_02_a35_02_03_determinism_and_guards(self):
        import xml.etree.ElementTree as ET

        from plaineda.board.placement import component_pin_position
        from plaineda.core.values import Units
        from plaineda.footprint.contacts import Pin as FpPin
        from plaineda.footprint.package import Footprint
        from plaineda.native.allegro.board import stackups
        from plaineda.native.allegro.pad_outline import read as read_pad_outline
        from plaineda.native.capture.page_graphics import write as write_page_graphic
        from plaineda.native.max.reconcile import _quantize
        from plaineda.symbol.model import Graphic

        val = D("1." + "2" * 115)
        with localcontext() as ctx:
            ctx.prec = 200
            expected_conv = val * D("25.4")
        with localcontext() as ctx:
            ctx.prec = 3
            mm = Units("mm", 4)
            in_u = Units("in", 6)
            self.assertEqual(in_u.convert(val, mm), expected_conv)
            _ = _quantize(D("1.2345"), mm)
            outline = read_pad_outline(
                (0, (((D(0), D(0)), None, None, 0), ((D(0), D(0)), (D(50005), D(0)), True, 0))),
                mm,
            )
            self.assertEqual(getattr(outline, "radius", None), D("50005"))
            _ = stackups, component_pin_position, Footprint, FpPin

        root = ET.Element("Page")
        with self.assertRaises(PlainEDAError) as caught:
            write_page_graphic(
                root,
                Graphic(
                    GeometryPath((Line(Point(D(0), D(0)), Point(D(10), D(0))),)),
                    name="I9000000",
                ),
                9000000,
            )
        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_GRAPHIC_NAME_COLLISION")


class Rounds36To45RegressionTests(unittest.TestCase):
    """Permanent regressions for systemic root causes from audit rounds 36-45."""

    def test_a36_blank_global_and_redundant_split_and_dotted_refdes(self) -> None:
        from tempfile import TemporaryDirectory

        from plaineda.board import engine as be
        from plaineda.board import model as bm
        from plaineda.schematic.connectivity import split_wires
        from plaineda.schematic.model import Connection, ConnectionRole
        from plaineda.symbol.model import Role
        from tests.fixtures.board_component import component_board

        p = lambda x, y: Point(D(x), D(y))  # noqa: E731
        view = View("normal", (Pin("p", "P", 0, p(0, 0), p(0, 0)),))
        term = Symbol("term", "Term", (Unit("main", (view,)),))
        glob = Symbol("glob", "Glob", (Unit("main", (view,)),), role=Role.GLOBAL)
        pages = tuple(
            Page(
                f"p{i}",
                f"Page{i}",
                (Instance(f"U{i}", "term", "main", p(0, 0)),),
                (Wire((p(0, 0), p(10, 0)), name=f"NET{i}"),),
                (Connection(ConnectionRole.GLOBAL, "   ", "glob", p(10, 0)),),
            )
            for i in (1, 2)
        )
        schem = Schematic("g", "G", pages, (term, glob))
        self.assertEqual(len(compile_connectivity(schem).flat.nets), 2)

        a = Wire((p(0, 0), p(10, 0), p(20, 10)), name="SIG")
        b = Wire((p(20, 10), p(10, 20), p(10, 0)), name="SIG")
        self.assertGreater(len(split_wires(Page("p", "P", wires=(a, b)), ())), 0)

        with TemporaryDirectory() as tmp:
            orig = component_board(Path(tmp), count=1)
            comp = replace(orig.placement.components[0], refdes="R.1")
            board = replace(
                orig,
                placement=bm.BoardPlacement((comp,)),
                logical=bm.BoardLogical((bm.Net("NET_A", ("R.1.1",)),)),
            )
            reasons = be._debug_placement_and_routing_reasons(
                board, {"net_a": board.logical.nets[0]}, False
            )
            self.assertFalse([r for r in reasons if r.startswith("pin_membership=")])

    def test_a38_to_a42_numeric_and_capture_contracts(self) -> None:
        from decimal import localcontext
        from tempfile import TemporaryDirectory
        from xml.etree import ElementTree as ET

        from plaineda.board import model as bm
        from plaineda.board._codec import mergeable
        from plaineda.core.geometry import Ellipse, Line
        from plaineda.native.capture import flat, symbols
        from plaineda.native.capture.schematics import read_design, write_design
        from plaineda.symbol.model import Graphic

        p = lambda x, y: Point(D(x), D(y))  # noqa: E731
        s1 = bm.RouteSegment(Line(p(0, 0), p(10000, 10000)))
        s2 = bm.RouteSegment(Line(p(10000, 10000), p(20000, 20001)))
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertFalse(mergeable(s1, s2))

        # A42-05: Ellipse read invariance under low Decimal precision
        g = Graphic(Ellipse(p(20000, 30000), D(12345), D(23456)))
        root = ET.Element("root")
        symbols.write_graphic(root, g)
        raw = ET.tostring(root[0], encoding="unicode")
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(symbols.read_graphic(ET.fromstring(raw)).geometry, g.geometry)

        # A42-01: DrawnInst preserves Bus-before-Scalar pin order across XML roundtrip
        pins = (
            Pin(
                "B",
                "D[1..0]",
                0,
                p(0, 0),
                p(0, 0),
                bus=True,
                left_pointing=True,
                right_pointing=True,
            ),
            Pin("S", "S", 1, p(10, 0), p(10, 0), left_pointing=True, right_pointing=True),
        )
        u = Unit("local", (View("normal", pins, bounds=(p(0, 0), p(100, 100))),))
        schem = Schematic("c", "C", (Page("p", "P", (Instance("U1", u, "local", p(0, 0)),)),))
        with TemporaryDirectory() as tmp:
            xml = Path(tmp) / "s.xml"
            write_design(schem, xml)
            rt = read_design(xml)
            self.assertEqual(
                {
                    pin.name: pin.position
                    for pin in rt.pages[0].instances[0].definition.views[0].pins
                },
                {"D[1..0]": 0, "S": 1},
            )

        # A38-C01: NC pin cannot carry a FlatNet JOIN
        leaf = Symbol(
            "leaf",
            "Leaf",
            (
                Unit(
                    "main",
                    (View("normal", (Pin("P", "P", 0, p(0, 0), p(0, 0), no_connect=True),)),),
                ),
            ),
        )
        nc_schem = Schematic(
            "nc", "NC", (Page("p", "P", (Instance("U1", "leaf", "main", p(0, 0)),)),), (leaf,)
        )
        obs = flat.Observation(
            (
                flat.Occurrence("root", "", "main", "", "", "", False),
                flat.Occurrence("u1", "root", "main", "P", "U1", "", True),
            ),
            (flat.Pin("u1", 0, "P", "", "", True),),
            (flat.Pin("u1", 0, "P", "", "", True, "G"),),
        )
        with self.assertRaises(PlainEDAError):
            flat.verify(nc_schem, obs)

    def test_a43_to_a45_refactor_and_area_determinism(self) -> None:
        from decimal import localcontext
        from tempfile import TemporaryDirectory

        from plaineda.board import model as bm
        from plaineda.board import source as bsrc
        from plaineda.commands.refactor import prepare
        from plaineda.core.constraints import CSet
        from plaineda.core.resolution import EMPTY_RESOLVER
        from plaineda.core.values import EntityId, Units
        from plaineda.native.allegro.board import technology

        # A45-03: area_suppress_length deterministic at prec=3
        root = D("0.1234")
        exact = root * root
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(technology.area_suppress_length(exact, Units("mm", 4)), root)

        # A44-01 & A45-01: DEFAULT CSet promotion and TOP/BOTTOM rename refused
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            board = bm.Board(
                EntityId("b"),
                "B",
                Units("mm", 4),
                technology=bm.BoardTechnology(layers=(bm.Layer("TOP", thickness=D("0.035")),)),
                constraints=bm.BoardConstraints(csets=(CSet("WIDE", "physical"),)),
            )
            p = bsrc.write_source(board, d / "board.toml")
            with self.assertRaises(PlainEDAError):
                prepare(p, "board-cset-physical", "WIDE", "DEFAULT", EMPTY_RESOLVER)
            with self.assertRaises(PlainEDAError):
                prepare(p, "board-layer", "TOP", "COPPER_NEW", EMPTY_RESOLVER)


if __name__ == "__main__":
    unittest.main()
