"""Board debug admits only the bounded typed TOP thermal relationship."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Point
from plaineda.footprint.artwork import Kind
from plaineda.footprint.contacts import NamedFigure, PlainFigure
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board.port import PROFILE, preflight
from tests.fixtures.board_component import component_sources
from tests.fixtures.board_components_regions import two_component_region_board
from tests.fixtures.pad_masters import sources as master_sources
from tests.support import temporary_directory
from tests.unit.test_board_engine import FakePort


class SourcePort(FakePort):
    def __init__(self, board):
        super().__init__(board)
        self.profile = PROFILE

    def preflight(self, board):
        self.calls.append("preflight")
        preflight(board)


def thermal_sources():
    base = component_sources()
    master = next(master for master in master_sources().masters if master.kind == "FLASH")
    recipe = base.padstacks[0]
    thermal = replace(
        master_sources().padstacks[0].pads[1],
        selector="TOP",
        category="THERMAL",
        offset=Point(D("1.25"), D("-.75")),
        flash=master.name,
    )
    return replace(
        base,
        masters=(master,),
        padstacks=(replace(recipe, pads=(*recipe.pads, thermal)),),
    )


def thermal_board(root, sources=None):
    authored = thermal_sources() if sources is None else sources
    footprint = authored.write(root / "footprint", root / "footprint-state")
    return replace(
        source.from_data(source.blank()),
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement(
            components=(m.Component("R1", footprint.id.value, Point(D(20), D(20))),)
        ),
        logical=m.BoardLogical(nets=(m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))),
    )


def with_thermal_pad(sources, **changes):
    recipe = sources.padstacks[0]
    return replace(
        sources,
        padstacks=(replace(recipe, pads=(*recipe.pads[:-1], replace(recipe.pads[-1], **changes))),),
    )


class BoardFlashDebugTests(unittest.TestCase):
    def assert_debug_refuses(self, board, reason):
        with self.assertRaises(PlainEDAError) as caught:
            engine._require_board_debug_scope(board, SourcePort(board))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DEBUG_PROFILE_UNSUPPORTED")
        self.assertIn(reason, caught.exception.diagnostic.location)

    def test_existing_thermal_master_relationship_survives_source_and_is_debug_eligible(self):
        with temporary_directory() as root:
            board = thermal_board(root)
            artifact = source.write_source(board, root / "board.toml")
            restored = source.load(artifact).value
            sources = Sources.resolved(restored.footprints[0].footprint)
            master = sources.masters[0]
            thermal = next(pad for pad in sources.padstacks[0].pads if pad.category == "THERMAL")
            self.assertEqual(
                (master.kind, thermal.selector, thermal.shape), ("FLASH", "TOP", "FLASH")
            )
            self.assertEqual(thermal.detail, NamedFigure(master.name))
            self.assertEqual(thermal.flash, master.name)
            self.assertEqual(thermal.offset, Point(D("1.25"), D("-.75")))
            self.assertEqual(
                tuple(entity.kind for entity in master.artwork.entities), (Kind.SHAPE, Kind.VOID)
            )
            self.assertIs(master.artwork.entities[1].owner, master.artwork.entities[0])
            self.assertFalse(restored.constraints.regions)
            port = SourcePort(restored)
            engine._require_board_debug_scope(restored, port)
            self.assertEqual(port.calls, ["preflight"])

    def test_named_thermal_reference_without_redundant_aperture_is_eligible(self):
        with temporary_directory() as root:
            board = thermal_board(root, with_thermal_pad(thermal_sources(), flash=None))
            engine._require_board_debug_scope(board, SourcePort(board))

    def test_missing_or_wrong_role_master_reference_fails_source_resolution(self):
        sources = thermal_sources()
        wrong_kind = with_thermal_pad(sources, shape="SHAPE", width=D(0), height=D(0))
        missing = with_thermal_pad(sources, detail=NamedFigure("MISSING"))
        for candidate in (wrong_kind, missing):
            with self.subTest(pad=candidate.padstacks[0].pads[-1]), temporary_directory() as root:
                with self.assertRaises(PlainEDAError) as caught:
                    thermal_board(root, candidate)
                self.assertEqual(caught.exception.diagnostic.code, "PAD_MASTER_NOT_FOUND")

    def test_wrong_master_layer_fails_the_typed_master_boundary(self):
        master = thermal_sources().masters[0]
        with self.assertRaises(PlainEDAError) as caught:
            replace(
                master,
                artwork=replace(
                    master.artwork,
                    entities=(replace(master.artwork.entities[0], layer="ETCH/BOTTOM"),),
                ),
            )
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_MASTER_GEOMETRY")

    def test_wrong_thermal_layer_category_or_figure_remains_unsupported(self):
        sources = thermal_sources()
        candidates = (
            with_thermal_pad(sources, selector="BOTTOM"),
            with_thermal_pad(sources, category="ANTIPAD"),
            with_thermal_pad(sources, shape="CIRCLE", detail=PlainFigure()),
        )
        for candidate in candidates:
            with self.subTest(pad=candidate.padstacks[0].pads[-1]), temporary_directory() as root:
                self.assert_debug_refuses(thermal_board(root, candidate), "thermal_masters=")

    def test_port_preflight_still_refuses_wrong_aperture_and_other_package_recipes(self):
        sources = thermal_sources()
        recipe = sources.padstacks[0]
        candidates = (
            with_thermal_pad(sources, flash="OTHER_FLASH"),
            replace(sources, padstacks=(replace(recipe, usage="SURFACE_PIN"),)),
            replace(
                sources,
                padstacks=(
                    replace(
                        recipe,
                        pads=tuple(
                            replace(pad, shape="CIRCLE", width=D(".5"), height=D(".5"))
                            if pad.category == "REGULAR"
                            else pad
                            for pad in recipe.pads
                        ),
                    ),
                ),
            ),
        )
        for candidate in candidates:
            with self.subTest(recipe=candidate.padstacks[0]), temporary_directory() as root:
                self.assert_debug_refuses(thermal_board(root, candidate), "thermal_preflight=")

    def test_port_preflight_still_refuses_nonzero_master_boundary_width(self):
        sources = thermal_sources()
        master = sources.masters[0]
        outer = replace(master.artwork.entities[0], width=D(".1"))
        void = replace(master.artwork.entities[1], owner=outer)
        changed = replace(master, artwork=replace(master.artwork, entities=(outer, void)))
        with temporary_directory() as root:
            board = thermal_board(root, replace(sources, masters=(changed,)))
            self.assert_debug_refuses(board, "thermal_preflight=")

    def test_thermal_pose_and_pin_overrides_stay_bounded(self):
        with temporary_directory() as root:
            board = thermal_board(root)
            component = board.placement.components[0]
            for changes in (
                {"rotation": D(90)},
                {"side": m.Side.BOTTOM},
                {"fixed": True},
                {"pin_overrides": (m.PinOverride("1", no_connect=False),)},
            ):
                with self.subTest(changes=changes):
                    candidate = replace(
                        board,
                        placement=m.BoardPlacement(components=(replace(component, **changes),)),
                    )
                    self.assert_debug_refuses(candidate, "thermal_preflight=")

    def test_thermal_profile_retains_other_owner_route_and_technology_gates(self):
        with temporary_directory() as root:
            board = thermal_board(root)
            region_board = two_component_region_board(root / "region-fixture")
            candidates = (
                replace(board, constraints=region_board.constraints),
                replace(board, technology=replace(board.technology, layers=(m.Layer("L2"),))),
                replace(
                    board,
                    routing=m.BoardRouting(
                        routes=(
                            m.Route(
                                "NET_A",
                                "TOP",
                                D(".2"),
                                (m.RouteSegment(Line(Point(D(20), D(20)), Point(D(21), D(20)))),),
                            ),
                        )
                    ),
                ),
                replace(
                    board,
                    placement=m.BoardPlacement(
                        components=(
                            *board.placement.components,
                            replace(board.placement.components[0], refdes="R2"),
                        )
                    ),
                ),
            )
            reasons = (
                "thermal_owners=constraint_and_class_owners_unsupported",
                "routing_technology=requires_default_TOP_BOTTOM_layers",
                "required_features=outside_characterized_board_debug_owners",
                "thermal_placement=requires_one_component_and_one_local_footprint",
            )
            for candidate, reason in zip(candidates, reasons, strict=True):
                with self.subTest(features=source.required_features(candidate)):
                    self.assert_debug_refuses(candidate, reason)

    def test_regionless_component_without_thermal_master_still_fails(self):
        with temporary_directory() as root:
            self.assert_debug_refuses(
                thermal_board(root, component_sources()), "region_count=requires_at_least_one"
            )


if __name__ == "__main__":
    unittest.main()
