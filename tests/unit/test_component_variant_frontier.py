"""Component poses and occurrence-local recipes preserve exact source facts."""

import shutil
import unittest
from dataclasses import replace
from decimal import ROUND_DOWN, Inexact, Rounded, localcontext
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.placement import component_pin_position
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components
from tests.fixtures.board_transforms import PIN_OFFSETS, transform_board
from tests.support import temporary_directory
from tests.unit.test_board_connections import edited, graph


class ComponentVariantFrontierTests(unittest.TestCase):
    def test_physical_poses_are_independent_of_decimal_precision_and_traps(self):
        with temporary_directory() as root:
            base = transform_board(root, count=2)
            sources = Sources.resolved(base.footprints[0].footprint)
            sources = replace(
                sources,
                pins=(
                    replace(sources.pins[0], position=Point(D("-.5123"), D(".2345"))),
                    sources.pins[1],
                ),
            )
            footprint = sources.write(root / "precise", root / "precise-state")
            board = replace(base, footprints=(m.FootprintDefinition(footprint.id, footprint),))
            for occurrence in board.placement.components:
                for side in m.Side:
                    for angle in ("0", "90", "180", "270", "0.001", "37.5", "123.456"):
                        component = replace(occurrence, side=side, rotation=D(angle))
                        for pin in sources.pins:
                            expected = component_pin_position(board, component, footprint, pin)
                            self.assertIsNotNone(expected)
                            for precision in (3, 6, 28):
                                for trapped in (False, True):
                                    with (
                                        self.subTest(
                                            refdes=component.refdes,
                                            side=side,
                                            angle=angle,
                                            pin=pin.number,
                                            precision=precision,
                                            trapped=trapped,
                                        ),
                                        localcontext() as context,
                                    ):
                                        context.prec = precision
                                        context.rounding = ROUND_DOWN
                                        context.traps[Inexact] = trapped
                                        context.traps[Rounded] = trapped
                                        context.clear_flags()
                                        actual = component_pin_position(
                                            board, component, footprint, pin
                                        )
                                        self.assertEqual(actual, expected)
                                        self.assertFalse(any(context.flags.values()))

    def test_native_angle_resolution_is_independent_of_decimal_precision(self):
        observed = edited(
            graph(),
            "s",
            name="R0402",
            layer="TOP",
            isMirrored=None,
            mirrorType="NO",
            xy=(D(20), D(20)),
        )
        observed = edited(edited(observed, "p", name="R0402_PAD"), "q", name="R0402_PAD")
        with patch.object(
            components,
            "package_pin_recipes",
            return_value={"R0402": {"1": "R0402_PAD", "2": "R0402_PAD"}},
        ):
            for angle, expected in (("0", "0"), ("15.1230001", "15.123"), ("359.9999999", "0")):
                native = edited(observed, "s", rotation=D(angle))
                for precision in (3, 6, 28):
                    with self.subTest(angle=angle, precision=precision), localcontext() as context:
                        context.prec = precision
                        context.traps[Inexact] = True
                        context.traps[Rounded] = True
                        actual = components.read_placement(native)
                        self.assertEqual(actual.components[0].rotation, D(expected))
            native = edited(observed, "s", rotation=D("15.12301"))
            with localcontext(prec=3), self.assertRaisesRegex(PlainEDAError, "0.001-degree"):
                components.read_placement(native)

    def test_mixed_unit_mirrored_pose_keeps_exact_local_coordinates(self):
        with temporary_directory() as root:
            board = transform_board(root)
            sources = Sources.resolved(board.footprints[0].footprint)
            footprint = Sources.empty(sources.id, sources.name, Units("mil", 4)).write(
                root / "mils", root / "mils-state"
            )
            pin = replace(sources.pins[0], position=Point(D("10.1234"), D("20.5678")))
            component = replace(board.placement.components[0], side=m.Side.BOTTOM, rotation=D(90))
            with localcontext(prec=3) as context:
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                self.assertEqual(
                    component_pin_position(board, component, footprint, pin),
                    Point(D("19.47757788"), D("19.74286564")),
                )

    def test_precise_quarter_turns_have_literal_translated_pin_positions(self):
        with temporary_directory() as root:
            board = transform_board(root)
            footprint = board.footprints[0].footprint
            pin = Sources.resolved(footprint).pins[0]
            for (side, angle), offsets in PIN_OFFSETS.items():
                component = replace(board.placement.components[0], rotation=D(angle), side=side)
                x, y = offsets[0]
                expected = Point(D(20) + D(x), D(20) + D(y))
                with self.subTest(side=side, angle=angle), localcontext(prec=3):
                    self.assertEqual(
                        component_pin_position(board, component, footprint, pin), expected
                    )

    def test_half_grid_uncertainty_and_endpoint_refusal_survive_small_contexts(self):
        with temporary_directory() as root:
            board = transform_board(root, routed=True)
            footprint = board.footprints[0].footprint
            pin = replace(Sources.resolved(footprint).pins[0], position=Point(D(0), D(".0001")))
            for side in m.Side:
                for angle in (30, 150, 210, 330):
                    component = replace(board.placement.components[0], rotation=D(angle), side=side)
                    with self.subTest(side=side, angle=angle), localcontext(prec=3) as context:
                        context.traps[Inexact] = True
                        context.traps[Rounded] = True
                        self.assertIsNone(component_pin_position(board, component, footprint, pin))
            component = replace(board.placement.components[0], rotation=D(45), side=m.Side.BOTTOM)
            authored = replace(board, placement=m.BoardPlacement((component,)))
            for endpoint in ("start_pin", "end_pin"):
                route = replace(authored.routing.routes[0], **{endpoint: "R1.1"})
                with self.subTest(endpoint=endpoint), self.assertRaises(PlainEDAError) as caught:
                    replace(authored, routing=replace(authored.routing, routes=(route,)))
                self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ENDPOINT")

    def test_multiple_recipe_occurrences_reconstruct_from_relocated_source(self):
        with temporary_directory() as root:
            board = transform_board(root / "original", count=4)
            recipe = replace(
                Sources.resolved(board.footprints[0].footprint).padstacks[0],
                id=EntityId("legacy:replacement"),
                name="REPLACEMENT",
            )
            occurrences = tuple(
                replace(
                    component,
                    side=m.Side.BOTTOM if index % 2 else m.Side.TOP,
                    rotation=D("123.456") if index % 2 else D("37.5"),
                    pin_overrides=(
                        m.PinOverride("2", padstack="legacy:replacement", no_connect=False),
                    )
                    if index in (0, 2)
                    else (),
                )
                for index, component in enumerate(board.placement.components)
            )
            authored = replace(board, padstacks=(recipe,), placement=m.BoardPlacement(occurrences))
            source = write_source(authored, root / "first/board.toml")
            first = load(source)
            second_source = write_source(first.value, root / "second/board.toml")
            second = load(second_source)
            self.assertEqual(first.document, second.document)
            self.assertEqual(compare(authored, second.value), ())
            shutil.copytree(root / "second", root / "relocated")
            shutil.rmtree(root / "original")
            shutil.rmtree(root / "first")
            shutil.rmtree(root / "second")
            relocated = load(root / "relocated/board.toml")
            self.assertEqual(compare(second.value, relocated.value), ())
            components.validate(relocated.value)
            code = "\n".join(components.pin_padstack_plan(relocated.value))
            self.assertEqual(code.count("(axlReplacePadstack"), 2)
            for refdes in ("R1", "R3"):
                self.assertIn(f'(pedaBoardPin "{refdes}" "2")', code)
            for refdes in ("R2", "R4"):
                self.assertNotIn(f'(pedaBoardPin "{refdes}" "2")', code)
            self.assertNotIn("legacy:replacement", code)
            rewritten = load(write_source(relocated.value, root / "third/board.toml"))
            self.assertEqual(relocated.document, rewritten.document)
            with self.assertRaises(PlainEDAError) as missing:
                replace(
                    authored,
                    placement=m.BoardPlacement(
                        (
                            replace(
                                occurrences[0],
                                pin_overrides=(m.PinOverride("2", padstack="MISSING"),),
                            ),
                            *occurrences[1:],
                        )
                    ),
                )
            self.assertEqual(missing.exception.diagnostic.code, "BOARD_DANGLING_PADSTACK_REFERENCE")
            conflict = replace(recipe, id=EntityId("other"), name="legacy:replacement")
            with self.assertRaises(PlainEDAError) as ambiguous:
                replace(authored, padstacks=(recipe, conflict))
            self.assertEqual(ambiguous.exception.diagnostic.code, "PADSTACK_REFERENCE_CONFLICT")
