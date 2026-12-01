"""One exact transform serves source endpoint validation and native route anchors."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from shutil import copytree
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board.placement import _native_grid, component_pin_position
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Point
from plaineda.core.values import Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components
from plaineda.native.allegro.board.routing import plan
from tests.fixtures.board_transforms import PIN_OFFSETS, transform_board
from tests.support import temporary_directory
from tests.unit.test_board_connections import edited, graph


class BoardPlacementTests(unittest.TestCase):
    def test_mixed_unit_membership_and_exact_endpoint_assertions(self):
        with temporary_directory() as root:
            example = (
                Path(__file__).resolve().parents[2] / "docs/examples/board/native-local-component"
            )
            copytree(example, root / "input")
            manifest = root / "input/board.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace('units = "mm"', 'units = "mil"'),
                encoding="utf-8",
            )
            board = load(manifest).value
            board = replace(board, logical=m.BoardLogical(nets=(m.Net("A", pins=("R1.1",)),)))
            restored = load(write_source(board, root / "output/board.toml")).value
            self.assertEqual(restored.logical, board.logical)
            self.assertEqual(restored.footprints[0].footprint.units, Units("mm", 4))
            for offset, start in ((".5", ".3150"), (".508", "0")):
                sources = Sources.resolved(board.footprints[0].footprint)
                sources = replace(
                    sources,
                    pins=tuple(
                        replace(pin, position=Point(D(offset) * sign, D(0)))
                        for pin, sign in zip(sources.pins, (-1, 1), strict=True)
                    ),
                )
                footprint = sources.write(root / offset, root / (offset + "-state"))
                current = replace(
                    board, footprints=(m.FootprintDefinition(footprint.id, footprint),)
                )
                route = m.Route(
                    "A",
                    "TOP",
                    D(1),
                    (m.RouteSegment(Line(Point(D(start), D(20)), Point(D(1), D(20)))),),
                )
                replace(current, routing=m.BoardRouting((route,)))
                asserted = replace(route, start_pin="R1.1")
                if offset == ".508":
                    replace(current, routing=m.BoardRouting((asserted,)))
                    asserted = replace(
                        asserted,
                        segments=(
                            m.RouteSegment(Line(Point(D(".0001"), D(20)), Point(D(1), D(20)))),
                        ),
                    )
                with self.assertRaises(PlainEDAError) as caught:
                    replace(current, routing=m.BoardRouting((asserted,)))
                self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ENDPOINT")
                self.assertEqual(
                    caught.exception.diagnostic.location, "routing.routes[index=0].start_pin"
                )

    def test_native_reader_refuses_geometry_only_mirrors_and_noncanonical_angles(self):
        observed = edited(
            graph(),
            "s",
            name="R0402",
            layer="TOP",
            rotation=D(0),
            isMirrored=None,
            mirrorType="NO",
            xy=(D(20), D(20)),
        )
        observed = edited(edited(observed, "p", name="R0402_PAD"), "q", name="R0402_PAD")
        with (
            patch.object(components, "read_units", return_value=Units("mm", 4)),
            patch.object(
                components,
                "package_pin_recipes",
                return_value={"R0402": {"1": "R0402_PAD", "2": "R0402_PAD"}},
            ),
        ):
            for side, angle in PIN_OFFSETS:
                actual = edited(
                    observed,
                    "s",
                    layer=side.value.upper(),
                    rotation=D(angle),
                    isMirrored=True if side == m.Side.BOTTOM else None,
                    mirrorType="YES" if side == m.Side.BOTTOM else "NO",
                )
                component = components.read_placement(actual).components[0]
                self.assertEqual((component.side, component.rotation), (side, D(angle)))
            for fields in (
                {"isMirrored": True, "mirrorType": "GEOMETRY"},
                {"layer": "BOTTOM"},
                {"rotation": D(360)},
                {"rotation": True},
                {"layer": "INTERNAL", "isMirrored": True, "mirrorType": "YES"},
            ):
                with self.subTest(fields=fields), self.assertRaises(PlainEDAError):
                    components.read_placement(edited(observed, "s", **fields))

    def test_all_eight_poses_share_exact_positions_and_side_aware_net_anchors(self):
        with temporary_directory() as root:
            base = transform_board(root)
            footprint = base.footprints[0].footprint
            pins = Sources.resolved(footprint).pins
            for (side, angle), offsets in PIN_OFFSETS.items():
                component = replace(base.placement.components[0], side=side, rotation=D(angle))
                board = replace(base, placement=m.BoardPlacement((component,)))
                for pin, (x, y) in zip(pins, offsets, strict=True):
                    with self.subTest(side=side, angle=angle, pin=pin.number):
                        expected = Point(component.at.x + D(x), component.at.y + D(y))
                        self.assertEqual(
                            component_pin_position(board, component, footprint, pin), expected
                        )
                        net = "NET_A" if pin.number == "1" else "NET_B"
                        self.assertTrue(
                            components.connects(expected, net, side.value.upper(), board)
                        )
                        self.assertFalse(
                            components.connects(expected, "OTHER", side.value.upper(), board)
                        )
                        opposite = "BOTTOM" if side == m.Side.TOP else "TOP"
                        self.assertFalse(components.connects(expected, net, opposite, board))
                        self.assertFalse(
                            components.connects(
                                Point(expected.x + D(".1"), expected.y),
                                net,
                                side.value.upper(),
                                board,
                            )
                        )
                code = "\n".join(plan(board))
                self.assertIn(f"{'t' if side == m.Side.BOTTOM else 'nil'} {angle})", code)

    def test_endpoint_validation_uses_the_same_exact_pose_and_rejects_the_old_origin(self):
        with temporary_directory() as root:
            board = transform_board(root, 90, m.Side.BOTTOM, routed=True)
            route = board.routing.routes[0]
            valid = replace(route, start_pin="R1.1")
            replace(board, routing=replace(board.routing, routes=(valid,)))
            from plaineda.core.geometry import Line

            bad = replace(
                valid,
                segments=(
                    m.RouteSegment(
                        Line(Point(D("19.5"), D("20.2")), route.segments[-1].geometry.end)
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                replace(board, routing=replace(board.routing, routes=(bad,)))
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ENDPOINT")

    def test_exact_transform_converts_units_and_projects_nonquarter_angles_to_native_grid(self):
        with temporary_directory() as root:
            board = transform_board(root)
            component = replace(board.placement.components[0], rotation=D(90), side=m.Side.BOTTOM)
            sources = Sources.resolved(board.footprints[0].footprint)
            footprint = Sources.empty(sources.id, sources.name, Units("mil", 4)).write(
                root / "mils", root / "state"
            )
            pin = replace(sources.pins[0], position=Point(D(10), D(20)))
            self.assertEqual(
                component_pin_position(board, component, footprint, pin),
                Point(D("19.492"), D("19.746")),
            )
            projected = component_pin_position(
                board, replace(component, rotation=D(45)), footprint, pin
            )
            self.assertEqual(projected, Point(D("19.4612"), D("20.1796")))

    def test_nonquarter_pin_projection_mirrors_before_rotation_and_refuses_grid_ties(self):
        with temporary_directory() as root:
            board = transform_board(root)
            footprint = board.footprints[0].footprint
            pin = Sources.resolved(footprint).pins[0]
            top = replace(board.placement.components[0], rotation=D(45), side=m.Side.TOP)
            bottom = replace(top, side=m.Side.BOTTOM)
            self.assertEqual(
                component_pin_position(board, top, footprint, pin),
                Point(D("19.505"), D("19.7879")),
            )
            self.assertEqual(
                component_pin_position(board, bottom, footprint, pin),
                Point(D("20.2121"), D("20.495")),
            )
            self.assertIsNone(_native_grid(D("20.00005"), board.units.quantum))

    def test_native_component_writer_limits_angles_to_characterized_millidegrees(self):
        with temporary_directory() as root:
            board = transform_board(root)
            component = board.placement.components[0]
            characterized = replace(
                board,
                placement=m.BoardPlacement((replace(component, rotation=D("15.123")),)),
            )
            components.validate(characterized)
            uncharacterized = replace(
                board,
                placement=m.BoardPlacement((replace(component, rotation=D("15.1234")),)),
            )
            with self.assertRaisesRegex(PlainEDAError, "0.001-degree increments"):
                components.validate(uncharacterized)

    def test_nonquarter_endpoint_assertions_require_the_projected_pin_location(self):
        with temporary_directory() as root:
            board = transform_board(root, routed=True)
            component = replace(board.placement.components[0], rotation=D(45))
            # The general source remains valid without an exact pin assertion.
            authored = replace(board, placement=m.BoardPlacement((component,)))
            route = authored.routing.routes[0]
            for field in ("start_pin", "end_pin"):
                with self.subTest(field=field), self.assertRaises(PlainEDAError) as caught:
                    asserted = replace(route, **{field: "R1.1"})
                    replace(authored, routing=replace(authored.routing, routes=(asserted,)))
                self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ENDPOINT")
                self.assertIn("Route endpoint differs", caught.exception.diagnostic.message)
