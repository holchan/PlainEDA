"""Unit tests for Board routing (arcs, widths, internal layers, tapers/fillets),
drawing, XNet, and NoConnect.
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.comparison import compare
from plaineda.board.ports import BoardBuildPlan
from plaineda.board.validation import validate as validate_board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.values import EntityId, Units
from plaineda.native.allegro.board import components, connections, drawing, routing
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.board.port import preflight as native_preflight
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.fixtures.board_connections import routed_component_board
from tests.support import temporary_directory


def P(x: str, y: str) -> Point:
    return Point(D(x), D(y))


class BoardRoutingExtendedTests(unittest.TestCase):
    def test_arc_variable_widths_internal_layer_and_tapers_fillets_plan_and_read(self):
        with temporary_directory() as root:
            base = routed_component_board(root)
            tech = m.BoardTechnology(
                layers=(
                    m.Layer("TOP", m.LayerFunction.SIGNAL),
                    m.Layer("INT1", m.LayerFunction.SIGNAL),
                    m.Layer("BOTTOM", m.LayerFunction.SIGNAL),
                ),
                stackups=(
                    m.Stackup(
                        "PRIMARY",
                        ("TOP", "INT1", "BOTTOM"),
                    ),
                ),
            )
            route = m.Route(
                "NET_A",
                "INT1",
                D("0.2"),
                (
                    m.RouteSegment(
                        Line(P("10", "10"), P("12", "10")),
                        taper=m.Taper(D("0.15"), D("0.5")),
                    ),
                    m.RouteSegment(
                        Arc(P("12", "10"), P("14", "12"), P("12", "12"), clockwise=False),
                        width=D("0.3"),
                        static_fillet=m.StaticFillet(D("0.25")),
                    ),
                ),
                dynamic_fillet=m.DynamicFilletPolicy(enabled=True),
            )
            board = replace(
                base,
                technology=tech,
                copper=m.BoardCopper(
                    (
                        m.CopperShape(
                            "NET_A",
                            "INT1",
                            Circle(P("10", "10"), D("1")),
                        ),
                    )
                ),
                padstacks=(),
                routing=m.BoardRouting(routes=(route,), vias=()),
            )
            program = "\n".join(routing.plan(board))
            self.assertIn("axlPathArcCenter", program)
            self.assertIn('"ETCH/INT1"', program)
            self.assertIn("0.3", program)
            self.assertIn("axlDBCreateFillet", program)
            self.assertIn('"DYNAMIC_FILLET" t', program)

            # Verify read() roundtrip for arc, variable width, internal layer, taper, fillet
            net_obj = NativeObject(
                "net-a", Fields.from_native(("objType", "net", "name", "NET_A")), None
            )
            seg0 = NativeObject(
                "seg-0",
                Fields.from_native(
                    (
                        "objType",
                        "line",
                        "startEnd",
                        ((D("10"), D("10")), (D("12"), D("10"))),
                        "width",
                        D("0.2"),
                        "taperEndWidth",
                        D("0.15"),
                        "taperLength",
                        D("0.5"),
                    )
                ),
                None,
            )
            seg1 = NativeObject(
                "seg-1",
                Fields.from_native(
                    (
                        "objType",
                        "arc",
                        "isCircle",
                        False,
                        "startEnd",
                        ((D("12"), D("10")), (D("14"), D("12"))),
                        "xy",
                        (D("12"), D("12")),
                        "isClockwise",
                        False,
                        "width",
                        D("0.3"),
                        "filletRadius",
                        D("0.25"),
                    )
                ),
                None,
            )
            path_obj = NativeObject(
                "route-0",
                Fields.from_native(
                    (
                        "objType",
                        "path",
                        "layer",
                        "ETCH/INT1",
                        "isEtch",
                        True,
                        "net",
                        Foreign("net-a"),
                        "segments",
                        (Foreign("seg-0"), Foreign("seg-1")),
                    )
                ),
                (("DYNAMIC_FILLET", True),),
            )
            observed = Observation(
                "design",
                ("LAYOUT", "BOARD"),
                (
                    NativeObject(
                        "design",
                        Fields.from_native(
                            (
                                "objType",
                                "design",
                                "units",
                                "millimeters",
                                "accuracy",
                                4,
                                "nets",
                                (Foreign("net-a"),),
                            )
                        ),
                        None,
                    ),
                    net_obj,
                    path_obj,
                    seg0,
                    seg1,
                    NativeObject(
                        "xs-top",
                        Fields.from_native(
                            ("objType", "xsection", "name", "TOP", "layerType", "CONDUCTOR")
                        ),
                        None,
                    ),
                    NativeObject(
                        "xs-int1",
                        Fields.from_native(
                            ("objType", "xsection", "name", "INT1", "layerType", "CONDUCTOR")
                        ),
                        None,
                    ),
                    NativeObject(
                        "xs-bottom",
                        Fields.from_native(
                            ("objType", "xsection", "name", "BOTTOM", "layerType", "CONDUCTOR")
                        ),
                        None,
                    ),
                ),
                (("paramDesign", Fields.from_native(("units", "millimeters", "accuracy", 4))),),
                (),
                (
                    (
                        "board_stackups",
                        (
                            (
                                "PRIMARY",
                                (Foreign("xs-top"), Foreign("xs-int1"), Foreign("xs-bottom")),
                            ),
                        ),
                    ),
                    ("board_zone_index", ()),
                ),
            )
            read_back = routing.read(observed)
            self.assertEqual(len(read_back.routing.routes), 1)
            rb = read_back.routing.routes[0]
            self.assertEqual(rb.layer, "INT1")
            self.assertEqual(rb.width, D("0.2"))
            self.assertIsInstance(rb.segments[1].geometry, Arc)
            self.assertEqual(rb.segments[1].width, D("0.3"))
            self.assertEqual(rb.segments[0].taper, m.Taper(D("0.15"), D("0.5")))
            self.assertEqual(rb.segments[1].static_fillet, m.StaticFillet(D("0.25")))
            self.assertEqual(rb.dynamic_fillet, m.DynamicFilletPolicy(enabled=True))


class BoardDrawingExtendedTests(unittest.TestCase):
    def test_multiple_drawings_shapes_keepouts_and_texts_plan_and_read(self):
        rect = GeometryPath(
            (
                Line(P("0", "0"), P("50", "0")),
                Line(P("50", "0"), P("50", "40")),
                Line(P("50", "40"), P("0", "40")),
                Line(P("0", "40"), P("0", "0")),
            ),
            closed=True,
        )
        silk_arc = GeometryPath(
            (Arc(P("10", "10"), P("15", "15"), P("10", "15"), clockwise=False),)
        )
        circle_draw = Circle(P("25", "20"), D("3"))
        keepout = GeometryPath(
            (
                Line(P("5", "5"), P("10", "5")),
                Line(P("10", "5"), P("10", "10")),
                Line(P("10", "10"), P("5", "10")),
                Line(P("5", "10"), P("5", "5")),
            ),
            closed=True,
        )
        board = m.Board(
            EntityId("multi-drawing"),
            "Multi Drawing",
            Units("mm", 4),
            drawing=m.BoardDrawing(
                geometry=(
                    m.Drawing(
                        m.MechanicalRole.DESIGN_OUTLINE, rect, "BOARD GEOMETRY/DESIGN_OUTLINE"
                    ),
                    m.Drawing(
                        m.MechanicalRole.DRAWING,
                        silk_arc,
                        "BOARD GEOMETRY/SILKSCREEN_TOP",
                        D("0.15"),
                    ),
                    m.Drawing(
                        m.MechanicalRole.DRAWING,
                        circle_draw,
                        "BOARD GEOMETRY/ASSEMBLY_TOP",
                        D("0.1"),
                    ),
                    m.Drawing(m.MechanicalRole.ROUTE_KEEPOUT, keepout, "ROUTE KEEPOUT/TOP"),
                ),
                texts=(
                    m.Text(
                        "REV A",
                        P("5", "35"),
                        "BOARD GEOMETRY/SILKSCREEN_TOP",
                        D("1.2"),
                        rotation=D("90"),
                    ),
                ),
            ),
        )
        program = "\n".join(drawing.plan(board))
        self.assertIn("axlDBCreateRectangle", program)
        self.assertIn("axlPathArcCenter", program)
        self.assertIn("axlDBCreateCircle", program)
        self.assertIn('"ROUTE KEEPOUT/TOP"', program)
        self.assertIn("axlDBCreateText", program)
        self.assertIn('"REV A"', program)


class BoardXNetAndNoConnectTests(unittest.TestCase):
    def test_uncharacterized_xnets_refuse_before_native_resource_materialization(self):
        with temporary_directory() as root:
            base = routed_component_board(root / "inputs")
            for bridges in ((), ("R1.1", "R1.2")):
                board = replace(
                    base,
                    logical=replace(
                        base.logical, xnets=(m.XNet("PATH", ("NET_A", "NET_B"), bridges),)
                    ),
                )
                runtime = Mock()
                adapter = AllegroBoardPort(runtime)
                operations = (
                    partial(native_preflight, board),
                    partial(routing.plan, board),
                    partial(
                        adapter.materialize, BoardBuildPlan(board, "test", ()), root / "native"
                    ),
                )
                with patch("plaineda.native.allegro.board.port.components.resources") as resources:
                    for ordinal, operation in enumerate(operations):
                        with self.subTest(bridges=bridges, operation=ordinal):
                            with self.assertRaises(PlainEDAError) as caught:
                                operation()
                            self.assertEqual(
                                caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE"
                            )
                            self.assertIn("XNets", caught.exception.diagnostic.message)
                    resources.assert_not_called()
                    runtime.run.assert_not_called()

    def test_xnet_source_order_survives_relocation_and_remains_comparable(self):
        with temporary_directory() as root:
            base = routed_component_board(root / "inputs")
            relation = m.XNet("PATH", ("NET_B", "NET_C", "NET_A"), ("R1.2", "R1.1"))
            board = replace(
                base,
                logical=replace(
                    base.logical, nets=(*base.logical.nets, m.Net("NET_C")), xnets=(relation,)
                ),
            )
            source.write_source(board, root / "first/board.toml")
            (root / "inputs").rename(root / "unavailable-inputs")
            (root / "first").rename(root / "relocated")
            restored = source.load(root / "relocated/board.toml").value
            self.assertEqual(restored.logical.xnets, (relation,))
            self.assertEqual(compare(restored, restored), ())
            with self.assertRaises(PlainEDAError) as caught:
                native_preflight(restored)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE")
            self.assertIn("XNets", caught.exception.diagnostic.message)
            for field, sequence in (
                ("nets", ("NET_B", "NET_A", "NET_C")),
                ("bridge_pins", ("R1.1", "R1.2")),
            ):
                with self.subTest(field=field):
                    changed = replace(relation, **{field: sequence})
                    other = replace(restored, logical=replace(restored.logical, xnets=(changed,)))
                    self.assertTrue(compare(restored, other))
            source.write_source(restored, root / "second/board.toml")
            self.assertEqual(
                {
                    p.relative_to(root / "relocated"): p.read_bytes()
                    for p in (root / "relocated").rglob("*.toml")
                },
                {
                    p.relative_to(root / "second"): p.read_bytes()
                    for p in (root / "second").rglob("*.toml")
                },
            )

    def test_xnet_validation_plan_read_and_comparison(self):
        with temporary_directory() as root:
            base = routed_component_board(root)
            xnet_ab = m.XNet("XNET_AB", ("NET_B", "NET_A"), ("R1.2", "R1.1"))
            board = replace(
                base,
                logical=replace(base.logical, xnets=(xnet_ab,)),
            )
            validate_board(board)
            program = "\n".join(connections.xnets_plan(board))
            self.assertIn('(axlDBCreateGroup "XNET_AB" "xnet"', program)
            self.assertIn('(list "SIGNAL_MODEL" "XNET_AB")', program)

            reordered = replace(
                base,
                logical=replace(
                    base.logical,
                    xnets=(m.XNet("XNET_AB", ("NET_A", "NET_B"), ("R1.1", "R1.2")),),
                ),
            )
            self.assertTrue(compare(board, reordered))

            # Overlapping XNet nets are refused
            with self.assertRaises(PlainEDAError) as caught:
                overlapping = replace(
                    base,
                    logical=replace(
                        base.logical,
                        xnets=(xnet_ab, m.XNet("XNET_2", ("NET_A",))),
                    ),
                )
                validate_board(overlapping)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_OVERLAPPING_XNET")

            # read_xnets reconstructs XNet from native observation
            net_a = NativeObject(
                "net-a", Fields.from_native(("objType", "net", "name", "NET_A")), None
            )
            net_b = NativeObject(
                "net-b", Fields.from_native(("objType", "net", "name", "NET_B")), None
            )
            xnet_grp = NativeObject(
                "grp-xnet",
                Fields.from_native(
                    (
                        "objType",
                        "group",
                        "type",
                        "XNET",
                        "name",
                        "XNET_AB",
                        "groupMembers",
                        (Foreign("net-a"), Foreign("net-b")),
                    )
                ),
                None,
            )
            obs = Observation(
                "design",
                ("LAYOUT", "BOARD"),
                (
                    NativeObject(
                        "design",
                        Fields.from_native(("objType", "design", "groups", (Foreign("grp-xnet"),))),
                        None,
                    ),
                    net_a,
                    net_b,
                    xnet_grp,
                ),
                (("paramDesign", Fields.from_native(("units", "millimeters", "accuracy", 4))),),
                (),
            )
            self.assertEqual(
                connections.read_xnets(obs),
                (m.XNet("XNET_AB", ("NET_A", "NET_B")),),
            )

    def test_no_connect_validation_plan_and_read(self):
        with temporary_directory() as root:
            base = routed_component_board(root)
            # Assign pin 2 of R1 to no_connect=True (removing it from NET_B)
            net_b_cleared = m.Net("NET_B", ())
            r1 = replace(
                base.placement.components[0], pin_overrides=(m.PinOverride("2", no_connect=True),)
            )
            board = replace(
                base,
                logical=replace(base.logical, nets=(base.logical.nets[0], net_b_cleared)),
                placement=m.BoardPlacement((r1,)),
            )
            validate_board(board)
            program = "\n".join(components.pin_assignments_plan(board))
            self.assertIn('"NO_DRC" t', program)
            self.assertIn('(axlDBAssignNet (pedaBoardPin "R1" "2") nil)', program)

            # Contradictory no_connect=True on a pin still in a net is refused
            with self.assertRaises(PlainEDAError) as caught:
                contradictory = replace(board, logical=base.logical)
                validate_board(contradictory)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_CONTRADICTORY_NO_CONNECT")

            # read_no_connect detects NO_DRC property
            pin_obj = NativeObject(
                "pin-2",
                Fields.from_native(("objType", "pin", "name", "R0402_PAD", "isExploded", False)),
                (("NO_DRC", True),),
            )
            self.assertTrue(components.read_no_connect(pin_obj))


class BoardNativeBoundaryTests(unittest.TestCase):
    def test_eight_layer_stackup_and_netless_etch_shape_boundary(self):
        from plaineda.native.allegro.board import stackups

        tech = m.BoardTechnology(
            layers=(
                m.Layer("TOP", m.LayerFunction.SIGNAL),
                m.Layer("INT1", m.LayerFunction.SIGNAL),
                m.Layer("INT2", m.LayerFunction.PLANE),
                m.Layer("INT3", m.LayerFunction.SIGNAL),
                m.Layer("INT4", m.LayerFunction.PLANE),
                m.Layer("INT5", m.LayerFunction.SIGNAL),
                m.Layer("INT6", m.LayerFunction.PLANE),
                m.Layer("BOTTOM", m.LayerFunction.SIGNAL),
            ),
            stackups=(
                m.Stackup(
                    "PRIMARY",
                    ("TOP", "INT1", "INT2", "INT3", "INT4", "INT5", "INT6", "BOTTOM"),
                ),
            ),
        )
        stackups.validate(tech)

        from plaineda.native.allegro.board import drawing

        shape_obj = NativeObject(
            "etch-shape",
            Fields.from_native(
                (
                    "objType",
                    "shape",
                    "layer",
                    "ETCH/TOP",
                    "isEtch",
                    True,
                    "net",
                    None,
                    "parent",
                    None,
                    "voids",
                    None,
                    "isBoundary",
                    True,
                    "segments",
                    (Foreign("circle"),),
                )
            ),
            None,
        )
        obs = Observation(
            "design",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "design",
                    Fields.from_native(("objType", "design", "groups", ())),
                    None,
                ),
                shape_obj,
                NativeObject(
                    "circle",
                    Fields.from_native(
                        (
                            "objType",
                            "arc",
                            "parent",
                            Foreign("etch-shape"),
                            "isCircle",
                            True,
                            "xy",
                            (D("5"), D("5")),
                            "radius",
                            D("1"),
                        )
                    ),
                    None,
                ),
            ),
            (("paramDesign", Fields.from_native(("units", "millimeters", "accuracy", 4))),),
            (),
            (("drawing_paths", ()),),
        )
        flash = NativeObject(
            "flash", Fields.from_native(("objType", "symdef", "type", "FLASH")), None
        )
        flash_shape = replace(
            shape_obj,
            attributes=Fields.from_native(
                (
                    "objType",
                    "shape",
                    "layer",
                    "ETCH/TOP",
                    "parent",
                    Foreign("flash"),
                    "net",
                    None,
                    "voids",
                    None,
                    "fill",
                    True,
                )
            ),
        )
        flash_observation = replace(obs, objects=(obs.object("design"), flash, flash_shape))
        with (
            patch.object(stackups, "read", return_value=tech),
            self.assertRaises(PlainEDAError) as caught,
        ):
            routing.read(flash_observation)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE")
        self.assertEqual(caught.exception.diagnostic.location, "etch-shape")
        self.assertIn("no explicit native named-net membership", str(caught.exception))
        self.assertEqual(drawing.read(flash_observation, Units("mm", 4)).geometry, ())
        read_drawing = drawing.read(obs, Units("mm", 4), allow_multisegment=True)
        self.assertEqual(len(read_drawing.geometry), 1)
        self.assertEqual(read_drawing.geometry[0].layer, "ETCH/TOP")
        self.assertEqual(read_drawing.geometry[0].geometry, Circle(P("5", "5"), D("1")))

    def test_board_preflight_and_conversion_reject_unrepresentable_inputs(self):
        from plaineda.board.unit_conversion import convert_board_units
        from plaineda.native.allegro.board import port as board_port
        from plaineda.native.allegro.board import technology
        from tests.fixtures.board_vias import via_board

        base = m.Board(EntityId("b"), "B", Units("mm", 4))
        text_a = replace(
            base,
            drawing=m.BoardDrawing(
                texts=(
                    m.Text(
                        "N", P("10", "10"), "BOARD GEOMETRY/SILKSCREEN_TOP", D("1"), width=D("0.1")
                    ),
                )
            ),
        )
        text_b = replace(
            base,
            drawing=m.BoardDrawing(
                texts=(
                    m.Text(
                        "N", P("10", "10"), "BOARD GEOMETRY/SILKSCREEN_TOP", D("2"), width=D("0.4")
                    ),
                )
            ),
        )
        self.assertNotEqual(drawing.plan(text_a), drawing.plan(text_b))

        for angle in ("20.9", "-2.5"):
            with self.assertRaises(PlainEDAError):
                technology.validate(
                    m.BoardTechnology(custom_smooth=m.SmoothSettings(minimum_angle=D(angle))),
                    geometry=False,
                    units=base.units,
                )
        with self.assertRaises(PlainEDAError):
            technology.validate(
                m.BoardTechnology(layers=(m.Layer("TOP", coupling=D("2")),)),
                geometry=False,
                units=base.units,
            )
        with self.assertRaises(PlainEDAError):
            technology.validate(
                m.BoardTechnology(materials=(m.Material("M1", dielectric_constant=D("4.2")),)),
                geometry=False,
                units=base.units,
            )
        keepout_rect = GeometryPath(
            (
                Line(P("0", "0"), P("1", "0")),
                Line(P("1", "0"), P("1", "1")),
                Line(P("1", "1"), P("0", "1")),
                Line(P("0", "1"), P("0", "0")),
            ),
            closed=True,
        )
        with self.assertRaises(PlainEDAError):
            board_port.preflight(
                replace(
                    base,
                    drawing=m.BoardDrawing(
                        geometry=(
                            m.Drawing(
                                m.MechanicalRole.ROUTE_KEEPOUT,
                                keepout_rect,
                                "ROUTE KEEPOUT/ALL",
                                D("0.2"),
                            ),
                        )
                    ),
                )
            )
        with self.assertRaises(PlainEDAError):
            board_port.preflight(
                replace(
                    base,
                    drawing=m.BoardDrawing(
                        geometry=(
                            m.Drawing(
                                m.MechanicalRole.ROUTE_KEEPOUT,
                                keepout_rect,
                                "PACKAGE KEEPOUT/ALL",
                            ),
                        )
                    ),
                )
            )
        with self.assertRaises(PlainEDAError):
            board_port.preflight(
                replace(
                    base,
                    drawing=m.BoardDrawing(
                        geometry=(
                            m.Drawing(
                                m.MechanicalRole.DRAWING,
                                GeometryPath((Arc(P("1", "0"), P("0", "2"), P("0", "0")),)),
                                "BOARD GEOMETRY/OUTLINE",
                                D("0.2"),
                            ),
                        )
                    ),
                )
            )
        vb = via_board()
        v1 = vb.routing.vias[0]
        with self.assertRaises(PlainEDAError):
            routing.plan(
                replace(
                    vb,
                    routing=m.BoardRouting(vias=(v1, replace(v1, net="SIG_B"))),
                )
            )
        with self.assertRaises(PlainEDAError) as caught:
            convert_board_units(
                replace(
                    vb,
                    routing=m.BoardRouting(
                        vias=(
                            v1,
                            replace(v1, net="SIG_B", at=Point(v1.at.x + D("0.001"), v1.at.y)),
                        )
                    ),
                ),
                Units("mil", 0),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNIT_CONVERSION_VIA_COLLISION")


if __name__ == "__main__":
    unittest.main()
