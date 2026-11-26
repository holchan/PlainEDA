"""Unit, preflight, and coordinate-calibration checks for executable TOP REGULAR SHAPE packages."""
# pyright: reportPrivateUsage=false

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Path, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Entity, Kind
from plaineda.footprint.contacts import NamedFigure, Pad, PadstackRef
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components
from plaineda.native.allegro.board.port import PROFILE, preflight
from tests.fixtures.board_component import component_sources
from tests.fixtures.pad_masters import sources as master_sources
from tests.support import temporary_directory
from tests.unit.test_board_engine import FakePort

MM4 = Units("mm", 4)


class SourcePort(FakePort):
    def __init__(self, board: m.Board) -> None:
        super().__init__(board)
        self.profile = PROFILE

    def preflight(self, board: m.Board) -> None:
        self.calls.append("preflight")
        preflight(board)


def shape_package_sources(
    units: Units = MM4,
    *,
    include_void: bool = False,
) -> Sources:
    """Build a 2-pin Footprint with one TOP REGULAR SHAPE pad (pin 1) and one scalar pad (pin 2)."""
    base = component_sources()
    if units != base.units:
        raise ValueError("shape_package_sources expects mm/4 units.")
    scalar_recipe = base.padstacks[0]
    shape_pts = (
        Point(D("-0.10"), D("-0.40")),
        Point(D("0.60"), D("-0.40")),
        Point(D("0.60"), D("0.10")),
        Point(D("-0.10"), D("0.10")),
    )
    shape_segs = tuple(
        Line(shape_pts[i], shape_pts[(i + 1) % 4]) for i in range(4)
    )
    outer = Entity(
        EntityId("entity:shape_top_reg"),
        Kind.SHAPE,
        "ETCH/TOP",
        Path(shape_segs, True),
        filled=True,
    )
    entities: tuple[Entity, ...] = (outer,)
    if include_void:
        assert outer.id is not None
        void_pts = (
            Point(D("-0.1"), D("-0.1")),
            Point(D("0.1"), D("-0.1")),
            Point(D("0.1"), D("0.1")),
            Point(D("-0.1"), D("0.1")),
        )
        void_segs = tuple(
            Line(void_pts[i], void_pts[(i + 1) % 4]) for i in range(4)
        )
        void = Entity(
            EntityId("entity:shape_void"),
            Kind.VOID,
            "ETCH/TOP",
            Path(void_segs, True),
            filled=False,
            owner=outer,
        )
        entities = (outer, void)
    shape_master = PadMaster(
        "SHAPE_TOP_REG_MM4",
        "SHAPE",
        Artwork("master:shape_top_reg_mm4", units, entities),
    )
    shape_pad = Pad(
        "TOP",
        "REGULAR",
        "SHAPE",
        D(0),
        D(0),
        Point(D("0.25"), D("-0.15")),
        NamedFigure(shape_master.name),
    )
    shape_recipe = replace(
        scalar_recipe,
        id=EntityId("padstack:shape_reg"),
        name="PAD_SHAPE_REG",
        pads=(shape_pad,),
    )
    pins = (
        replace(base.pins[0], padstack=PadstackRef(shape_recipe.name)),
        base.pins[1],
    )
    return replace(
        base,
        id=EntityId("PKG_SHAPE_MIXED"),
        name="PKG_SHAPE_MIXED",
        masters=(shape_master,),
        padstacks=(shape_recipe, scalar_recipe),
        pins=pins,
    )


def shape_package_board(
    root: FilePath,
    placements: tuple[m.Component, ...],
    nets: tuple[m.Net, ...],
    sources: Sources | None = None,
) -> m.Board:
    authored = shape_package_sources() if sources is None else sources
    footprint = authored.write(root / "footprint", root / "footprint-state")
    return replace(
        source.from_data(source.blank()),
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement(components=placements),
        logical=m.BoardLogical(nets=nets),
    )


def mixed_shape_flash_sources(
    *,
    shape_name: str = "SHAPE_TOP_REG_MM4",
    flash_name: str = "PDM_FLASH",
) -> Sources:
    """Build a 2-pin mm/4 Footprint with a non-void TOP REGULAR SHAPE and a TOP THERMAL FLASH."""
    base = component_sources()
    pts = (
        Point(D("-0.25"), D("-1.75")),
        Point(D("2.75"), D("-1.75")),
        Point(D("2.75"), D("0.25")),
        Point(D("1.95"), D("0.25")),
        Point(D("1.95"), D("-0.35")),
        Point(D("0.55"), D("-0.35")),
        Point(D("0.55"), D("0.25")),
        Point(D("-0.25"), D("0.25")),
    )
    segs = tuple(Line(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
    shape_entity = Entity(
        EntityId("entity:shape_mixed_mm4"),
        Kind.SHAPE,
        "ETCH/TOP",
        Path(segs, True),
        filled=True,
    )
    shape_master = PadMaster(
        shape_name,
        "SHAPE",
        Artwork("master:shape_mixed_mm4", MM4, (shape_entity,)),
    )
    flash_base = next(item for item in master_sources(MM4).masters if item.kind == "FLASH")
    flash_master = replace(flash_base, name=flash_name)
    recipe = base.padstacks[0]
    shape_pad = Pad(
        "TOP",
        "REGULAR",
        "SHAPE",
        D(0),
        D(0),
        Point(D("1.25"), D("-0.75")),
        NamedFigure(shape_name),
    )
    thermal_pad = Pad(
        "TOP",
        "THERMAL",
        "FLASH",
        D(6),
        D(6),
        Point(D("1.25"), D("-0.75")),
        NamedFigure(flash_name),
        flash_name,
    )
    pads = tuple(
        shape_pad if (p.selector, p.category) == ("TOP", "REGULAR") else p for p in recipe.pads
    )
    pads = (*pads, thermal_pad)
    return replace(
        base,
        masters=(shape_master, flash_master),
        padstacks=(replace(recipe, pads=pads),),
    )


def mixed_shape_flash_board(
    root: FilePath,
    *,
    shape_name: str = "SHAPE_TOP_REG_MM4",
    flash_name: str = "PDM_FLASH",
    component: m.Component | None = None,
) -> m.Board:
    authored = mixed_shape_flash_sources(shape_name=shape_name, flash_name=flash_name)
    footprint = authored.write(root / "footprint", root / "footprint-state")
    placed = (
        m.Component("R1", footprint.id.value, Point(D(20), D(20)), D(0), m.Side.TOP)
        if component is None
        else component
    )
    return replace(
        source.from_data(source.blank()),
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement(components=(placed,)),
        logical=m.BoardLogical(nets=(m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))),
    )


class BoardExecutablePackageTests(unittest.TestCase):
    def assert_debug_refuses(self, board: m.Board, reason: str) -> None:
        with self.assertRaises(PlainEDAError) as caught:
            engine._require_board_debug_scope(board, SourcePort(board))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DEBUG_PROFILE_UNSUPPORTED")
        self.assertIn(reason, caught.exception.diagnostic.location)

    def test_two_occurrences_and_top_90_admitted_in_preflight_and_debug_with_independent_nets(self):
        with temporary_directory() as root:
            placements = (
                m.Component("R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D(0), m.Side.TOP),
                m.Component("R2", "PKG_SHAPE_MIXED", Point(D(30), D(25)), D(90), m.Side.TOP),
            )
            nets = (
                m.Net("NET_A", ("R1.1",)),
                m.Net("NET_B", ("R1.2",)),
                m.Net("NET_C", ("R2.1",)),
                m.Net("NET_D", ("R2.2",)),
            )
            board = shape_package_board(root, placements, nets)
            components.validate(board)
            port = SourcePort(board)
            engine._require_board_debug_scope(board, port)
            self.assertEqual(port.calls, ["preflight"])

            artifact = source.write_source(board, root / "board.toml")
            restored = source.load(artifact).value
            self.assertEqual(len(restored.footprints), 1)
            self.assertEqual(len(restored.placement.components), 2)
            self.assertEqual(
                {net.name: net.pins for net in restored.logical.nets},
                {
                    "NET_A": ("R1.1",),
                    "NET_B": ("R1.2",),
                    "NET_C": ("R2.1",),
                    "NET_D": ("R2.2",),
                },
            )
            fp = restored.footprints[0].footprint
            pins = {pin.number: pin for pin in Sources.resolved(fp).pins}
            self.assertEqual(
                component_pin_position(restored, restored.placement.components[0], fp, pins["1"]),
                Point(D("19.5"), D(20)),
            )
            self.assertEqual(
                component_pin_position(restored, restored.placement.components[0], fp, pins["2"]),
                Point(D("20.5"), D(20)),
            )
            self.assertEqual(
                component_pin_position(restored, restored.placement.components[1], fp, pins["1"]),
                Point(D(30), D("24.5")),
            )
            self.assertEqual(
                component_pin_position(restored, restored.placement.components[1], fp, pins["2"]),
                Point(D(30), D("25.5")),
            )

    def test_bottom_mirrored_pose_admitted_by_components_validate_and_refused_by_debug(self):
        with temporary_directory() as root:
            placements = (
                m.Component("R1", "PKG_SHAPE_MIXED", Point(D(25), D(30)), D(0), m.Side.BOTTOM),
            )
            nets = (m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))
            board = shape_package_board(root, placements, nets)
            components.validate(board)
            fp = board.footprints[0].footprint
            pins = {pin.number: pin for pin in Sources.resolved(fp).pins}
            self.assertEqual(
                component_pin_position(board, board.placement.components[0], fp, pins["1"]),
                Point(D("25.5"), D(30)),
            )
            self.assertEqual(
                component_pin_position(board, board.placement.components[0], fp, pins["2"]),
                Point(D("24.5"), D(30)),
            )
            self.assert_debug_refuses(board, "component_pose=R1:outside_top_quarter_turn_profile")

    def test_top_180_normal_preflight_source_roundtrip_and_device_guards(self):
        with temporary_directory() as root:
            component = m.Component(
                "R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D(180), m.Side.TOP
            )
            board = shape_package_board(
                root, (component,), (m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))
            )
            preflight(board)
            code = "\n".join(components.plan(board))
            self.assertIn('axlDBCreateComponent "R1" "PKG_SHAPE_MIXED_DEVICE"', code)
            self.assertIn("FUNCTION G1 'MODEL' 1 2", code)
            self.assertIn("CLASS IC", code)
            self.assertIn("PINUSE 'MODEL' BI BI", code)
            self.assertIn("nil 180", code)
            restored = source.load(source.write_source(board, root / "source/board.toml")).value
            self.assertEqual(restored.placement.components, (component,))
            fp = restored.footprints[0].footprint
            for pin, xy in zip(Sources.resolved(fp).pins, ("20.5", "19.5"), strict=True):
                self.assertEqual(
                    component_pin_position(restored, component, fp, pin), Point(D(xy), D(20))
                )
            self.assert_debug_refuses(
                board, "thermal_pose=requires_zero_or_ninety_rotation_without_pin_overrides"
            )
            for bad in (
                replace(component, fixed=True),
                replace(component, pin_overrides=(m.PinOverride("1", no_connect=False),)),
                replace(component, side=m.Side.BOTTOM),
                replace(component, side=m.Side.BOTTOM, rotation=D(270)),
                replace(component, rotation=D("179.999")),
                replace(component, rotation=D("180.001")),
            ):
                with self.subTest(component=bad), self.assertRaises(PlainEDAError) as caught:
                    preflight(replace(board, placement=m.BoardPlacement((bad,))))
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                )
    def test_top_270_normal_preflight_source_plan_and_adjacent_guards(self):
        with temporary_directory() as root:
            component = m.Component(
                "R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D(270), m.Side.TOP
            )
            board = shape_package_board(
                root, (component,), (m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))
            )
            preflight(board)
            code = "\n".join(components.plan(board))
            self.assertIn('axlDBCreateComponent "R1" "PKG_SHAPE_MIXED_DEVICE"', code)
            self.assertIn("nil 270", code)
            restored = source.load(source.write_source(board, root / "source/board.toml")).value
            self.assertEqual(restored.placement.components, (component,))
            preflight(restored)
            fp = restored.footprints[0].footprint
            pins = {pin.number: pin for pin in Sources.resolved(fp).pins}
            for number, y in (("1", "20.5"), ("2", "19.5")):
                self.assertEqual(
                    component_pin_position(restored, component, fp, pins[number]),
                    Point(D(20), D(y)),
                )
            self.assert_debug_refuses(
                restored, "thermal_pose=requires_zero_or_ninety_rotation_without_pin_overrides"
            )
            for bad in (
                replace(component, fixed=True),
                replace(component, pin_overrides=(m.PinOverride("1", no_connect=False),)),
                replace(component, side=m.Side.BOTTOM),
                replace(component, rotation=D("269.999")),
                replace(component, rotation=D("270.001")),
            ):
                with self.subTest(component=bad), self.assertRaises(PlainEDAError) as caught:
                    preflight(replace(board, placement=m.BoardPlacement((bad,))))
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                )
                self.assertIn(
                    "TOP (0, 90, 180 or 270 degrees)", caught.exception.diagnostic.message
                )

    def test_unqualified_shape_poses_and_three_occurrences_remain_refused(self):
        with temporary_directory() as root:
            base_nets = (m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))
            for index, bad_component in enumerate((
                m.Component("R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D("269.999"), m.Side.TOP),
                m.Component("R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D(45), m.Side.TOP),
                m.Component("R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D(90), m.Side.BOTTOM),
                m.Component(
                    "R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D(0), m.Side.TOP, fixed=True
                ),
                m.Component(
                    "R1",
                    "PKG_SHAPE_MIXED",
                    Point(D(20), D(20)),
                    D(0),
                    m.Side.TOP,
                    pin_overrides=(m.PinOverride("1", no_connect=False),),
                ),
            )):
                with self.subTest(component=bad_component):
                    board = shape_package_board(
                        root / f"bad_{index}", (bad_component,), base_nets
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        components.validate(board)
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                    )

            three_occurrences = (
                m.Component("R1", "PKG_SHAPE_MIXED", Point(D(10), D(10)), D(0), m.Side.TOP),
                m.Component("R2", "PKG_SHAPE_MIXED", Point(D(20), D(10)), D(0), m.Side.TOP),
                m.Component("R3", "PKG_SHAPE_MIXED", Point(D(30), D(10)), D(0), m.Side.TOP),
            )
            three_board = shape_package_board(root / "three", three_occurrences, base_nets)
            # Normal preflight permits 3+ TOP/0 occurrences (unqualified in native Allegro),
            # whereas debug explicitly refuses >=3 occurrences.
            components.validate(three_board)
            self.assert_debug_refuses(
                three_board,
                "thermal_placement=requires_one_local_footprint_and_one_or_two_components",
            )

    def test_void_bearing_shape_master_remains_refused(self):
        with self.assertRaises(PlainEDAError) as caught:
            shape_package_sources(include_void=True)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_MASTER_GEOMETRY")

    def test_mixed_shape_and_flash_distinct_and_same_basename_admitted_while_poses_refuse(self):
        with temporary_directory() as root:
            for label, shape_name, flash_name in (
                ("distinct", "SHAPE_TOP_REG_MM4", "PDM_FLASH"),
                ("same", "PDM_COMMON", "PDM_COMMON"),
            ):
                with self.subTest(label=label):
                    board = mixed_shape_flash_board(
                        root / label, shape_name=shape_name, flash_name=flash_name
                    )
                    components.validate(board)
                    port = SourcePort(board)
                    engine._require_board_debug_scope(board, port)
                    self.assertEqual(port.calls, ["preflight"])

            for index, bad_component in enumerate((
                m.Component("R1", "R0402", Point(D(20), D(20)), D(90), m.Side.TOP),
                m.Component("R1", "R0402", Point(D(20), D(20)), D(180), m.Side.TOP),
                m.Component("R1", "R0402", Point(D(20), D(20)), D(270), m.Side.TOP),
                m.Component("R1", "R0402", Point(D(20), D(20)), D(0), m.Side.BOTTOM),
                m.Component("R1", "R0402", Point(D(20), D(20)), D(0), m.Side.TOP, fixed=True),
                m.Component(
                    "R1",
                    "R0402",
                    Point(D(20), D(20)),
                    D(0),
                    m.Side.TOP,
                    pin_overrides=(m.PinOverride("1", no_connect=False),),
                ),
            )):
                with self.subTest(component=bad_component):
                    bad_board = mixed_shape_flash_board(
                        root / f"mixed_bad_{index}", component=bad_component
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        components.validate(bad_board)
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                    )


if __name__ == "__main__":
    unittest.main()
