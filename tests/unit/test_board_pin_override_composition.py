"""Bounded preflight for composing Board routing with occurrence-local pin recipes."""

import sys
import typing
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId
from plaineda.native.allegro.board.port import PROFILE
from plaineda.native.allegro.board.routing import plan as routing_plan
from tests.fixtures.board_component import component_sources
from tests.fixtures.board_real_components import real_component_region_board
from tests.fixtures.board_regions import (
    region_board as _region_board,
)
from tests.fixtures.board_regions import (
    spacing_region_class_board as _spacing_region_class_board,
)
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


def _board_with_circular_pin_override(root: Path) -> m.Board:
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
        port = typing.cast(engine.BoardPort, SimpleNamespace(profile=PROFILE))
        engine._require_board_debug_scope(board, port)  # pyright: ignore[reportPrivateUsage]

    def test_task170_route_composes_with_one_board_owned_circular_pin_padstack(self):
        with temporary_directory() as root:
            authored = _board_with_circular_pin_override(root / "fixture")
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

    def test_debug_scope_bounds_padstack_overrides_by_occurrence_and_recipe_profile(self):
        with temporary_directory() as root:
            authored = _board_with_circular_pin_override(root / "fixture")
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

            second_base_recipe = component_sources().padstacks[0]
            second_recipe = replace(
                second_base_recipe,
                id=EntityId("BOARD_CIRCULAR_PAD_B"),
                name="BOARD_CIRCULAR_PAD_B",
                pads=tuple(
                    replace(pad, shape="CIRCLE", width=D("0.8"), height=D("0.8"))
                    for pad in second_base_recipe.pads
                ),
            )
            second = replace(
                authored.placement.components[1],
                pin_overrides=(m.PinOverride("1", padstack=second_recipe.name),),
            )
            two_local_pins = replace(
                authored,
                padstacks=(*authored.padstacks, second_recipe),
                placement=replace(
                    authored.placement,
                    components=(component, second),
                ),
            )
            self._require_scope(two_local_pins)
            plan = routing_plan(two_local_pins)
            replacements = tuple(
                line for line in plan if "(axlReplacePadstack pedaLocalPin" in line
            )
            self.assertEqual(len(replacements), 2)
            self.assertTrue(any('"BOARD_CIRCULAR_PAD"' in line for line in replacements))
            self.assertTrue(any('"BOARD_CIRCULAR_PAD_B"' in line for line in replacements))

            third_existing_component = replace(
                authored.placement.components[0],
                refdes="U1",
                at=Point(D("70"), D("70")),
                pin_overrides=(m.PinOverride("1", padstack=override.padstack),),
            )
            three_overrides_two_recipes = replace(
                two_local_pins,
                placement=replace(
                    two_local_pins.placement,
                    components=(*two_local_pins.placement.components, third_existing_component),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._require_scope(three_overrides_two_recipes)
            self.assertIn(
                "pin_overrides=outside_bounded_one_per_occurrence_TOP_SMD_profile",
                caught.exception.diagnostic.location,
            )

            third_recipe = replace(
                second_base_recipe,
                id=EntityId("BOARD_CIRCULAR_PAD_C"),
                name="BOARD_CIRCULAR_PAD_C",
                pads=tuple(
                    replace(pad, shape="CIRCLE", width=D("0.7"), height=D("0.7"))
                    for pad in second_base_recipe.pads
                ),
            )
            third_component = replace(
                authored.placement.components[0],
                refdes="U1",
                at=Point(D("70"), D("70")),
                pin_overrides=(m.PinOverride("1", padstack=third_recipe.name),),
            )
            three_recipes = replace(
                authored,
                padstacks=(*authored.padstacks, second_recipe, third_recipe),
                placement=replace(
                    authored.placement,
                    components=(component, second, third_component),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._require_scope(three_recipes)
            self.assertIn(
                "pin_overrides=outside_bounded_one_per_occurrence_TOP_SMD_profile",
                caught.exception.diagnostic.location,
            )

            fourth = replace(
                authored.placement.components[0],
                refdes="U2",
                at=Point(D("80"), D("70")),
                pin_overrides=(m.PinOverride("1", padstack=second_recipe.name),),
            )
            four_occurrence_overrides = replace(
                two_local_pins,
                placement=replace(
                    two_local_pins.placement,
                    components=(
                        *two_local_pins.placement.components,
                        third_existing_component,
                        fourth,
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._require_scope(four_occurrence_overrides)
            self.assertIn(
                "pin_overrides=outside_bounded_one_per_occurrence_TOP_SMD_profile",
                caught.exception.diagnostic.location,
            )

            two_pins_on_one_occurrence = replace(
                authored,
                placement=replace(
                    authored.placement,
                    components=(
                        replace(
                            component,
                            pin_overrides=(
                                m.PinOverride("1", padstack=override.padstack),
                                m.PinOverride("2", padstack=override.padstack),
                            ),
                        ),
                        authored.placement.components[1],
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._require_scope(two_pins_on_one_occurrence)
            self.assertIn(
                "pin_overrides=outside_bounded_one_per_occurrence_TOP_SMD_profile",
                caught.exception.diagnostic.location,
            )

            non_local = replace(
                authored,
                placement=replace(
                    authored.placement,
                    components=(
                        replace(
                            component,
                            pin_overrides=(m.PinOverride("1", padstack="R0402_PAD"),),
                        ),
                        authored.placement.components[1],
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                self._require_scope(non_local)
            self.assertIn(
                "pin_padstack=outside_bounded_board_owned_circular_TOP_SMD_recipes",
                caught.exception.diagnostic.location,
            )

    def test_debug_scope_accepts_circle_recipe_but_refuses_unproven_rectangle(self):
        with temporary_directory() as root:
            authored = _board_with_circular_pin_override(root / "fixture")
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
                "pin_padstack=outside_bounded_board_owned_circular_TOP_SMD_recipes",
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

    def test_debug_scope_accepts_spacing_and_same_net_region_class_rules(self):
        # 1. Multi-region with SPACING and SAME_NET rules (matching verified native behavior)
        spacing_board = _spacing_region_class_board()
        self._require_scope(spacing_board)

        # 2. Single region with SPACING rule
        r_spacing = next(
            r for r in spacing_board.constraints.regions if r.name == "REGION_SPACING"
        )
        c_spacing = next(
            c for c in spacing_board.constraints.net_classes if c.name == "CLASS_SPACING"
        )
        cs_spacing = next(
            cs for cs in spacing_board.constraints.csets if cs.name == "REGION_SPACING"
        )
        net_spacing = next(
            n for n in spacing_board.logical.nets if n.name == "NET_SPACING"
        )
        single_spacing = replace(
            spacing_board,
            logical=replace(spacing_board.logical, nets=(net_spacing,)),
            constraints=replace(
                spacing_board.constraints,
                regions=(r_spacing,),
                net_classes=(c_spacing,),
                csets=(cs_spacing,),
            ),
        )
        self._require_scope(single_spacing)

        # 3. Single region with SAME_NET rule
        r_same_net = next(
            r for r in spacing_board.constraints.regions if r.name == "REGION_SAME_NET"
        )
        c_same_net = next(
            c for c in spacing_board.constraints.net_classes if c.name == "CLASS_SAME_NET"
        )
        cs_same_net = next(
            cs for cs in spacing_board.constraints.csets if cs.name == "REGION_SAME_NET"
        )
        net_same_net = next(
            n for n in spacing_board.logical.nets if n.name == "NET_SAME_NET"
        )
        single_same_net = replace(
            spacing_board,
            logical=replace(spacing_board.logical, nets=(net_same_net,)),
            constraints=replace(
                spacing_board.constraints,
                regions=(r_same_net,),
                net_classes=(c_same_net,),
                csets=(cs_same_net,),
            ),
        )
        self._require_scope(single_same_net)

        # 4. Composition of disjoint PHYSICAL and SAME_NET regions
        phys_board = _region_board()
        r_phys = phys_board.constraints.regions[0]
        c_phys = phys_board.constraints.net_classes[0]
        cs_phys = phys_board.constraints.csets[0]
        n_phys = phys_board.logical.nets[0]
        composed = replace(
            phys_board,
            logical=replace(phys_board.logical, nets=(n_phys, net_same_net)),
            constraints=replace(
                phys_board.constraints,
                regions=(r_phys, r_same_net),
                net_classes=(c_phys, c_same_net),
                csets=(cs_phys, cs_same_net),
            ),
        )
        self._require_scope(composed)

    def test_debug_scope_refuses_unmodeled_and_ambiguous_region_class_rules(self):
        base = _spacing_region_class_board()

        # Extra unreferenced CSet in region-only profile
        extra_cset = CSet(
            "EXTRA_CSET", "spacing", (ConstraintRule("shape_shape", D("0.2")),)
        )
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base,
                    constraints=replace(
                        base.constraints, csets=(*base.constraints.csets, extra_cset)
                    ),
                )
            )
        self.assertIn(
            "csets=requires_declared_region_and_global_csets",
            caught.exception.diagnostic.location,
        )

        # Extra unreferenced NetClass in region-only profile
        extra_cls = m.NetClass("EXTRA_CLASS", m.NetClassDomain.SPACING)
        extra_net = m.Net("EXTRA_NET", classes=m.NetClassMemberships(spacing="EXTRA_CLASS"))
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base,
                    logical=replace(base.logical, nets=(*base.logical.nets, extra_net)),
                    constraints=replace(
                        base.constraints, net_classes=(*base.constraints.net_classes, extra_cls)
                    ),
                )
            )
        self.assertIn(
            "net_classes=region_only_profile_requires_direct_region_owners",
            caught.exception.diagnostic.location,
        )

        # Spacing CSet with multiple rules
        multi_rule_cset = CSet(
            "REGION_SPACING",
            "spacing",
            (ConstraintRule("shape_shape", D("0.2")), ConstraintRule("line_line", D("0.2"))),
        )
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base,
                    constraints=replace(
                        base.constraints, csets=(multi_rule_cset, base.constraints.csets[1])
                    ),
                )
            )
        self.assertIn(
            "cset=REGION_SPACING:outside_characterized_cset_profile",
            caught.exception.diagnostic.location,
        )

        # Spacing CSet with zero value
        zero_val_cset = CSet(
            "REGION_SPACING", "spacing", (ConstraintRule("shape_shape", D("0")),)
        )
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base,
                    constraints=replace(
                        base.constraints, csets=(zero_val_cset, base.constraints.csets[1])
                    ),
                )
            )
        self.assertIn(
            "cset=REGION_SPACING:outside_characterized_cset_profile",
            caught.exception.diagnostic.location,
        )

        # Spacing CSet with layers
        layer_cset = CSet(
            "REGION_SPACING",
            "spacing",
            (ConstraintRule("shape_shape", D("0.2")),),
            layers=(CSetLayerGroup(("TOP",), (ConstraintRule("shape_shape", D("0.2")),)),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base,
                    constraints=replace(
                        base.constraints, csets=(layer_cset, base.constraints.csets[1])
                    ),
                )
            )
        self.assertIn(
            "cset=REGION_SPACING:outside_characterized_cset_profile",
            caught.exception.diagnostic.location,
        )

        # Spacing CSet locked
        locked_cset = replace(base.constraints.csets[0], locked=True)
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base,
                    constraints=replace(
                        base.constraints, csets=(locked_cset, base.constraints.csets[1])
                    ),
                )
            )
        self.assertIn(
            "cset=REGION_SPACING:outside_characterized_cset_profile",
            caught.exception.diagnostic.location,
        )

        # Net with direct cset override outside profile
        net_cset = replace(
            base.logical.nets[0], csets=m.NetCSetAssignments(spacing="REGION_SPACING")
        )
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base, logical=replace(base.logical, nets=(net_cset, base.logical.nets[1]))
                )
            )
        self.assertIn(
            "net_owners=NET_SPACING:outside_direct_membership_profile",
            caught.exception.diagnostic.location,
        )

        # Net with properties outside profile
        net_prop = replace(base.logical.nets[0], properties=(m.Property("NOTE", "value"),))
        with self.assertRaises(PlainEDAError) as caught:
            self._require_scope(
                replace(
                    base, logical=replace(base.logical, nets=(net_prop, base.logical.nets[1]))
                )
            )
        self.assertIn(
            "net_owners=NET_SPACING:outside_direct_membership_profile",
            caught.exception.diagnostic.location,
        )


if __name__ == "__main__":
    unittest.main()
