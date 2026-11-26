"""Component source transforms retain exact pose uncertainty and occurrence ownership."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.placement import component_pin_position
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory

HALF_GRID_ANGLES = (30, 60, 120, 150, 210, 240, 300, 330)


def half_grid_board(root):
    board = component_board(root, 2)
    sources = Sources.resolved(board.footprints[0].footprint)
    sources = replace(
        sources,
        pins=(
            replace(sources.pins[0], position=Point(D("0.0001"), D(0))),
            sources.pins[1],
        ),
    )
    footprint = sources.write(root / "axis-pin", root / "state")
    first, second = board.placement.components
    return replace(
        board,
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement((replace(first, rotation=D(30)), second)),
        logical=m.BoardLogical((m.Net("SIG", ("R1.1",)),)),
    )


class ComponentSourceTransformationTests(unittest.TestCase):
    def test_exact_half_grid_poses_remain_unresolved_on_both_sides_and_axes(self):
        with temporary_directory() as root:
            board = half_grid_board(root)
            footprint = board.footprints[0].footprint
            pin = Sources.resolved(footprint).pins[0]
            for units in (Units("mm", 4), Units("um", 1)):
                changed = replace(board, units=units)
                for angle in HALF_GRID_ANGLES:
                    for side in m.Side:
                        component = replace(
                            changed.placement.components[0], rotation=D(angle), side=side
                        )
                        for x, y in ((".0001", "0"), ("0", ".0001"), ("-.0001", "0")):
                            with self.subTest(units=units, angle=angle, side=side, xy=(x, y)):
                                terminal = replace(pin, position=Point(D(x), D(y)))
                                self.assertIsNone(
                                    component_pin_position(changed, component, footprint, terminal)
                                )

    def test_even_grid_and_neighboring_angles_keep_their_resolved_positions(self):
        offsets = (
            (".0002", ".0001"),
            (".0001", ".0002"),
            ("-.0001", ".0002"),
            ("-.0002", ".0001"),
            ("-.0002", "-.0001"),
            ("-.0001", "-.0002"),
            (".0001", "-.0002"),
            (".0002", "-.0001"),
        )
        with temporary_directory() as root:
            board = half_grid_board(root)
            footprint = board.footprints[0].footprint
            original = Sources.resolved(footprint).pins[0]
            for angle, (x, y) in zip(HALF_GRID_ANGLES, offsets, strict=True):
                for side in m.Side:
                    with self.subTest(angle=angle, side=side):
                        component = replace(
                            board.placement.components[0], rotation=D(angle), side=side
                        )
                        pin = replace(original, position=Point(D(".0002"), D(0)))
                        sign = D(-1) if side == m.Side.BOTTOM else D(1)
                        expected = Point(D(20) + sign * D(x), D(20) + sign * D(y))
                        self.assertEqual(
                            component_pin_position(board, component, footprint, pin), expected
                        )
            for angle, y in (("29.999", "20"), ("30.001", "20.0001")):
                with self.subTest(angle=angle):
                    component = replace(board.placement.components[0], rotation=D(angle))
                    self.assertEqual(
                        component_pin_position(board, component, footprint, original),
                        Point(D("20.0001"), D(y)),
                    )

    def test_half_grid_endpoint_cannot_be_asserted_at_either_neighbor_after_reload(self):
        with temporary_directory() as root:
            board = load(write_source(half_grid_board(root), root / "source/board.toml")).value
            components.validate(board)
            for y in ("20", "20.0001"):
                with self.subTest(y=y):
                    endpoint = Point(D("20.0001"), D(y))
                    self.assertFalse(components.connects(endpoint, "SIG", "TOP", board))
                    route = m.Route(
                        "SIG",
                        "TOP",
                        D(".2"),
                        (m.RouteSegment(Line(endpoint, Point(D(21), D(20)))),),
                        start_pin="R1.1",
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        replace(board, routing=m.BoardRouting(routes=(route,)))
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ENDPOINT"
                    )

    def test_relocated_fixed_point_preserves_multiple_recipe_and_property_owners(self):
        with temporary_directory() as root:
            board = half_grid_board(root / "inputs")
            package = Sources.resolved(board.footprints[0].footprint).padstacks[0]
            local = replace(package, id=EntityId("local:pin"), name="LOCAL_PIN")
            first, sibling = board.placement.components
            overrides = (
                m.PinOverride("1", padstack="local:pin", no_connect=False),
                m.PinOverride(
                    "2", padstack=package.name, properties=(m.Property("PIN_NOTE", "terminal"),)
                ),
            )
            authored = replace(
                board,
                padstacks=(local,),
                properties=m.BoardProperties(
                    definitions=(
                        m.PropertyDefinition("PIN_NOTE", "STRING", ("pins",)),
                        m.PropertyDefinition("PART_NOTE", "STRING", ("symbols",)),
                    )
                ),
                placement=m.BoardPlacement(
                    (
                        replace(
                            first,
                            fixed=True,
                            pin_overrides=overrides,
                            properties=(m.Property("PART_NOTE", "occurrence"),),
                        ),
                        sibling,
                    )
                ),
            )
            manifest = write_source(authored, root / "first/board.toml")
            shutil.copytree(manifest.parent, root / "relocated")
            manifest.parent.rename(root / "retired")
            (root / "inputs").rename(root / "retired-inputs")
            restored = load(root / "relocated/board.toml")
            selected, other = restored.value.placement.components
            self.assertEqual(selected.pin_overrides[0], replace(overrides[0], padstack="LOCAL_PIN"))
            self.assertEqual(selected.pin_overrides[1], overrides[1])
            self.assertEqual(other, sibling)
            self.assertEqual(compare(authored, restored.value), ())
            components.validate(restored.value)
            footprint = restored.value.footprints[0].footprint
            self.assertIsNone(
                component_pin_position(
                    restored.value, selected, footprint, Sources.resolved(footprint).pins[0]
                )
            )
            for name in ("second", "third"):
                target = write_source(restored.value, root / name / "board.toml")
                rewritten = load(target)
                self.assertEqual(restored.document, rewritten.document)
                self.assertEqual(
                    {
                        path.relative_to(root / "relocated"): path.read_bytes()
                        for path in (root / "relocated").rglob("*")
                        if path.is_file()
                    },
                    {
                        path.relative_to(target.parent): path.read_bytes()
                        for path in target.parent.rglob("*")
                        if path.is_file()
                    },
                )
                restored = rewritten
