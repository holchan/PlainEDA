"""Bounded preflight for composing Board routing with one local circular pin recipe."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.native.allegro.board.port import PROFILE
from plaineda.native.allegro.board.routing import plan as routing_plan
from tests.fixtures.board_component import component_sources
from tests.fixtures.board_real_components import real_component_region_board
from tests.support import temporary_directory


def _circular_recipe() -> m.Padstack:
    base = component_sources().padstacks[0]
    return replace(
        base,
        id=EntityId("BOARD_CIRCULAR_PAD"),
        name="BOARD_CIRCULAR_PAD",
        pads=tuple(
            replace(pad, shape="CIRCLE", width=D("0.9"), height=D("0.9"))
            for pad in base.pads
        ),
    )


def _task170_with_circular_pin(root) -> m.Board:
    root.mkdir(parents=True, exist_ok=True)
    board = real_component_region_board(root, routed=True)
    recipe = _circular_recipe()
    components = tuple(
        replace(component, pin_overrides=(m.PinOverride("2", padstack=recipe.name),))
        if component.refdes == "R1"
        else component
        for component in board.placement.components
    )
    return replace(
        board,
        padstacks=(*board.padstacks, recipe),
        placement=replace(board.placement, components=components),
    )


class BoardTask179CompositionTests(unittest.TestCase):
    def _require_scope(self, board: m.Board) -> None:
        engine._require_board_debug_scope(board, SimpleNamespace(profile=PROFILE))

    def test_task170_route_composes_with_one_board_owned_circular_pin_padstack(self):
        with temporary_directory() as root:
            authored = _task170_with_circular_pin(root / "fixture")
            self._require_scope(authored)

            with temporary_directory() as source_root:
                manifest = source.write_source(authored, source_root / "board.toml")
                reopened = source.load(manifest)
                self.assertEqual(reopened.document, source.data(authored))
                self.assertEqual(reopened.value.placement, authored.placement)
                self.assertEqual(
                    {item.name for item in reopened.value.padstacks},
                    {item.name for item in authored.padstacks},
                )
                circular = next(
                    item
                    for item in reopened.value.padstacks
                    if item.name == "BOARD_CIRCULAR_PAD"
                )
                self.assertEqual({pad.shape for pad in circular.pads}, {"CIRCLE"})
                self.assertEqual(
                    {(pad.width, pad.height) for pad in circular.pads},
                    {(D("0.9"), D("0.9"))},
                )

            native_plan = routing_plan(authored)
            component_create = next(
                index
                for index, line in enumerate(native_plan)
                if '(axlDBCreateComponent "R1"' in line
            )
            local_replacement = next(
                index
                for index, line in enumerate(native_plan)
                if '(axlReplacePadstack pedaLocalPin "BOARD_CIRCULAR_PAD")' in line
            )
            self.assertLess(component_create, local_replacement)
            self.assertEqual(
                sum("(axlReplacePadstack pedaLocalPin" in line for line in native_plan),
                1,
            )
            self.assertEqual(
                sum(
                    '(axlDBCreateVia (arrayref pedaPadstacks "BOARD_THROUGH")' in line
                    for line in native_plan
                ),
                2,
            )

    def test_debug_scope_refuses_other_pin_override_semantics_but_not_pin_identity(self):
        with temporary_directory() as root:
            authored = _task170_with_circular_pin(root / "fixture")
            component = next(item for item in authored.placement.components if item.refdes == "R1")
            override = component.pin_overrides[0]

            adversarial = (
                replace(override, no_connect=True),
                replace(override, properties=(m.Property("NOTE", "value"),)),
            )
            for changed in adversarial:
                with self.subTest(override=changed):
                    altered = replace(
                        authored,
                        placement=replace(
                            authored.placement,
                            components=(
                                replace(component, pin_overrides=(changed,)),
                                *tuple(
                                    item
                                    for item in authored.placement.components
                                    if item.refdes != "R1"
                                ),
                            ),
                        ),
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        self._require_scope(altered)
                    self.assertEqual(
                        caught.exception.diagnostic.code,
                        "BOARD_DEBUG_PROFILE_UNSUPPORTED",
                    )

            # The scope is structural: any single numbered occurrence pin can
            # select the recipe; it is not tied to the native fixture's pin 2.
            pin_one = replace(
                authored,
                placement=replace(
                    authored.placement,
                    components=(
                        replace(component, pin_overrides=(replace(override, pin="1"),)),
                        *tuple(
                            item
                            for item in authored.placement.components
                            if item.refdes != "R1"
                        ),
                    ),
                ),
            )
            self._require_scope(pin_one)

            second = replace(
                authored.placement.components[1],
                pin_overrides=(m.PinOverride("1", padstack=override.padstack),),
            )
            two_local_pins = replace(
                authored,
                placement=replace(
                    authored.placement,
                    components=(component, second),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._require_scope(two_local_pins)
            self.assertIn("pin_overrides=outside_single", caught.exception.diagnostic.location)

    def test_debug_scope_accepts_circle_recipe_but_refuses_unproven_rectangle(self):
        with temporary_directory() as root:
            authored = _task170_with_circular_pin(root / "fixture")
            recipe = next(item for item in authored.padstacks if item.name == "BOARD_CIRCULAR_PAD")
            rectangular = replace(
                recipe,
                pads=tuple(
                    replace(pad, shape="RECTANGLE", width=D("0.7"), height=D("0.5"))
                    for pad in recipe.pads
                ),
            )
            altered = replace(
                authored,
                padstacks=tuple(
                    rectangular if item.name == recipe.name else item
                    for item in authored.padstacks
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._require_scope(altered)
            self.assertIn(
                "pin_padstack=outside_single_board_owned_circular_TOP_SMD_recipe",
                caught.exception.diagnostic.location,
            )

            circular = replace(
                recipe,
                pads=tuple(
                    replace(pad, width=D("0.7"), height=D("0.7"))
                    for pad in recipe.pads
                ),
            )
            alternate_circular = replace(
                authored,
                padstacks=tuple(
                    circular if item.name == recipe.name else item
                    for item in authored.padstacks
                ),
            )
            self._require_scope(alternate_circular)


if __name__ == "__main__":
    unittest.main()
