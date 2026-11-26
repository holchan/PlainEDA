"""Component preflight and definition comparisons preserve actual native facts."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.properties import Definition
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components, connections
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.build import plan as footprint_build_plan
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board, component_sources
from tests.fixtures.board_real_components import real_component_region_board
from tests.support import temporary_directory
from tests.unit.test_board_order import graph


class BoardComponentTests(unittest.TestCase):
    def test_pin_no_connect_requires_an_exact_boolean_before_native_resources(self):
        with temporary_directory() as root:
            board = component_board(root)
            component = board.placement.components[0]
            for value in (0, 1, D(0), D(1), "true", "false", (), []):
                changed = replace(
                    board,
                    placement=m.BoardPlacement(
                        (replace(component, pin_overrides=(m.PinOverride("1", no_connect=value),)),)
                    ),
                )
                with (
                    self.subTest(value=value),
                    patch.object(Runtime, "run") as run,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    components.resources(changed, root / "unused", Runtime(root, "Allegro_Test"))
                run.assert_not_called()
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                )
                self.assertEqual(
                    caught.exception.diagnostic.location,
                    "placement.components[R1].pin_overrides[1].no_connect",
                )

    def test_pin_no_connect_boolean_controls_keep_their_distinct_plans(self):
        with temporary_directory() as root:
            board = component_board(root)
            self.assertEqual(components.pin_assignments_plan(board), ())
            for value in (True, False):
                changed = replace(
                    board,
                    placement=m.BoardPlacement(
                        (
                            replace(
                                board.placement.components[0],
                                pin_overrides=(m.PinOverride("1", no_connect=value),),
                            ),
                        )
                    ),
                )
                code = "\n".join(components.pin_assignments_plan(changed))
                with self.subTest(value=value):
                    if value:
                        self.assertIn('(list "NO_DRC" t)', code)
                        self.assertIn('(axlDBAssignNet (pedaBoardPin "R1" "1") nil)', code)
                    else:
                        self.assertIn('(axlDBDeleteProp (list (pedaBoardPin "R1" "1"))', code)
                        self.assertNotIn("axlDBAssignNet", code)

    def test_fixed_occurrence_model_requires_an_exact_boolean(self):
        unfixed = m.Component("R1", "R0402", Point(D(0), D(0)))
        fixed = m.Component("R2", "R0402", Point(D(1), D(0)), fixed=True)
        self.assertIs(unfixed.fixed, False)
        self.assertIs(fixed.fixed, True)

        for value in (1, 0, "true", None):
            with self.subTest(value=value), self.assertRaises(PlainEDAError) as caught:
                replace(unfixed, fixed=value)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_EXPECTED_BOOLEAN")
            self.assertEqual(caught.exception.diagnostic.location, "placement.components.fixed")

    def test_two_distinct_real_package_masters_keep_natural_pin_and_unit_facts(self):
        with temporary_directory() as root:
            board = real_component_region_board(root)
            components.validate(board)
            code = "\n".join(components.plan(board))

            self.assertEqual(
                {item.id.value: item.footprint.units.name for item in board.footprints},
                {"R0402": "mm", "SMC0402": "mil"},
            )
            smc = next(item.footprint for item in board.footprints if item.id.value == "SMC0402")
            smc_sources = Sources.resolved(smc)
            self.assertEqual(len(smc_sources.artworks), 3)
            self.assertEqual(len(smc_sources.texts), 3)
            self.assertEqual(
                {item.name: item.data_type for item in smc_sources.definitions},
                {
                    "PACKAGE_HEIGHT_MAX": "DESIGN_UNITS",
                    "PACKAGE_HEIGHT_MIN": "DESIGN_UNITS",
                },
            )
            place_boundary = next(
                entity
                for artwork in smc_sources.artworks
                for entity in artwork.entities
                if entity.layer == "PACKAGE GEOMETRY/PLACE_BOUND_TOP"
            )
            self.assertEqual(
                dict(place_boundary.properties.entries),
                {"PACKAGE_HEIGHT_MAX": 1, "PACKAGE_HEIGHT_MIN": 0},
            )
            smc_design = smc.section("design")
            smc_extents = smc_design.require("extents")
            self.assertEqual((smc.units.name, smc.units.accuracy), ("mil", 1))
            self.assertEqual(
                tuple(smc_extents.require(field) for field in ("min_x", "min_y", "max_x", "max_y")),
                (-637, -637, 979, 979),
            )
            self.assertEqual(smc_design.get("source"), "")
            self.assertIn(
                "(axlDBChangeDesignExtents (list (list -637 -637) (list 979 979)))",
                footprint_build_plan(smc),
            )
            self.assertIn('axlDBCreateComponent "R1" "R0402_DEVICE" "R0402"', code)
            self.assertIn('axlDBCreateComponent "C1" "SMC0402_DEVICE" "SMC0402"', code)
            self.assertIn("PINCOUNT 2", code)
            self.assertIn("PINORDER 'MODEL' 1 2", code)
            self.assertIn("FUNCTION G1 'MODEL' 1 2", code)
            self.assertIn('(list "PLACEMENT_NOTE" "real source master")', code)
            self.assertEqual(
                {net.name: net.pins for net in board.logical.nets},
                {"NET_A": ("R1.1", "C1.1"), "NET_B": ("R1.2", "C1.2")},
            )

            changed_design = smc_design.with_field("design_type", "FLASH")
            changed_sources = replace(Sources.resolved(smc), design=changed_design)
            changed = changed_sources.write(root / "non-package", root / "state")
            with self.assertRaises(PlainEDAError) as caught:
                components.validate_definition(
                    board, replace(board.footprints[1], footprint=changed)
                )
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT")

    def test_package_property_dictionaries_must_not_conflict_across_packages(self):
        with temporary_directory() as root:
            board = real_component_region_board(root)
            definition = board.footprints[0]
            sources = Sources.resolved(definition.footprint)
            artwork = sources.artworks[0]
            entity = artwork.entities[0]
            changed_entity = replace(
                entity,
                properties=entity.properties.with_field("PACKAGE_HEIGHT_MAX", D("1")),
            )
            changed_artwork = artwork.with_entities(
                tuple(changed_entity if item is entity else item for item in artwork.entities)
            )
            conflicting_source = replace(
                sources,
                artworks=tuple(
                    changed_artwork if item is artwork else item for item in sources.artworks
                ),
                definitions=(
                    Definition(
                        "PACKAGE_HEIGHT_MAX", "DISTANCE", ("shapes",), False, "", None, None
                    ),
                ),
            )
            changed_footprint = conflicting_source.write(
                root / "conflicting-package", root / "conflicting-state"
            )
            conflicting = replace(
                board,
                footprints=(
                    replace(definition, footprint=changed_footprint),
                    board.footprints[1],
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                components.validate(conflicting)
            self.assertEqual(
                caught.exception.diagnostic.location,
                "footprints.properties.definitions[PACKAGE_HEIGHT_MAX]",
            )

    def test_component_refdes_master_and_pin_memberships_fail_closed(self):
        with temporary_directory() as root:
            board = real_component_region_board(root)
            first, second = board.placement.components
            cases = (
                (
                    "duplicate refdes",
                    lambda: replace(
                        board,
                        placement=m.BoardPlacement((first, replace(second, refdes="R1"))),
                    ),
                    "BOARD_DUPLICATE_KEY",
                ),
                (
                    "missing master",
                    lambda: replace(
                        board,
                        placement=m.BoardPlacement((first, replace(second, footprint="ABSENT"))),
                    ),
                    "BOARD_DANGLING_FOOTPRINT_REFERENCE",
                ),
                (
                    "unknown physical pin",
                    lambda: replace(
                        board,
                        logical=replace(
                            board.logical,
                            nets=(
                                replace(board.logical.nets[0], pins=("R1.3", "C1.1")),
                                board.logical.nets[1],
                            ),
                        ),
                    ),
                    "BOARD_DANGLING_PIN_REFERENCE",
                ),
                (
                    "pin assigned to two nets",
                    lambda: replace(
                        board,
                        logical=replace(
                            board.logical,
                            nets=(
                                board.logical.nets[0],
                                replace(board.logical.nets[1], pins=("R1.1", "C1.2")),
                            ),
                        ),
                    ),
                    "BOARD_CONTRADICTORY_PIN_NET",
                ),
            )
            for name, build_candidate, code in cases:
                with self.subTest(case=name), self.assertRaises(PlainEDAError) as caught:
                    components.plan(build_candidate())
                self.assertEqual(caught.exception.diagnostic.code, code)

    def test_local_pin_recipe_resource_is_created_before_occurrence_binding(self):
        with temporary_directory() as root:
            board = component_board(root)
            recipe = replace(
                component_sources().padstacks[0],
                id=EntityId("BOARD_LOCAL_PAD"),
                name="BOARD_LOCAL_PAD",
            )
            first = replace(
                board.placement.components[0],
                pin_overrides=(m.PinOverride("2", padstack=recipe.name),),
            )
            authored = replace(
                board,
                padstacks=(recipe,),
                placement=m.BoardPlacement((first,)),
            )
            code = "\n".join(plan(authored))
            recipe_creation = code.index('(axlDBCreatePadStack "BOARD_LOCAL_PAD"')
            component_creation = code.index('(axlDBCreateComponent "R1"')
            local_binding = code.index('(axlReplacePadstack pedaLocalPin "BOARD_LOCAL_PAD")')
            self.assertLess(recipe_creation, component_creation)
            self.assertLess(component_creation, local_binding)
            self.assertIn(
                '(unless (and (equal pedaLocalPin->name "BOARD_LOCAL_PAD") '
                "pedaLocalPin->isExploded)",
                code,
            )

    def test_circular_local_pin_recipe_is_typed_and_replaced_on_the_selected_pin(self):
        with temporary_directory() as root:
            board = component_board(root, 2)
            recipe = replace(
                component_sources().padstacks[0],
                id=EntityId("BOARD_CIRCULAR_PAD"),
                name="BOARD_CIRCULAR_PAD",
                pads=tuple(
                    replace(pad, shape="CIRCLE", width=D(".9"), height=D(".9"))
                    for pad in component_sources().padstacks[0].pads
                ),
            )
            first, second = board.placement.components
            first = replace(
                first,
                pin_overrides=(m.PinOverride("2", padstack=recipe.name),),
            )
            authored = replace(
                board,
                padstacks=(recipe,),
                placement=m.BoardPlacement((first, second)),
            )

            source = write_source(authored, root / "authored/board.toml")
            self.assertEqual(compare(authored, load(source).value), ())
            code = "\n".join(plan(authored))
            self.assertIn("?figure 'CIRCLE", code)
            self.assertIn('(axlReplacePadstack pedaLocalPin "BOARD_CIRCULAR_PAD")', code)
            self.assertIn(
                '(unless (and (equal pedaLocalPin->name "BOARD_CIRCULAR_PAD") '
                "pedaLocalPin->isExploded)",
                code,
            )
            self.assertEqual(code.count("(axlReplacePadstack pedaLocalPin"), 1)

            unsupported = replace(
                recipe,
                pads=(replace(recipe.pads[0], shape="SQUARE"), *recipe.pads[1:]),
            )
            with self.assertRaises(PlainEDAError) as caught:
                plan(replace(authored, padstacks=(unsupported,)))
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_VIA")

    def test_circular_pin_binding_reader_and_comparator_preserve_exact_owner(self):
        def native(key: str, kind: str, **fields: object) -> NativeObject:
            return NativeObject(
                key,
                Fields(tuple(sorted({"objType": kind, **fields}.items()))),
                None,
            )

        package = native("package", "symdef", type="PACKAGE")
        symbol = native(
            "symbol",
            "symbol",
            component=Foreign("component"),
            isMirrored=None,
            layer="TOP",
            mirrorType="NO",
            name="R0402",
            rotation=D(0),
            xy=(D(20), D(20)),
        )
        second_symbol = native(
            "symbol-2",
            "symbol",
            component=Foreign("component-2"),
            isMirrored=None,
            layer="TOP",
            mirrorType="NO",
            name="R0402",
            rotation=D(0),
            xy=(D(30), D(25)),
        )
        component = native("component", "component", name="R1", symbol=Foreign("symbol"))
        second_component = native("component-2", "component", name="R2", symbol=Foreign("symbol-2"))
        root = native(
            "root",
            "design",
            components=(Foreign("component"), Foreign("component-2")),
            symdefs=(Foreign("package"),),
        )
        inherited = native("pin-inherited", "pin", isExploded=None, name="R0402_PAD")
        circular = native("pin-circular", "pin", isExploded=True, name="BOARD_CIRCULAR_PAD")
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (
                root,
                component,
                symbol,
                second_component,
                second_symbol,
                package,
                inherited,
                circular,
            ),
            (),
            (),
            (),
        )
        with temporary_directory() as directory:
            authored_base = component_board(directory, 2)
            recipe = replace(
                component_sources().padstacks[0],
                id=EntityId("BOARD_CIRCULAR_PAD"),
                name="BOARD_CIRCULAR_PAD",
                pads=tuple(
                    replace(pad, shape="CIRCLE", width=D(".9"), height=D(".9"))
                    for pad in component_sources().padstacks[0].pads
                ),
            )
            first, second = authored_base.placement.components
            first = replace(
                first,
                pin_overrides=(m.PinOverride("2", padstack=recipe.name),),
            )
            authored = replace(
                authored_base,
                padstacks=(recipe,),
                placement=m.BoardPlacement((first, second)),
            )
            with (
                patch.object(components, "read_units", return_value=Units("mm", 4)),
                patch.object(
                    components,
                    "package_pin_recipes",
                    return_value={"R0402": {"1": "R0402_PAD", "2": "R0402_PAD"}},
                ),
                patch.object(
                    connections,
                    "pins",
                    return_value={
                        "R1.1": inherited,
                        "R1.2": circular,
                        "R2.1": inherited,
                        "R2.2": inherited,
                    },
                ),
            ):
                actual_placement = components.read_placement(observed)

            self.assertEqual(actual_placement.components[0].pin_overrides[0].padstack, recipe.name)
            actual = replace(authored, placement=actual_placement)
            self.assertEqual(compare(authored, actual), ())

            missing = replace(
                authored,
                placement=m.BoardPlacement((replace(first, pin_overrides=()), second)),
            )
            self.assertNotEqual(compare(authored, missing), ())

    def test_local_pin_recipe_must_resolve_to_a_declared_recipe(self):
        with temporary_directory() as root:
            board = component_board(root)
            first = replace(
                board.placement.components[0],
                pin_overrides=(m.PinOverride("2", padstack="MISSING_PAD"),),
            )
            with self.assertRaises(PlainEDAError) as caught:
                replace(board, placement=m.BoardPlacement((first,)))
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DANGLING_PADSTACK_REFERENCE")
            self.assertEqual(
                caught.exception.diagnostic.location,
                "placement.components[R1].pin_overrides[2].padstack",
            )

    def test_fixed_reader_rejects_nonboolean_and_duplicate_values(self):
        symbol = NativeObject("symbol", Fields((("objType", "symbol"),)), None)
        self.assertFalse(components.read_fixed(symbol))
        self.assertTrue(components.read_fixed(replace(symbol, properties=(("FIXED", True),))))
        for props in (
            (("FIXED", 1),),
            (("FIXED", D(1)),),
            (("FIXED", None),),
            (("FIXED", "TRUE"),),
            (("FIXED", True), ("FIXED", True)),
        ):
            with self.subTest(props=props), self.assertRaises(PlainEDAError):
                components.read_fixed(replace(symbol, properties=props))

    def test_placed_symbol_reader_refuses_undeclared_native_properties(self):
        with self.assertRaises(PlainEDAError) as caught:
            components.read_symbol_properties(
                (("UNDECLARED_NATIVE_FACT", "value"),), {}, Units("mm", 4)
            )
        self.assertEqual(
            caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
        )
        self.assertEqual(caught.exception.diagnostic.location, "UNDECLARED_NATIVE_FACT")

    def test_pin_control_names_do_not_hide_declared_symbol_properties(self):
        with temporary_directory() as root:
            board = component_board(root, 2)
            first, second = board.placement.components
            for name in ("NC", "NO_NET", "NO_DRC"):
                with self.subTest(name=name):
                    definition = m.PropertyDefinition(name, "STRING", ("symbols",))
                    assignment = m.Property(name, "occurrence-only")
                    authored = replace(
                        board,
                        properties=m.BoardProperties(definitions=(definition,)),
                        placement=m.BoardPlacement(
                            (replace(first, properties=(assignment,)), second)
                        ),
                    )
                    code = "\n".join(components.plan(authored))
                    self.assertIn(f'(list "{name}" "occurrence-only")', code)
                    self.assertEqual(
                        components.read_symbol_properties(
                            ((name, assignment.value),),
                            {name.casefold(): definition},
                            authored.units,
                        ),
                        (assignment,),
                    )
                    self.assertEqual(second.properties, ())

    def test_pin_control_names_on_symbols_require_their_own_dictionary(self):
        for name in ("NC", "NO_NET", "NO_DRC"):
            for definitions in (
                {},
                {name.casefold(): m.PropertyDefinition(name, "STRING", ("pins",))},
            ):
                with self.subTest(name=name, definitions=definitions):
                    with self.assertRaises(PlainEDAError) as caught:
                        components.read_symbol_properties(
                            ((name, "value"),), definitions, Units("mm", 4)
                        )
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                    )
                    self.assertEqual(caught.exception.diagnostic.location, name)

    def test_dedicated_component_controls_remain_scoped_to_their_native_owner(self):
        self.assertEqual(
            components.read_symbol_properties((("FIXED", True),), {}, Units("mm", 4)), ()
        )
        for name in ("NC", "NO_NET", "NO_DRC"):
            with self.subTest(name=name):
                self.assertEqual(
                    components.read_symbol_properties(
                        ((name, True),), {}, Units("mm", 4), target_scope="pins"
                    ),
                    (),
                )
        with self.assertRaises(PlainEDAError) as caught:
            components.read_symbol_properties(
                (("FIXED", True),), {}, Units("mm", 4), target_scope="pins"
            )
        self.assertEqual(caught.exception.diagnostic.location, "FIXED")

    def test_audit_preserves_fixed_owner_definition_and_occurrence_multiplicity(self):
        base = graph()
        symbol = NativeObject(
            "placed",
            Fields((("objType", "symbol"), ("component", Foreign("u1")))),
            (("FIXED", True),),
        )
        definition = NativeObject("definition", Fields((("objType", "symdef"),)), None)
        observed = replace(base, objects=(*base.objects, symbol, definition))
        for owner in ("u1", "definition", None):
            changed = replace(
                observed,
                objects=tuple(
                    replace(item, properties=(("FIXED", True),))
                    if item.locator == owner
                    else replace(item, properties=None)
                    if item.locator == "placed"
                    else item
                    for item in observed.objects
                ),
            )
            with self.subTest(owner=owner):
                self.assertNotEqual(differences(observed, changed), ())
        duplicated = replace(
            observed, objects=(*observed.objects, replace(symbol, locator="other"))
        )
        self.assertNotEqual(differences(observed, duplicated), ())

    def test_preflight_and_plan_use_the_declared_package_and_occurrences(self):
        with temporary_directory() as root:
            board = component_board(root, 2)
            code = "\n".join(plan(board))
            self.assertIn('axlDBCreateComponent "R1" "R0402_DEVICE" "R0402"', code)
            self.assertIn('axlDBCreateComponent "R2"', code)
            self.assertIn("(list 20 20)", code)
            self.assertIn("(list 30 25)", code)
            self.assertNotIn("Attachment", code)

    def test_typed_occurrence_assignments_follow_dictionary_and_symbol_creation(self):
        with temporary_directory() as root:
            board = component_board(root, 2)
            first, second = board.placement.components
            definitions = (
                m.PropertyDefinition("BOARD_NOTE", "STRING", ("symbols",)),
                m.PropertyDefinition("BOARD_COUNT", "INTEGER", ("symbols",)),
            )
            authored = replace(
                board,
                properties=m.BoardProperties(definitions=definitions),
                placement=m.BoardPlacement(
                    (
                        replace(
                            first,
                            fixed=True,
                            properties=(
                                m.Property("BOARD_NOTE", "authored"),
                                m.Property("BOARD_COUNT", 7),
                            ),
                        ),
                        second,
                    )
                ),
            )
            code = "\n".join(plan(authored))
            dictionary = code.index('axlDBCreatePropDictEntry "BOARD_NOTE"')
            creation = code.index('(axlDBCreateComponent "R1"')
            fixed = code.index('(list "FIXED" t)')
            assignment = code.index('(list "BOARD_NOTE" "authored")')
            self.assertLess(dictionary, creation)
            self.assertLess(creation, fixed)
            self.assertLess(fixed, assignment)
            self.assertIn('(list "BOARD_COUNT" 7)', code)
            self.assertEqual(code.count('(list "BOARD_NOTE" "authored")'), 1)
            self.assertNotIn('(list "BOARD_NOTE"', code[assignment + 1 :])

    def test_occurrence_assignment_requires_a_matching_typed_symbol_dictionary(self):
        with temporary_directory() as root:
            board = component_board(root)
            component = replace(
                board.placement.components[0],
                properties=(m.Property("BOARD_COUNT", "seven"),),
            )
            definitions = (m.PropertyDefinition("BOARD_COUNT", "INTEGER", ("symbols",)),)
            invalid = replace(
                board,
                properties=m.BoardProperties(definitions=definitions),
                placement=m.BoardPlacement((component,)),
            )
            with self.assertRaises(PlainEDAError):
                plan(invalid)

            undeclared = replace(
                board,
                placement=m.BoardPlacement(
                    (replace(component, properties=(m.Property("AUTHOR", "value"),)),)
                ),
            )
            with self.assertRaises(PlainEDAError):
                plan(undeclared)

    def test_pin_assignments_resolve_numbered_occurrence_owner_after_component_creation(self):
        with temporary_directory() as root:
            board = component_board(root, 2)
            first, second = board.placement.components
            authored = replace(
                board,
                properties=m.BoardProperties(
                    definitions=(
                        m.PropertyDefinition("BOARD_PIN_NOTE", "STRING", ("pins",)),
                        m.PropertyDefinition("BOARD_PIN_COUNT", "INTEGER", ("pins",)),
                    )
                ),
                placement=m.BoardPlacement(
                    (
                        replace(
                            first,
                            pin_overrides=(
                                m.PinOverride("1", properties=(m.Property("BOARD_PIN_COUNT", 4),)),
                                m.PinOverride(
                                    "2", properties=(m.Property("BOARD_PIN_NOTE", "terminal"),)
                                ),
                            ),
                        ),
                        second,
                    )
                ),
            )
            code = "\n".join(plan(authored))
            lookup = code.index("(defun pedaBoardPin")
            component_creation = code.index('(axlDBCreateComponent "R1"')
            pin_one = code.index('(pedaBoardPin "R1" "1")')
            pin_two = code.index('(pedaBoardPin "R1" "2")')
            self.assertLess(component_creation, lookup)
            self.assertLess(lookup, pin_one)
            self.assertLess(pin_one, pin_two)
            self.assertIn(
                '(axlDBAddProp (list (pedaBoardPin "R1" "1")) (list (list "BOARD_PIN_COUNT" 4)))',
                code,
            )
            self.assertIn(
                '(axlDBAddProp (list (pedaBoardPin "R1" "2")) '
                '(list (list "BOARD_PIN_NOTE" "terminal")))',
                code,
            )
            self.assertNotIn('(pedaBoardPin "R2"', code)

    def test_pin_property_scope_must_match_the_physical_pin_owner(self):
        with temporary_directory() as root:
            board = component_board(root)
            component = replace(
                board.placement.components[0],
                pin_overrides=(
                    m.PinOverride("1", properties=(m.Property("BOARD_NOTE", "value"),)),
                ),
            )
            symbol_dictionary = m.PropertyDefinition("BOARD_NOTE", "STRING", ("symbols",))
            authored = replace(
                board,
                properties=m.BoardProperties(definitions=(symbol_dictionary,)),
                placement=m.BoardPlacement((component,)),
            )
            with self.assertRaises(PlainEDAError):
                plan(authored)

    def test_unproved_occurrence_controls_and_definition_globals_refuse_before_native_work(self):
        with temporary_directory() as root:
            board = component_board(root)
            for component in (
                replace(board.placement.components[0], rotation=D("45.0001")),
                replace(board.placement.components[0], properties=(m.Property("AUTHOR", "keep"),)),
            ):
                changed = replace(board, placement=m.BoardPlacement(components=(component,)))
                with (
                    self.subTest(component=component),
                    patch.object(Runtime, "run") as run,
                    self.assertRaises(PlainEDAError),
                ):
                    components.resources(changed, Path("unused"), Runtime(root, "Allegro_Test"))
                run.assert_not_called()
            sources = component_sources()
            sources = replace(
                sources,
                design=sources.design.with_field(
                    "extents", sources.design.require("extents").with_field("max_x", D(100))
                ),
            )
            footprint = sources.write(root / "unsupported", root / "state")
            changed = replace(board, footprints=(m.FootprintDefinition(footprint.id, footprint),))
            components.validate(changed)
            self.assertIn(
                "(axlDBChangeDesignExtents (list (list -10 -10) (list 100 10)))",
                footprint_build_plan(footprint),
            )
            global_sources = replace(
                sources,
                definitions=(
                    Definition("BOARD_GLOBAL_NOTE", "STRING", ("designs",), False, "", None, None),
                ),
            )
            global_footprint = global_sources.write(root / "unsupported-global", root / "state")
            global_board = replace(
                board,
                footprints=(m.FootprintDefinition(global_footprint.id, global_footprint),),
            )
            with self.assertRaises(PlainEDAError):
                plan(global_board)

    def test_fixed_is_written_on_the_placed_occurrence(self):
        with temporary_directory() as root:
            board = component_board(root, 2)
            first, second = board.placement.components
            changed = replace(
                board, placement=m.BoardPlacement(components=(replace(first, fixed=True), second))
            )
            code = "\n".join(plan(changed))
            self.assertEqual(code.count('(list "FIXED" t)'), 1)
            self.assertIn("(axlDBAddProp (list pedaPlaced)", code)

    def test_pin_overrides_refuse_with_exact_context_before_native_work(self):
        with temporary_directory() as root:
            board = component_board(root)
            for override in (
                m.PinOverride("1", properties=(m.Property("USER_NOTE", "pin"),)),
                m.PinOverride("1"),
            ):
                changed = replace(
                    board,
                    placement=m.BoardPlacement(
                        (replace(board.placement.components[0], pin_overrides=(override,)),)
                    ),
                )
                with (
                    self.subTest(override=override),
                    patch.object(Runtime, "run") as run,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    components.resources(changed, root / "unused", Runtime(root, "Allegro_Test"))
                run.assert_not_called()
                expected_location = (
                    "placement.components[R1].pin_overrides[1].properties[USER_NOTE]"
                    if override.properties
                    else "placement.components[R1].pin_overrides[1]"
                )
                self.assertEqual(
                    caught.exception.diagnostic.location,
                    expected_location,
                )

    def test_block_key_rename_preserves_binding_but_native_fields_stay_exact(self):
        with temporary_directory() as root:
            sources = component_sources()
            original = sources.write(root / "original", root / "state")
            key = EntityId("renamed-reference-block")
            renamed = replace(
                sources,
                text_blocks=(replace(sources.text_blocks[0], id=key),),
                texts=(replace(sources.texts[0], block=key),),
            )
            rewritten = renamed.write(root / "renamed", root / "state")
            self.assertEqual(original.semantic_state, rewritten.semantic_state)
            self.assertEqual(original.definition_state, rewritten.definition_state)
            for index, block in enumerate(
                (
                    replace(sources.text_blocks[0], width=D(".6")),
                    replace(sources.text_blocks[0], name="AUTHOR_FONT"),
                    replace(sources.text_blocks[0], index=17),
                )
            ):
                changed = replace(sources, text_blocks=(block,)).write(
                    root / ("changed" + str(index)), root / "state"
                )
                self.assertNotEqual(original.definition_state, changed.definition_state)
