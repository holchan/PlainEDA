"""Board source closure, semantic references, sparse state and deterministic packages."""

from __future__ import annotations

import os
import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

from plaineda.board import engine as board_engine
from plaineda.board import model as m
from plaineda.board import source
from plaineda.board._codec import decode, encode
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.contracts import CONTRACTS
from plaineda.board.reference import provide
from plaineda.board.routing import normalize
from plaineda.board.validation import pin_selector_map
from plaineda.commands.refactor import prepare
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, dumps, freeze, sequence, table
from plaineda.core.geometry import Arc, Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.resolution import EMPTY_RESOLVER, Provider, Reference, Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.source_reference import ReferenceRequest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack
from plaineda.footprint.package import read as read_footprint
from plaineda.native.allegro.board.port import preflight as board_preflight
from tests.fixtures.board_component import component_board, component_sources
from tests.support import directory_junction, temporary_directory

ROOT = Path(__file__).resolve().parents[2]


def P(x, y):
    return Point(D(x), D(y))


def technology() -> m.BoardTechnology:
    return m.BoardTechnology(
        layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
        stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")),),
    )


def board(**kwargs):
    return m.Board(EntityId("test-board"), "Test board", Units("mm", 4), **kwargs)


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8")


class BoardSourceTests(unittest.TestCase):
    def test_pin_override_resolves_literal_pin_on_its_enclosing_component(self):
        footprint = read_footprint(ROOT / "docs/examples/footprint/contacts-basics/footprint.toml")
        components = (
            m.Component("J", footprint.id.value, P(10, 10)),
            m.Component("J.1", footprint.id.value, P(20, 10)),
        )
        for override in (
            m.PinOverride("1.2", no_connect=True),
            m.PinOverride("1.2", no_connect=False),
            m.PinOverride("1.2", padstack="SMD_CIRCLE"),
            m.PinOverride("1.2", padstack="UNDECLARED"),
        ):
            for assigned in (False, True):
                with self.subTest(override=override, assigned=assigned):
                    with self.assertRaises(PlainEDAError) as caught:
                        board(
                            footprints=(m.FootprintDefinition(footprint.id, footprint),),
                            placement=m.BoardPlacement(
                                (
                                    replace(components[0], pin_overrides=(override,)),
                                    components[1],
                                )
                            ),
                            logical=m.BoardLogical(
                                nets=(m.Net("SIG", ("J.1.2",) if assigned else ()),)
                            ),
                        )
                    diagnostic = caught.exception.diagnostic
                    self.assertEqual(diagnostic.code, "BOARD_DANGLING_PIN_REFERENCE")
                    self.assertEqual(
                        diagnostic.location,
                        "placement.components[J].pin_overrides[1.2].pin",
                    )
                    self.assertIn("'J'", diagnostic.message)
                    self.assertIn("'1.2'", diagnostic.message)

    def test_owned_pin_override_preserves_no_connect_relations_and_false_flag(self):
        footprint = read_footprint(ROOT / "docs/examples/footprint/contacts-basics/footprint.toml")
        components = (
            m.Component("J", footprint.id.value, P(10, 10)),
            m.Component(
                "J.1", footprint.id.value, P(20, 10),
                pin_overrides=(m.PinOverride("2", no_connect=True),),
            ),
        )
        with temporary_directory() as root:
            authored = board(
                footprints=(m.FootprintDefinition(footprint.id, footprint),),
                placement=m.BoardPlacement(components),
                logical=m.BoardLogical(nets=(m.Net("SIG"),)),
            )
            manifest = source.write_source(authored, root / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(pin_selector_map(loaded)["J.1.2"], ("J.1", "2"))
            self.assertTrue(loaded.placement.components[1].pin_overrides[0].no_connect)
            for logical in (
                m.BoardLogical(nets=(m.Net("SIG", ("J.1.2",)),)),
                m.BoardLogical(
                    nets=(m.Net("SIG"),),
                    xnets=(m.XNet("BRIDGE", ("SIG",), ("J.1.2",)),),
                ),
            ):
                with self.subTest(logical=logical):
                    write(
                        root / "board.sources/logical.toml",
                        source.section_data("logical", logical),
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        source.load(manifest)
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_CONTRADICTORY_NO_CONNECT"
                    )
                    self.assertEqual(caught.exception.diagnostic.location, "J.1.2")
            write(
                root / "board.sources/placement.toml",
                source.section_data(
                    "placement",
                    m.BoardPlacement(
                        (components[0], replace(
                            components[1], pin_overrides=(m.PinOverride("2", no_connect=False),)
                        ))
                    ),
                ),
            )
            write(
                root / "board.sources/logical.toml",
                source.section_data("logical", m.BoardLogical(nets=(m.Net("SIG", ("J.1.2",)),))),
            )
            loaded = source.load(manifest).value
            self.assertFalse(loaded.placement.components[1].pin_overrides[0].no_connect)
            self.assertEqual(loaded.logical.nets[0].pins, ("J.1.2",))

    def test_pin_selector_map_uses_numbered_pins_and_preserves_dotted_identity(self):
        with temporary_directory() as root:
            package = root / "contacts-basics"
            shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", package)
            pins = package / "footprint.sources/pins.toml"
            pins.write_text(
                pins.read_text(encoding="utf-8").replace('number = "1"', 'number = "1."')
            )
            footprint = read_footprint(package / "footprint.toml")
            value = board(
                footprints=(m.FootprintDefinition(footprint.id, footprint),),
                placement=m.BoardPlacement(
                    (
                        m.Component("J", footprint.id.value, P(10, 10)),
                        m.Component("J.1", footprint.id.value, P(20, 10)),
                    )
                ),
                logical=m.BoardLogical(
                    nets=(
                        m.Net("SIG", ("J.1.", "J.1.1.")),
                        m.Net("GND", ("J.2", "J.1.2")),
                    )
                ),
            )

            selectors = pin_selector_map(value)
            self.assertEqual(len(selectors), 4)
            self.assertEqual(selectors["J.1."], ("J", "1."))
            self.assertEqual(selectors["J.1.2"], ("J.1", "2"))
            self.assertNotIn("J.", selectors)

    def test_numbered_selector_collision_is_refused_in_either_placement_order(self):
        with temporary_directory() as root:
            first_path = root / "first"
            second_path = root / "second"
            shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", first_path)
            shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", second_path)
            first_manifest = first_path / "footprint.toml"
            first_manifest.write_text(
                first_manifest.read_text(encoding="utf-8").replace(
                    'id = "example:contacts-basics"', 'id = "example:contacts-first"'
                )
            )
            second_manifest = second_path / "footprint.toml"
            second_manifest.write_text(
                second_manifest.read_text(encoding="utf-8").replace(
                    'id = "example:contacts-basics"', 'id = "example:contacts-second"'
                )
            )
            first_pins = first_path / "footprint.sources/pins.toml"
            first_pins.write_text(
                first_pins.read_text(encoding="utf-8").replace('number = "1"', 'number = "1.2"')
            )
            first = read_footprint(first_manifest)
            second = read_footprint(second_manifest)
            components = (
                m.Component(
                    "J", first.id.value, P(10, 10),
                    pin_overrides=(m.PinOverride("1.2", no_connect=True),),
                ),
                m.Component("J.1", second.id.value, P(20, 10)),
            )
            for ordered in (components, tuple(reversed(components))):
                with self.subTest(order=tuple(item.refdes for item in ordered)):
                    with self.assertRaises(PlainEDAError) as error:
                        board(
                            footprints=(
                                m.FootprintDefinition(first.id, first),
                                m.FootprintDefinition(second.id, second),
                            ),
                            placement=m.BoardPlacement(ordered),
                        )
                    self.assertEqual(
                        error.exception.diagnostic.code, "BOARD_AMBIGUOUS_PIN_REFERENCE"
                    )
                    self.assertEqual(error.exception.diagnostic.location, "J.1.2")
            renamed = board(
                footprints=(
                    m.FootprintDefinition(first.id, first),
                    m.FootprintDefinition(second.id, second),
                ),
                placement=m.BoardPlacement((components[0], replace(components[1], refdes="K"))),
            )
            manifest = source.write_source(renamed, root / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(pin_selector_map(loaded)["J.1.2"], ("J", "1.2"))
            self.assertEqual(
                loaded.placement.components[0].pin_overrides,
                (m.PinOverride("1.2", no_connect=True),),
            )

    def test_blank_has_only_numeric_contract_and_source_labels(self):
        value = source.blank()
        self.assertEqual(
            {key for key, _ in value.entries}, {"schema", "id", "name", "units", "accuracy"}
        )
        self.assertEqual(source.data(source.from_data(value)), value)
        self.assertEqual(source.required_features(source.from_data(value)), (Feature.BLANK,))

    def test_pin_pair_source_uses_unordered_terminal_identity(self):
        with temporary_directory() as root:
            authored = replace(
                component_board(root),
                logical=m.BoardLogical(
                    nets=(m.Net("NET_A", ("R1.1", "R1.2")),),
                    pin_pairs=(m.PinPair(("R1.2", "R1.1")),),
                    match_groups=(m.MatchGroup("MG_PIN", ("R1.1:R1.2",)),),
                ),
            )
            manifest = source.write_source(authored, root / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(loaded.logical, authored.logical)
            logical = (root / "board.sources" / "logical.toml").read_text(encoding="utf-8")
            self.assertIn('pins = ["R1.1", "R1.2"]', logical)
            self.assertIn('pin_pairs = ["R1.1:R1.2"]', logical)
            self.assertNotIn("start_pin", logical)
            self.assertNotIn("end_pin", logical)

    def test_property_dictionary_declarations_have_a_design_owner(self):
        definitions = (
            m.PropertyDefinition("BOARD_NOTE", "STRING", ("symbols",)),
            m.PropertyDefinition("BOARD_COUNT", "INTEGER", ("symbols",)),
            m.PropertyDefinition("BOARD_UNUSED", "STRING", ("symbols",)),
        )
        authored = board(properties=m.BoardProperties(definitions=definitions))
        document = source.data(authored)
        decoded = source.from_data(document)
        self.assertEqual(decoded, authored)
        self.assertEqual(
            source.required_features(decoded),
            (Feature.BLANK, Feature.PROPERTY_DICTIONARY),
        )
        self.assertEqual(
            tuple(item.name for item in decoded.properties.definitions),
            ("BOARD_COUNT", "BOARD_NOTE", "BOARD_UNUSED"),
        )
        with temporary_directory() as root:
            path = source.write_source(authored, root / "board.toml")
            self.assertEqual(source.load(path).value, authored)

    def test_layer_conductivity_roundtrips_as_an_exact_board_owned_value(self):
        authored = board(
            technology=m.BoardTechnology(layers=(m.Layer("TOP", conductivity=D("580000.5")),))
        )
        document = source.data(authored)
        technology_section = table(document.require("technology"))
        (raw_layer,) = sequence(technology_section.require("layers"))
        self.assertEqual(table(raw_layer).require("conductivity"), D("580000.5"))
        reopened = source.from_data(document)
        self.assertEqual(reopened.technology, authored.technology)
        self.assertEqual(source.data(reopened), document)

    def test_layer_etch_factor_roundtrips_as_a_unitless_board_owned_value(self):
        authored = board(
            technology=m.BoardTechnology(layers=(m.Layer("TOP", etch_factor=D("120")),))
        )
        document = source.data(authored)
        technology_section = table(document.require("technology"))
        (raw_layer,) = sequence(technology_section.require("layers"))
        self.assertEqual(table(raw_layer).require("etch_factor"), D("120"))
        reopened = source.from_data(document)
        self.assertEqual(reopened.technology, authored.technology)
        self.assertEqual(source.data(reopened), document)

    def test_component_occurrence_assignments_roundtrip_with_dictionary_requirements(self):
        with temporary_directory() as root:
            authored = component_board(root, 2)
            first, second = authored.placement.components
            definitions = (
                m.PropertyDefinition("BOARD_NOTE", "STRING", ("symbols",)),
                m.PropertyDefinition("BOARD_COUNT", "INTEGER", ("symbols",)),
            )
            authored = replace(
                authored,
                properties=m.BoardProperties(definitions=definitions),
                placement=m.BoardPlacement(
                    (
                        replace(
                            first,
                            properties=(
                                m.Property("BOARD_NOTE", "assembly"),
                                m.Property("BOARD_COUNT", 12),
                            ),
                        ),
                        second,
                    )
                ),
            )
            self.assertIn(Feature.PROPERTY_DICTIONARY, source.required_features(authored))
            path = source.write_source(authored, root / "authored/board.toml")
            loaded = source.load(path).value
            self.assertEqual(compare(authored, loaded), ())
            self.assertEqual(
                tuple(
                    (item.name, item.value) for item in loaded.placement.components[0].properties
                ),
                (("BOARD_COUNT", 12), ("BOARD_NOTE", "assembly")),
            )

    def test_pin_occurrence_assignments_roundtrip_with_dictionary_requirements(self):
        with temporary_directory() as root:
            authored = component_board(root, 2)
            first, second = authored.placement.components
            definitions = (m.PropertyDefinition("BOARD_PIN_NOTE", "STRING", ("pins",)),)
            local_recipe = replace(
                component_sources().padstacks[0],
                id=EntityId("BOARD_LOCAL_PAD"),
                name="BOARD_LOCAL_PAD",
            )
            first = replace(
                first,
                pin_overrides=(
                    m.PinOverride(
                        "2",
                        properties=(m.Property("BOARD_PIN_NOTE", "terminal"),),
                        padstack=local_recipe.name,
                    ),
                ),
            )
            authored = replace(
                authored,
                padstacks=(local_recipe,),
                properties=m.BoardProperties(definitions=definitions),
                placement=m.BoardPlacement((first, second)),
            )
            self.assertIn(Feature.PROPERTY_DICTIONARY, source.required_features(authored))
            path = source.write_source(authored, root / "authored/board.toml")
            loaded = source.load(path).value
            self.assertEqual(compare(authored, loaded), ())
            self.assertEqual(
                loaded.placement.components[0].pin_overrides,
                (
                    m.PinOverride(
                        "2",
                        properties=(m.Property("BOARD_PIN_NOTE", "terminal"),),
                        padstack="BOARD_LOCAL_PAD",
                    ),
                ),
            )

    def test_property_dictionary_rejects_duplicate_casefold_names_and_system_names(self):
        first = m.PropertyDefinition("Board_Tag", "STRING", ("symbols",))
        duplicate = m.PropertyDefinition("BOARD_TAG", "INTEGER", ("symbols",))
        with self.assertRaises(PlainEDAError):
            board(properties=m.BoardProperties(definitions=(first, duplicate)))
        with self.assertRaises(PlainEDAError):
            m.PropertyDefinition("PLAINEDA_INTERNAL", "STRING", ("symbols",))
        with self.assertRaises(PlainEDAError):
            m.PropertyDefinition("FIXED", "STRING", ("symbols",))

    def test_native_property_dictionary_slice_refuses_uncharacterized_targets(self):
        from plaineda.native.allegro.board.property_dictionary import plan

        supported = m.PropertyDefinition("BOARD_NOTE", "STRING", ("symbols",))
        self.assertTrue(plan((supported,)))
        pin_scoped = m.PropertyDefinition("BOARD_PIN_NOTE", "STRING", ("pins",))
        self.assertTrue(plan((pin_scoped,)))
        net_scoped = m.PropertyDefinition("BOARD_NET_NOTE", "STRING", ("nets",))
        self.assertTrue(plan((net_scoped,)))
        unsupported = m.PropertyDefinition("BOARD_NOTE", "STRING", ("vias",))
        with self.assertRaises(PlainEDAError) as caught:
            plan((unsupported,))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_PROPERTY_DEFINITION_UNSUPPORTED")

    def test_net_property_source_roundtrip_keeps_definition_assignment_and_membership_owners(self):
        definition = m.PropertyDefinition("BOARD_NET_NOTE", "STRING", ("nets",))
        authored = board(
            logical=m.BoardLogical(
                (
                    m.Net("NET_A", properties=(m.Property("BOARD_NET_NOTE", "supply"),)),
                    m.Net("NET_EMPTY"),
                )
            ),
            properties=m.BoardProperties(definitions=(definition,)),
        )
        with temporary_directory() as directory:
            path = source.write_source(authored, Path(directory) / "board.toml")
            restored = source.load(path).value
            self.assertEqual(compare(authored, restored), ())
            self.assertEqual(
                restored.logical.nets[0].properties,
                (m.Property("BOARD_NET_NOTE", "supply"),),
            )
            self.assertEqual(restored.logical.nets[1].pins, ())

    def test_builtin_maximum_via_count_source_roundtrip_needs_no_custom_dictionary(self):
        authored = board(
            logical=m.BoardLogical(
                nets=(m.Net("SIG_A", properties=(m.Property("MAX_VIA_COUNT", 1),)),)
            )
        )

        with temporary_directory() as directory:
            manifest = source.write_source(authored, Path(directory) / "board.toml")
            restored = source.load(manifest).value
            self.assertEqual(compare(authored, restored), ())
            self.assertEqual(restored.properties.definitions, ())
            self.assertEqual(
                restored.logical.nets[0].properties,
                (m.Property("MAX_VIA_COUNT", 1),),
            )
            logical = (Path(directory) / "board.sources" / "logical.toml").read_text(
                encoding="utf-8"
            )
            self.assertIn('name = "MAX_VIA_COUNT"', logical)
            self.assertFalse((Path(directory) / "board.sources" / "properties.toml").exists())

    def test_legacy_singular_unit_is_read_and_rewritten_canonically(self):
        legacy = source.blank().without("units").with_field("unit", "mil")
        migrated = source.data(source.from_data(legacy))
        self.assertEqual(migrated.get("units"), "mil")
        self.assertIsNone(migrated.get("unit"))
        with self.assertRaises(PlainEDAError):
            source.from_data(legacy.with_field("units", "mm"))

    def test_board_csets_use_shared_model_and_canonical_source_shape(self):
        authored = CSet(
            "POWER",
            "physical",
            rules=(ConstraintRule("width_min", D("0.20")),),
            layers=(CSetLayerGroup(("TOP", "BOTTOM"), (ConstraintRule("width_min", D("0.25")),)),),
            locked=True,
        )
        value = board(
            technology=technology(),
            constraints=m.BoardConstraints(csets=(authored,)),
        )
        document = source.data(value)
        raw_constraints = table(document.require("constraints"))
        (raw_cset,) = sequence(raw_constraints.require("csets"))
        self.assertEqual(table(raw_cset).require("rules"), table(freeze({"width_min": D("0.20")})))
        self.assertIs(table(raw_cset).get("locked"), True)
        reopened = source.from_data(document)
        self.assertEqual(reopened.constraints.csets, (authored,))
        self.assertEqual(source.data(reopened), document)
        self.assertIn(Feature.CONSTRAINT_CSETS, source.required_features(value))
        self.assertNotIn(Feature.CONSTRAINTS, source.required_features(value))

    def test_board_analysis_modes_roundtrip_as_distinct_per_check_state(self):
        modes = (
            m.ConstraintMode("Physical", "allow_ts", "off"),
            m.ConstraintMode("Spacing", "shape_shape", "off"),
            m.ConstraintMode("SameNet", "shape_shape", "on"),
        )
        authored = board(
            technology=technology(),
            constraints=m.BoardConstraints(modes=modes),
        )

        document = source.data(authored)
        restored = source.from_data(document)

        self.assertEqual(restored.constraints.modes, authored.constraints.modes)
        self.assertEqual(source.data(restored), document)
        self.assertIn(Feature.CONSTRAINT_MODES, source.required_features(authored))
        self.assertNotIn(Feature.CONSTRAINTS, source.required_features(authored))

    def test_board_analysis_modes_reject_a_duplicate_family_and_check(self):
        with self.assertRaises(PlainEDAError) as caught:
            m.BoardConstraints(
                modes=(
                    m.ConstraintMode("Spacing", "shape_shape", "off"),
                    m.ConstraintMode("spacing", "SHAPE_SHAPE", "on"),
                )
            )

        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_CONSTRAINT_MODE")

    def test_board_cset_comparison_expands_layer_groups_and_drops_native_default(self):
        base = board(technology=technology())
        grouped = replace(
            base,
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "DEFAULT",
                        "physical",
                        layers=(
                            CSetLayerGroup(
                                ("TOP", "BOTTOM"),
                                (ConstraintRule("width_min", D("0.25")),),
                            ),
                        ),
                    ),
                )
            ),
        )
        common = replace(
            base,
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "DEFAULT",
                        "physical",
                        rules=(ConstraintRule("width_min", D("0.25")),),
                    ),
                )
            ),
        )
        self.assertEqual(compare(grouped, common), ())

        from plaineda.native.allegro.constraints import default_values

        native_default = default_values("Physical", "TOP", Units("mm", 4))["width_min"]
        explicit_default = replace(
            base,
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "DEFAULT",
                        "physical",
                        rules=(ConstraintRule("width_min", native_default),),
                    ),
                )
            ),
        )
        self.assertEqual(compare(explicit_default, base), ())

    def test_board_cset_explicit_layer_conflict_fails_validation(self):
        conflict = CSet(
            "POWER",
            "physical",
            layers=(
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.25")),)),
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.25")),)),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            board(
                technology=technology(),
                constraints=m.BoardConstraints(csets=(conflict,)),
            )
        self.assertEqual(caught.exception.diagnostic.code, "CONSTRAINT_LAYER_CONFLICT")

    def test_typed_board_constraint_assignment_and_set_roundtrip(self):
        authored = m.ConstraintSet("POWER", m.ConstraintFamily.PHYSICAL, minimum_width=D("0.20"))
        value = board(
            technology=technology(),
            logical=m.BoardLogical(nets=(m.Net("VCORE"),)),
            constraints=m.BoardConstraints(
                assignments=(
                    m.ConstraintAssignment(
                        "POWER", m.Target(net="VCORE"), m.ConstraintFamily.PHYSICAL
                    ),
                ),
                sets=(authored,),
            ),
        )
        reopened = source.from_data(source.data(value))
        self.assertEqual(reopened.constraints.assignments, value.constraints.assignments)
        self.assertEqual(reopened.constraints.sets, value.constraints.sets)
        raw_constraints = table(source.data(value).require("constraints"))
        self.assertIsNone(raw_constraints.get("csets"))
        self.assertEqual(
            table(sequence(raw_constraints.require("sets"))[0]).require("minimum_width"),
            D("0.20"),
        )
        with temporary_directory() as root:
            path = source.write_source(value, root / "board.toml")
            loaded = source.load(path).value
            self.assertEqual(loaded.constraints, value.constraints)
            self.assertEqual(source.data(loaded), source.data(value))

    def test_generic_cset_example_keeps_direct_and_class_owned_physical_values(self):
        value = source.load(ROOT / "docs/examples/board/generic-csets/board.toml").value
        board_preflight(value)
        net = next(net for net in value.logical.nets if net.name == "VCORE")
        self.assertEqual(net.csets.physical, "POWER")
        self.assertEqual(net.classes.physical, "POWER_RAILS")
        net_class = next(
            owner for owner in value.constraints.net_classes if owner.name == net.classes.physical
        )
        self.assertEqual(net_class.domain, m.NetClassDomain.PHYSICAL)
        self.assertEqual(net_class.cset, "CLASS_POWER")
        csets = {cset.name: cset for cset in value.constraints.csets if cset.family == "physical"}
        for name, minimum in ((net.csets.physical, "0.20"), (net_class.cset, "0.30")):
            with self.subTest(cset=name):
                self.assertEqual(csets[name].rules, (ConstraintRule("width_min", D(minimum)),))
        self.assertEqual(value.constraints.assignments, ())

    def test_net_cset_assignment_is_family_scoped_when_name_is_shared(self):
        authored = CSet(
            "POWER",
            "physical",
            rules=(ConstraintRule("width_min", D("0.20")),),
        )
        implicit = board(
            technology=technology(),
            logical=m.BoardLogical(
                nets=(m.Net("VCORE", csets=m.NetCSetAssignments(physical="POWER")),)
            ),
            constraints=m.BoardConstraints(
                csets=(authored, CSet("POWER", "spacing")),
            ),
        )
        raw_logical = table(source.data(implicit).require("logical"))
        (raw_net,) = sequence(raw_logical.require("nets"))
        self.assertEqual(table(table(raw_net).require("csets")).require("physical"), "POWER")
        reopened = source.from_data(source.data(implicit))
        self.assertEqual(reopened.logical, implicit.logical)
        self.assertEqual(compare(implicit, reopened), ())
        self.assertIn(Feature.CONSTRAINT_ASSIGNMENTS, source.required_features(implicit))

        no_assignment = replace(
            implicit,
            logical=replace(implicit.logical, nets=(m.Net("VCORE"),)),
        )
        self.assertNotEqual(compare(implicit, no_assignment), ())

    def test_net_electrical_cset_assignment_roundtrips_as_a_typed_reference(self):
        electrical = CSet(
            "PAIR_TIMING",
            "electrical",
            (ConstraintRule("Maximum_Via_Count", 2),),
            locked=True,
        )
        authored = board(
            technology=technology(),
            logical=m.BoardLogical(
                nets=(m.Net("VCORE", csets=m.NetCSetAssignments(electrical="PAIR_TIMING")),)
            ),
            constraints=m.BoardConstraints(csets=(electrical,)),
        )

        raw_logical = table(source.data(authored).require("logical"))
        (raw_net,) = sequence(raw_logical.require("nets"))
        self.assertEqual(
            table(table(raw_net).require("csets")).require("electrical"), "PAIR_TIMING"
        )
        (raw_electrical,) = sequence(
            table(source.data(authored).require("constraints")).require("csets")
        )
        self.assertEqual(
            table(table(raw_electrical).require("rules")).require("Maximum_Via_Count"), 2
        )
        reopened = source.from_data(source.data(authored))
        self.assertEqual(reopened.logical.nets[0].csets.electrical, "PAIR_TIMING")
        self.assertEqual(reopened.constraints.csets, (electrical,))
        self.assertEqual(compare(authored, reopened), ())
        raw = source.data(authored)
        raw_constraints = table(raw.require("constraints"))
        (raw_cset,) = sequence(raw_constraints.require("csets"))
        raw_cset = table(raw_cset)
        invalid_rules = table(raw_cset.require("rules")).with_field("Maximum_Via_Count", D("2.0"))
        invalid_cset = raw_cset.with_field("rules", invalid_rules)
        invalid_source = raw.with_field(
            "constraints", raw_constraints.with_field("csets", (invalid_cset,))
        )
        with self.assertRaises(PlainEDAError) as non_integer:
            source.from_data(invalid_source)
        self.assertEqual(non_integer.exception.diagnostic.code, "INVALID_RULE_TYPE")
        self.assertIn(Feature.CONSTRAINT_ASSIGNMENTS, source.required_features(authored))
        without_assignment = replace(
            authored,
            logical=replace(authored.logical, nets=(m.Net("VCORE"),)),
        )
        self.assertNotEqual(compare(authored, without_assignment), ())

    def test_net_electrical_cset_must_reference_a_locked_characterized_definition(self):
        logical = m.BoardLogical(
            nets=(m.Net("VCORE", csets=m.NetCSetAssignments(electrical="PAIR_TIMING")),)
        )
        with self.assertRaises(PlainEDAError):
            board(
                technology=technology(),
                logical=logical,
                constraints=m.BoardConstraints(csets=(CSet("PAIR_TIMING", "spacing"),)),
            )

        supported = CSet(
            "PAIR_TIMING",
            "electrical",
            (ConstraintRule("Maximum_Via_Count", 2),),
            locked=True,
        )
        board_preflight(
            board(
                technology=technology(),
                logical=logical,
                constraints=m.BoardConstraints(csets=(supported,)),
            )
        )

        for definition in (
            CSet("PAIR_TIMING", "electrical"),
            CSet(
                "PAIR_TIMING",
                "electrical",
                (ConstraintRule("impedance", D("50")),),
                locked=True,
            ),
            CSet(
                "PAIR_TIMING",
                "electrical",
                (ConstraintRule("Maximum_Via_Count", D("1.5")),),
                locked=True,
            ),
        ):
            with self.subTest(definition=definition), self.assertRaises(PlainEDAError):
                candidate = board(
                    technology=technology(),
                    logical=logical,
                    constraints=m.BoardConstraints(csets=(definition,)),
                )
                board_preflight(candidate)

    def test_net_cset_assignment_must_reference_its_declared_family(self):
        physical = CSet(
            "POWER",
            "physical",
            rules=(ConstraintRule("width_min", D("0.20")),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            board(
                technology=technology(),
                logical=m.BoardLogical(
                    nets=(m.Net("VCORE", csets=m.NetCSetAssignments(spacing="POWER")),)
                ),
                constraints=m.BoardConstraints(csets=(physical,)),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DANGLING_CONSTRAINT_REFERENCE")

    def test_generic_cset_assignment_cannot_use_the_generic_constraint_target_record(self):
        value = source.load(ROOT / "docs/examples/board/generic-csets/board.toml").value
        document = source.data(value)
        logical = table(document.require("logical"))
        nets = sequence(logical.require("nets"))
        changed_nets = tuple(
            table(net).with_field("csets", table(table(net).require("csets")).without("physical"))
            if table(net).require("name") == "VCORE"
            else net
            for net in nets
        )
        document = document.with_field("logical", logical.with_field("nets", changed_nets))
        constraints = table(document.require("constraints"))
        for family in (None, "physical"):
            assignment = {"set": "POWER", "target": {"net": "VCORE"}}
            if family is not None:
                assignment["family"] = family
            candidate = document.with_field(
                "constraints", constraints.with_field("assignments", (freeze(assignment),))
            )
            with self.subTest(family=family), self.assertRaises(PlainEDAError) as caught:
                source.from_data(candidate)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_CSET_NET_OWNER_REQUIRED")
            self.assertEqual(caught.exception.diagnostic.location, "logical.nets[VCORE].csets")

    def test_cset_rename_without_updating_net_owner_is_rejected(self):
        authored = board(
            technology=technology(),
            logical=m.BoardLogical(
                nets=(m.Net("VCORE", csets=m.NetCSetAssignments(physical="POWER")),)
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "POWER",
                        "physical",
                        rules=(ConstraintRule("width_min", D("0.20")),),
                    ),
                )
            ),
        )
        stale_reference = source.data(authored)
        constraints = table(stale_reference.require("constraints"))
        csets = sequence(constraints.require("csets"))
        renamed_cset = table(csets[0]).with_field("name", "SUPPLY")
        stale_constraints = constraints.with_field("csets", (renamed_cset, *csets[1:]))
        stale_reference = stale_reference.with_field("constraints", stale_constraints)

        with self.assertRaises(PlainEDAError) as caught:
            source.from_data(stale_reference)

        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DANGLING_CONSTRAINT_REFERENCE")

    def test_cset_rename_updates_owner_local_net_reference(self):
        authored = board(
            technology=technology(),
            logical=m.BoardLogical(
                nets=(m.Net("VCORE", csets=m.NetCSetAssignments(physical="POWER")),)
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "POWER",
                        "physical",
                        rules=(ConstraintRule("width_min", D("0.20")),),
                    ),
                )
            ),
        )
        with temporary_directory() as root:
            path = source.write_source(authored, root / "board.toml")
            plan, validate = prepare(path, "board-cset-physical", "POWER", "SUPPLY", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            changed = source.load(path).value
            self.assertEqual(changed.constraints.csets[0].name, "SUPPLY")
            self.assertEqual(changed.logical.nets[0].csets.physical, "SUPPLY")

    def test_electrical_cset_rename_updates_net_assignment_reference(self):
        authored = board(
            technology=technology(),
            logical=m.BoardLogical(
                nets=(m.Net("VCORE", csets=m.NetCSetAssignments(electrical="PAIR_TIMING")),)
            ),
            constraints=m.BoardConstraints(csets=(CSet("PAIR_TIMING", "electrical", locked=True),)),
        )
        with temporary_directory() as root:
            path = source.write_source(authored, root / "board.toml")
            plan, validate = prepare(
                path, "board-cset-electrical", "PAIR_TIMING", "TIMING_MAIN", EMPTY_RESOLVER
            )
            plan.apply(root / "state", validate)
            changed = source.load(path).value
            self.assertEqual(changed.constraints.csets[0].name, "TIMING_MAIN")
            self.assertEqual(changed.logical.nets[0].csets.electrical, "TIMING_MAIN")

    def test_net_class_rename_updates_net_owned_membership(self):
        authored = board(
            technology=technology(),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "VCORE",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                net_classes=(m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL),)
            ),
        )
        with temporary_directory() as root:
            path = source.write_source(authored, root / "board.toml")
            plan, validate = prepare(
                path, "board-net-class", "POWER_RAILS", "SUPPLY_RAILS", EMPTY_RESOLVER
            )
            plan.apply(root / "state", validate)
            changed = source.load(path).value
            self.assertEqual(changed.constraints.net_classes[0].name, "SUPPLY_RAILS")
            self.assertEqual(changed.logical.nets[0].classes.physical, "SUPPLY_RAILS")

    def test_class_pair_renames_update_both_class_and_cset_references(self):
        authored = board(
            constraints=m.BoardConstraints(
                csets=(CSet("HV_CLEARANCE", "spacing"),),
                net_classes=(
                    m.NetClass("HIGH_VOLTAGE", m.NetClassDomain.SPACING),
                    m.NetClass("SIGNALS", m.NetClassDomain.SPACING),
                ),
                class_pairs=(m.ClassPair(("HIGH_VOLTAGE", "SIGNALS"), "HV_CLEARANCE"),),
            )
        )
        with temporary_directory() as root:
            path = source.write_source(authored, root / "board.toml")
            plan, validate = prepare(path, "board-net-class", "HIGH_VOLTAGE", "HV", EMPTY_RESOLVER)
            plan.apply(root / "rename-class", validate)
            changed = source.load(path).value
            self.assertEqual(changed.constraints.class_pairs[0].classes, ("HV", "SIGNALS"))

            plan, validate = prepare(
                path, "board-cset-spacing", "HV_CLEARANCE", "CLEARANCE", EMPTY_RESOLVER
            )
            plan.apply(root / "rename-cset", validate)
            changed = source.load(path).value
            self.assertEqual(changed.constraints.class_pairs[0].cset, "CLEARANCE")

    def test_blank_writer_creates_one_file_and_no_empty_bundle(self):
        with temporary_directory() as root:
            path = source.write_source(source.from_data(source.blank()), root / "board.toml")
            self.assertEqual(list(root.iterdir()), [path])
            self.assertEqual(source.load(path).document, source.blank())

    def test_split_sections_have_file_edges_and_relocate_without_workspace(self):
        value = board(
            technology=technology(),
            logical=m.BoardLogical((m.Net("GND"),)),
            routing=m.BoardRouting(
                (
                    m.Route(
                        "GND", "TOP", D("0.1"), (m.RouteSegment(Line(P("10", "2"), P("11", "2"))),)
                    ),
                )
            ),
        )
        with temporary_directory() as root:
            path = source.write_source(value, root / "first" / "board.toml")
            resolved = source.load(path)
            self.assertEqual(compare(value, resolved.value), ())
            edges = resolved.snapshot.edges
            self.assertEqual(sum(edge.relationship == "file" for edge in edges), 2)
            self.assertEqual(
                resolved.value.routing.routes[0].segments[0].geometry.start, P("10", "2")
            )
            shutil.move(path.parent, root / "relocated")
            self.assertEqual(
                source.load(root / "relocated" / "board.toml").document, resolved.document
            )

    def test_unknown_root_and_nested_fields_fail(self):
        for document, location in (
            (source.blank().with_field("native_dbid", "0x99"), "Board"),
            (
                source.blank().with_field(
                    "design", table(freeze({"schema": source.section_schema("design"), "zoom": 3}))
                ),
                "BoardDesign",
            ),
        ):
            with self.subTest(location=location), self.assertRaises(PlainEDAError) as caught:
                source.from_data(document)
            self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
            self.assertEqual(caught.exception.diagnostic.location, location)

    def test_complete_root_composition_refuses(self):
        with temporary_directory() as root:
            write(root / "base.toml", source.blank())
            write(root / "board.toml", table(freeze({"compose": [{"source": "base.toml"}]})))
            with self.assertRaises(PlainEDAError) as caught:
                source.load(root / "board.toml")
            self.assertEqual(caught.exception.diagnostic.code, "COMPOSITION_SCOPE_UNSUPPORTED")

    def test_explicit_reusable_section_composition_resolves_and_snapshots(self):
        with temporary_directory() as root:
            write(
                root / "base.toml",
                source.section_data("design", m.BoardDesign(description="original")),
            )
            relationship = table(
                freeze(
                    {
                        "compose": [{"source": "base.toml"}],
                        "schema": source.section_schema("design"),
                    }
                )
            )
            write(root / "board.toml", source.blank().with_field("design", relationship))
            loaded = source.load(root / "board.toml")
            self.assertEqual(loaded.value.design.description, "original")
            self.assertTrue(any(edge.relationship == "compose" for edge in loaded.snapshot.edges))

    def test_default_absent_and_explicit_false_empty_remain_distinct(self):
        first = board(
            technology=replace(technology(), shape_dynamic=m.ShapePolicy(remove_islands=False))
        )
        second = board(technology=replace(technology(), shape_dynamic=m.ShapePolicy()))
        self.assertTrue(compare(first, second))
        constraint = m.ConstraintSet("clear", m.ConstraintFamily.PHYSICAL, vias=())
        self.assertEqual(table(encode(constraint)).require("vias"), ())
        self.assertEqual(decode(m.ConstraintSet, table(encode(constraint))), constraint)

    def test_closed_enums_reject_unknown_values_and_boolean_numeric_confusion(self):
        for document in (
            table(freeze({"name": "TOP", "function": "MAGIC"})),
            table(freeze({"name": "TOP", "thickness": True})),
            table(freeze({"name": "TOP", "native_code": True})),
        ):
            with self.assertRaises(PlainEDAError):
                decode(m.Layer, document)

    def test_property_types_and_false_empty_are_preserved(self):
        for value in (False, 0, D("1.25"), ""):
            prop = m.Property("AuthorValue", value)
            decoded = decode(m.Property, table(encode(prop)))
            self.assertEqual(type(decoded.value), type(value))
            self.assertEqual(decoded.value, value)
        for key in ("DBID", "PLAINEDA_CACHE", "BACKDRILL_EXCLUDE", "CLIP_DRAWING"):
            with self.assertRaises(PlainEDAError):
                m.Property(key, "forbidden duplicate authority")

    def test_duplicate_natural_keys_and_dangling_technology_fail(self):
        with self.assertRaises(PlainEDAError):
            board(logical=m.BoardLogical((m.Net("N"), m.Net("N"))))
        with self.assertRaises(PlainEDAError):
            m.BoardTechnology(layers=(m.Layer("TOP"), m.Layer("TOP")))
        with self.assertRaises(PlainEDAError):
            m.BoardTechnology(layers=(m.Layer("TOP", material="unknown"),))
        with self.assertRaises(PlainEDAError):
            m.BoardTechnology(layers=(m.Layer("TOP"),), stackups=(m.Stackup("main", ("missing",)),))
        with self.assertRaises(PlainEDAError):
            m.BoardTechnology(zones=(m.Zone("missing", Circle(P("0", "0"), D(1))),))

    def test_zone_closed_boundary_and_semantic_stackup_order(self):
        with self.assertRaises(PlainEDAError):
            m.Zone("PRIMARY", GeometryPath((Line(P("0", "0"), P("1", "0")),)))
        first = board(technology=technology())
        second = board(
            technology=replace(technology(), stackups=(m.Stackup("PRIMARY", ("BOTTOM", "TOP")),))
        )
        self.assertTrue(compare(first, second))

    def test_route_width_override_features_and_arcs_round_trip(self):
        document = table(
            freeze(
                {
                    "net": "N",
                    "layer": "TOP",
                    "width": D("0.2"),
                    "start": [D("10"), D("2")],
                    "segments": [
                        {"kind": "line", "to": [D("11"), D("2")]},
                        {
                            "kind": "line",
                            "to": [D("12"), D("2")],
                            "width": D("0.3"),
                            "taper": {"end_width": D("0.2")},
                            "route_tab": {"graft": "Type=PF2", "clip_drawing": "clip-A"},
                        },
                        {
                            "kind": "arc",
                            "to": [D("13"), D("3")],
                            "center": [D("12"), D("3")],
                            "clockwise": False,
                        },
                    ],
                }
            )
        )
        route = decode(m.Route, document)
        self.assertEqual(decode(m.Route, table(encode(route))), route)
        self.assertEqual(route.segments[1].width, D("0.3"))
        self.assertEqual(route.segments[1].route_tab.clip_drawing, "clip-A")

    def test_route_normalization_merges_only_unmanaged_equal_width_lines(self):
        raw = {
            "net": "N",
            "layer": "TOP",
            "width": D("0.2"),
            "start": [0, 0],
            "segments": [
                {"kind": "line", "to": [1, 0]},
                {"kind": "line", "to": [2, 0]},
                {"kind": "line", "to": [3, 0], "width": D("0.3")},
            ],
        }
        route = normalize((decode(m.Route, table(freeze(raw))),))[0]
        self.assertEqual(len(route.segments), 2)
        self.assertEqual(route.segments[0].geometry.end, P("2", "0"))
        for key, value in (
            ("route_tab", {"graft": "A"}),
            ("static_fillet", {"radius": D("0.1")}),
            ("fixed", True),
        ):
            changed = {
                **raw,
                "segments": [
                    {"kind": "line", "to": [1, 0], key: value},
                    {"kind": "line", "to": [2, 0]},
                ],
            }
            self.assertEqual(len(decode(m.Route, table(freeze(changed))).segments), 2)

    def test_route_invalid_geometry_and_off_grid_refuse(self):
        with self.assertRaises(PlainEDAError):
            decode(
                m.Route,
                table(
                    freeze(
                        {
                            "net": "N",
                            "layer": "TOP",
                            "width": 1,
                            "start": [0, 0],
                            "segments": [{"kind": "line", "to": [0, 0]}],
                        }
                    )
                ),
            )
        with self.assertRaises(PlainEDAError):
            board(
                technology=technology(),
                logical=m.BoardLogical((m.Net("N"),)),
                routing=m.BoardRouting(
                    (
                        m.Route(
                            "N",
                            "TOP",
                            D("0.00001"),
                            (m.RouteSegment(Line(P("0", "0"), P("1", "0"))),),
                        ),
                    )
                ),
            )

    def test_dangling_routes_net_and_layer_refuse(self):
        route = m.Route("N", "TOP", D("0.1"), (m.RouteSegment(Line(P("0", "0"), P("1", "0"))),))
        for selected_route, values in (
            (route, {"technology": technology()}),
            (replace(route, layer="UNDECLARED"), {"logical": m.BoardLogical((m.Net("N"),))}),
        ):
            with self.assertRaises(PlainEDAError):
                board(routing=m.BoardRouting((selected_route,)), **values)

    def test_dynamic_copper_has_authored_policy_and_no_generated_fill(self):
        shape = m.CopperShape(
            "GND",
            "TOP",
            Circle(P("10", "2"), D(2)),
            m.ShapeKind.DYNAMIC,
            (Circle(P("10", "2"), D("0.5")),),
            parameters=m.ShapePolicy(clearance=D("0.2"), connection=m.Connection.THERMAL),
        )
        value = board(
            technology=technology(),
            logical=m.BoardLogical((m.Net("GND"),)),
            copper=m.BoardCopper((shape,)),
        )
        with temporary_directory() as root:
            self.assertEqual(
                source.load(source.write_source(value, root / "board.toml")).document,
                source.data(value),
            )
        self.assertIn(Feature.COPPER_DYNAMIC, source.required_features(value))
        self.assertNotIn("generated", canonical_json(source.data(value)))

    def test_constraint_definition_assignment_and_override_are_separate(self):
        value = board(
            logical=m.BoardLogical((m.Net("GND"),)),
            constraints=m.BoardConstraints(
                sets=(m.ConstraintSet("P", m.ConstraintFamily.PHYSICAL, minimum_width=D("0.2")),),
                assignments=(m.ConstraintAssignment("P", m.Target(net="GND")),),
                overrides=(
                    m.ConstraintOverride(
                        m.Target(net="GND"),
                        m.ConstraintValues(vias=(), minimum_width=D("0.15")),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
            ),
        )
        with temporary_directory() as root:
            self.assertEqual(
                source.load(source.write_source(value, root / "board.toml")).document,
                source.data(value),
            )
        with self.assertRaises(PlainEDAError):
            replace(
                value,
                constraints=replace(
                    value.constraints,
                    assignments=(m.ConstraintAssignment("MISSING", m.Target(net="GND")),),
                ),
            )

    def test_class_pair_is_unordered_canonical_and_roundtrips(self):
        constraints = m.BoardConstraints(
            csets=(CSet("HV_CLEARANCE", "spacing"),),
            net_classes=(
                m.NetClass("HIGH_VOLTAGE", m.NetClassDomain.SPACING),
                m.NetClass("SIGNALS", m.NetClassDomain.SPACING),
            ),
            class_pairs=(m.ClassPair(("SIGNALS", "HIGH_VOLTAGE"), "HV_CLEARANCE"),),
        )
        authored = board(constraints=constraints)
        reversed_authored = board(
            constraints=replace(
                constraints,
                class_pairs=(m.ClassPair(("HIGH_VOLTAGE", "SIGNALS"), "HV_CLEARANCE"),),
            )
        )
        self.assertEqual(authored.constraints.class_pairs[0].classes, ("HIGH_VOLTAGE", "SIGNALS"))
        self.assertEqual(source.data(authored), source.data(reversed_authored))
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest)
            self.assertEqual(loaded.value.constraints.class_pairs, authored.constraints.class_pairs)
            self.assertEqual(loaded.document, source.data(reversed_authored))
            constraint_source = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertIn('classes = ["HIGH_VOLTAGE", "SIGNALS"]', constraint_source)
            self.assertIn('cset = "HV_CLEARANCE"', constraint_source)

    def test_class_pair_spacing_self_pair_is_retained_and_passes_preflight(self):
        authored = board(
            logical=m.BoardLogical(
                nets=(m.Net("NET_A", classes=m.NetClassMemberships(spacing="A")),)
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("CLEARANCE", "spacing"),),
                net_classes=(m.NetClass("A", m.NetClassDomain.SPACING),),
                class_pairs=(m.ClassPair(("A", "A"), "CLEARANCE"),),
            ),
        )
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest)
            self.assertEqual(loaded.value.constraints.class_pairs, authored.constraints.class_pairs)
            self.assertIn(Feature.CLASS_CLASS_SPACING, source.required_features(loaded.value))
            board_preflight(loaded.value)

    def test_class_pair_spacing_self_pair_requires_direct_class_membership(self):
        authored = board(
            constraints=m.BoardConstraints(
                csets=(CSet("CLEARANCE", "spacing"),),
                net_classes=(m.NetClass("A", m.NetClassDomain.SPACING),),
                class_pairs=(m.ClassPair(("A", "A"), "CLEARANCE"),),
            )
        )
        with self.assertRaises(PlainEDAError) as unsupported:
            board_preflight(authored)
        self.assertEqual(unsupported.exception.diagnostic.code, "BOARD_CLASS_PAIR_UNSUPPORTED")
        self.assertIn("directly populated", unsupported.exception.diagnostic.message)

    def test_class_pair_rejects_nonbinary_arity_and_reversed_duplicate(self):
        with self.assertRaises(PlainEDAError) as arity:
            m.ClassPair(("A", "B", "C"), "CLEARANCE")
        self.assertEqual(arity.exception.diagnostic.code, "BOARD_INVALID_CLASS_PAIR")

        constraints = m.BoardConstraints(
            csets=(CSet("CLEARANCE", "spacing"),),
            net_classes=(
                m.NetClass("A", m.NetClassDomain.SPACING),
                m.NetClass("B", m.NetClassDomain.SPACING),
            ),
            class_pairs=(
                m.ClassPair(("A", "B"), "CLEARANCE"),
                m.ClassPair(("B", "A"), "CLEARANCE"),
            ),
        )
        with self.assertRaises(PlainEDAError) as duplicate:
            board(constraints=constraints)
        self.assertEqual(duplicate.exception.diagnostic.code, "BOARD_DUPLICATE_CLASS_PAIR")

    def test_class_pair_requires_resolved_classes_and_domain_compatible_cset(self):
        base = m.BoardConstraints(
            csets=(CSet("CLEARANCE", "spacing"),),
            net_classes=(
                m.NetClass("A", m.NetClassDomain.SPACING),
                m.NetClass("B", m.NetClassDomain.SPACING),
            ),
        )
        with self.assertRaises(PlainEDAError) as missing_class:
            board(
                constraints=replace(
                    base,
                    class_pairs=(m.ClassPair(("A", "MISSING"), "CLEARANCE"),),
                )
            )
        self.assertEqual(
            missing_class.exception.diagnostic.code, "BOARD_DANGLING_CLASS_PAIR_REFERENCE"
        )

        with self.assertRaises(PlainEDAError) as missing_cset:
            board(
                constraints=replace(
                    base,
                    class_pairs=(m.ClassPair(("A", "B"), "MISSING"),),
                )
            )
        self.assertEqual(
            missing_cset.exception.diagnostic.code, "BOARD_DANGLING_CONSTRAINT_REFERENCE"
        )

        ambiguous = replace(
            base,
            csets=(CSet("CLEARANCE", "spacing"), CSet("CLEARANCE", "same_net")),
            class_pairs=(m.ClassPair(("A", "B"), "CLEARANCE"),),
        )
        with self.assertRaises(PlainEDAError) as ambiguous_cset:
            board(constraints=ambiguous)
        self.assertEqual(
            ambiguous_cset.exception.diagnostic.code, "BOARD_AMBIGUOUS_CONSTRAINT_REFERENCE"
        )

        mixed_domain = replace(
            base,
            net_classes=(
                m.NetClass("A", m.NetClassDomain.SPACING),
                m.NetClass("B", m.NetClassDomain.PHYSICAL),
            ),
            class_pairs=(m.ClassPair(("A", "B"), "CLEARANCE"),),
        )
        with self.assertRaises(PlainEDAError) as domain:
            board(constraints=mixed_domain)
        self.assertEqual(domain.exception.diagnostic.code, "BOARD_CLASS_PAIR_DOMAIN_MISMATCH")

    def test_class_pair_spacing_preflight_accepts_supported_global_relation(self):
        authored = board(
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(spacing="A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(spacing="B")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("CLEARANCE", "spacing"),),
                net_classes=(
                    m.NetClass("A", m.NetClassDomain.SPACING),
                    m.NetClass("B", m.NetClassDomain.SPACING),
                ),
                class_pairs=(m.ClassPair(("A", "B"), "CLEARANCE"),),
            ),
        )
        before = source.data(authored)
        self.assertIn(Feature.CLASS_CLASS_SPACING, source.required_features(authored))
        board_preflight(authored)
        self.assertEqual(source.data(authored), before)

    def test_class_pair_build_refuses_before_creating_output_or_state(self):
        authored = board(
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(physical="A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(physical="B")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("CLEARANCE", "physical"),),
                net_classes=(
                    m.NetClass("A", m.NetClassDomain.PHYSICAL),
                    m.NetClass("B", m.NetClassDomain.PHYSICAL),
                ),
                class_pairs=(m.ClassPair(("A", "B"), "CLEARANCE"),),
            ),
        )
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "source" / "board.toml")
            destination = root / "result.brd"
            state = root / ".plaineda"
            with self.assertRaises(PlainEDAError) as unsupported:
                board_engine.build(manifest, destination, state, object())
            self.assertFalse(destination.exists())
            self.assertFalse(state.exists())
        self.assertEqual(unsupported.exception.diagnostic.code, "BOARD_CLASS_PAIR_UNSUPPORTED")

    def test_class_pair_physical_self_pair_refuses_before_creating_output_or_state(self):
        authored = board(
            logical=m.BoardLogical(
                nets=(m.Net("NET_A", classes=m.NetClassMemberships(physical="A")),)
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("CLEARANCE", "physical"),),
                net_classes=(m.NetClass("A", m.NetClassDomain.PHYSICAL),),
                class_pairs=(m.ClassPair(("A", "A"), "CLEARANCE"),),
            ),
        )
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "source" / "board.toml")
            destination = root / "result.brd"
            state = root / ".plaineda"
            with self.assertRaises(PlainEDAError) as unsupported:
                board_engine.build(manifest, destination, state, object())
            self.assertFalse(destination.exists())
            self.assertFalse(state.exists())
        self.assertEqual(unsupported.exception.diagnostic.code, "BOARD_CLASS_PAIR_UNSUPPORTED")

    def test_same_cset_name_across_families_requires_explicit_assignment_family(self):
        constraints = m.BoardConstraints(
            sets=(
                m.ConstraintSet("DEFAULT", m.ConstraintFamily.PHYSICAL),
                m.ConstraintSet("DEFAULT", m.ConstraintFamily.SPACING),
            ),
            assignments=(m.ConstraintAssignment("DEFAULT", m.Target(net="N")),),
        )
        with self.assertRaises(PlainEDAError):
            board(logical=m.BoardLogical((m.Net("N"),)), constraints=constraints)
        board(
            logical=m.BoardLogical((m.Net("N"),)),
            constraints=replace(
                constraints,
                assignments=(
                    m.ConstraintAssignment(
                        "DEFAULT", m.Target(net="N"), m.ConstraintFamily.PHYSICAL
                    ),
                ),
            ),
        )

    def test_generic_group_is_setlike_and_does_not_create_ownership(self):
        logical = m.BoardLogical((m.Net("N"), m.Net("M")))
        first = board(
            logical=logical,
            properties=m.BoardProperties(
                groups=(m.GenericGroup("G", (m.Target(net="N"), m.Target(net="M"))),)
            ),
        )
        second = replace(
            first,
            properties=m.BoardProperties(
                groups=(m.GenericGroup("G", tuple(reversed(first.properties.groups[0].members))),)
            ),
        )
        self.assertEqual(compare(first, second), ())

    def test_capability_requirements_cover_advanced_semantics(self):
        value = board(
            technology=replace(technology(), dynamic_fillet=m.DynamicFilletPolicy(enabled=False)),
            module_definitions=(m.ModuleDefinition(EntityId("module")),),
            placement=m.BoardPlacement(modules=(m.ModuleOccurrence("M", "module", P("0", "0")),)),
            design=m.BoardDesign(description=""),
        )
        required = source.required_features(value)
        for feature in (
            Feature.BLANK,
            Feature.DESIGN,
            Feature.DEFINITIONS,
            Feature.MODULE,
            Feature.DYNAMIC_FILLET,
        ):
            self.assertIn(feature, required)

    def test_standalone_module_definition_requires_its_own_native_capability(self):
        value = board(module_definitions=(m.ModuleDefinition(EntityId("module")),))

        self.assertIn(Feature.DEFINITIONS, source.required_features(value))
        self.assertIn(Feature.MODULE_DEFINITION, source.required_features(value))
        self.assertNotIn(Feature.MODULE, source.required_features(value))

    def test_authored_attachment_bytes_survive_relocation_and_fixed_point(self):
        value = board(
            attachments=(
                m.Attachment("fab-note", "application/octet-stream", b"A\0B\0", "note.bin"),
            )
        )
        with temporary_directory() as root:
            first = source.write_source(value, root / "first" / "board.toml")
            loaded = source.load(first)
            self.assertEqual(loaded.value.attachments[0].payload, b"A\0B\0")
            second = source.write_source(loaded.value, root / "second" / "board.toml")
            self.assertEqual(source.load(second).document, loaded.document)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertTrue(any(edge.relationship == "asset" for edge in loaded.snapshot.edges))

    def test_asset_filename_path_escape_is_rejected(self):
        for filename in ("../escape.bin", "sub/file.bin", "CON"):
            with self.assertRaises(PlainEDAError):
                m.Attachment("note", "application/octet-stream", b"x", filename)

    def test_snapshot_detects_changed_section_and_asset(self):
        value = board(
            design=m.BoardDesign(description="A"),
            attachments=(m.Attachment("note", "text/plain", b"x", "a.txt"),),
        )
        with temporary_directory() as root:
            loaded = source.load(source.write_source(value, root / "board.toml"))
            (root / "board.sources" / "design.toml").write_text(
                'schema = "plaineda/board-design/1"\ndescription = "B"\n', encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError):
                loaded.snapshot.verify()

    def test_source_labels_change_digest_but_not_native_semantics(self):
        first = source.from_data(source.blank())
        second = replace(first, id=EntityId("renamed"), name="Renamed")
        self.assertNotEqual(source.data(first), source.data(second))
        self.assertEqual(compare(first, second), ())

    def test_all_reference_sections_export_closed_finite_type_graph(self):
        for contract in CONTRACTS:
            with self.subTest(section=contract.section):
                first = provide(ReferenceRequest(schema=contract.schema))
                self.assertEqual(first, provide(ReferenceRequest(schema=contract.section)))
                self.assertEqual(first.require("schema"), contract.schema)
                self.assertNotIn("manifest_path", canonical_json(first))
                self.assertNotIn('"snapshot"', canonical_json(first))

    def test_checked_examples_parse_and_converge(self):
        examples = sorted((ROOT / "docs" / "examples" / "board").glob("*/board.toml"))
        self.assertGreaterEqual(len(examples), 4)
        for example in examples:
            with self.subTest(example=example.parent.name), temporary_directory() as root:
                loaded = source.load(example)
                first = source.write_source(loaded.value, root / "first" / "board.toml")
                second = source.write_source(
                    source.load(first).value, root / "second" / "board.toml"
                )
                self.assertEqual(source.load(first).document, source.load(second).document)
                self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_owned_and_shared_footprints_use_shared_loader_without_external_search(self):
        with temporary_directory() as root:
            fp = root / "local" / "footprint.toml"
            shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", fp.parent)
            footprint = read_footprint(fp)
            for form in ("file", "ref"):
                path = root / (form + ".toml")
                relation = table(
                    freeze(
                        {
                            form: "local/footprint.toml",
                            "id": footprint.id.value,
                            "schema": "plaineda/footprint/1",
                        }
                    )
                )
                write(path, source.blank().with_field("footprints", (relation,)))
                loaded = source.load(path)
                self.assertEqual(
                    loaded.value.footprints[0].footprint.semantic_state, footprint.semantic_state
                )
                self.assertTrue(
                    any(
                        edge.relationship == form and Path(edge.target) == fp
                        for edge in loaded.snapshot.edges
                    )
                )
                rebuilt = source.write_source(
                    loaded.value, root / (form + "-written") / "board.toml"
                )
                self.assertEqual(source.load(rebuilt).document, loaded.document)

    def test_inline_footprint_uses_same_decoder_and_writes_owned_file(self):
        with temporary_directory() as root:
            shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", root / "local")
            fp = root / "local" / "footprint.toml"
            original = read_footprint(fp)
            # Its section locators remain relative to its declaring source.
            path = root / "local" / "board.toml"
            write(
                path,
                source.blank().with_field("footprints", (Table((("inline", original.manifest),)),)),
            )
            loaded = source.load(path)
            self.assertEqual(
                loaded.value.footprints[0].footprint.semantic_state, original.semantic_state
            )
            staged = source.write_source(loaded.value, root / "written" / "board.toml")
            self.assertEqual(source.load(staged).document, loaded.document)

    def test_component_pin_membership_and_endpoint_assertions_validate(self):
        footprint = read_footprint(ROOT / "docs/examples/footprint/smd-pair")
        definition = m.FootprintDefinition(footprint.id, footprint)
        value = board(
            footprints=(definition,),
            placement=m.BoardPlacement((m.Component("R1", footprint.id.value, P("10", "2")),)),
            logical=m.BoardLogical((m.Net("GND", ("R1.1",)),)),
        )
        with self.assertRaises(PlainEDAError):
            replace(value, logical=m.BoardLogical((m.Net("GND", ("R1.999",)),)))
        with self.assertRaises(PlainEDAError):
            replace(
                value, logical=m.BoardLogical((m.Net("GND", ("R1.1",)), m.Net("VCC", ("R1.1",))))
            )
        with self.assertRaises(PlainEDAError):
            replace(
                value,
                technology=technology(),
                routing=m.BoardRouting(
                    (
                        m.Route(
                            "GND",
                            "TOP",
                            D("0.1"),
                            (m.RouteSegment(Line(P("0", "0"), P("1", "0"))),),
                            start_pin="R1.1",
                        ),
                    )
                ),
            )

    def test_missing_footprint_and_wrong_expected_identity_refuse(self):
        with self.assertRaises(PlainEDAError):
            board(placement=m.BoardPlacement((m.Component("R1", "missing", P("0", "0")),)))
        with temporary_directory() as root:
            fp = ROOT / "docs/examples/footprint/smd-pair/footprint.toml"
            write(
                root / "board.toml",
                source.blank().with_field(
                    "footprints",
                    (
                        table(
                            freeze(
                                {"ref": str(fp), "id": "WRONG", "schema": "plaineda/footprint/1"}
                            )
                        ),
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                source.load(root / "board.toml")
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_ID_MISMATCH")

    def test_unrelated_files_never_expand_closure(self):
        with temporary_directory() as root:
            path = source.write_source(board(), root / "board.toml")
            before = source.load(path)
            write(root / "unrelated.toml", source.blank("Unrelated", "other"))
            after = source.load(path)
            self.assertEqual(before.snapshot, after.snapshot)

    def test_reference_board_and_capture_names_do_not_collide(self):
        from plaineda.schematic.reference import provide as schematic_reference

        exported = table(provide(ReferenceRequest(schema="board")).require("types"))
        old = table(schematic_reference(ReferenceRequest(schema="schematic")).require("types"))
        self.assertIsNotNone(exported.get("BoardBus"))
        self.assertIsNotNone(exported.get("BoardPinOverride"))
        self.assertIsNone(exported.get("Bus"))
        self.assertIsNone(exported.get("PinOverride"))
        self.assertIsNotNone(old.get("Bus"))
        self.assertIsNotNone(old.get("PinOverride"))

    def test_route_partition_and_reverse_direction_do_not_change_physical_semantics(self):
        first = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Line(P("0", "0"), P("3", "0"))),))
        split = (
            m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Line(P("1", "0"), P("0", "0"))),)),
            m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Line(P("3", "0"), P("1", "0"))),)),
        )
        value = board(
            technology=technology(),
            logical=m.BoardLogical((m.Net("N"),)),
            routing=m.BoardRouting((first,)),
        )
        self.assertEqual(compare(value, replace(value, routing=m.BoardRouting(split))), ())
        with temporary_directory() as root:
            path = source.write_source(
                replace(value, routing=m.BoardRouting(split)), root / "board.toml"
            )
            self.assertEqual(source.load(path).document, source.data(value))

    def test_branch_junction_preserves_three_routes_without_authored_nodes(self):
        routes = tuple(
            m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Line(P("1", "0"), end)),))
            for end in (P("0", "0"), P("2", "0"), P("1", "1"))
        )
        result = normalize(routes)
        self.assertEqual(len(result), 3)
        self.assertEqual(sum(len(route.segments) for route in result), 3)
        self.assertEqual(normalize(tuple(reversed(routes))), result)

    def test_coincident_route_multiplicity_and_arc_winding_survive(self):
        route = m.Route("N", "TOP", D("0.2"), (m.RouteSegment(Line(P("0", "0"), P("1", "0"))),))
        duplicated = normalize((route, route))
        self.assertEqual(sum(len(item.segments) for item in duplicated), 2)
        arc = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (m.RouteSegment(Arc(P("0", "0"), P("1", "1"), P("0", "1"), False)),),
        )
        reverse_arc = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (m.RouteSegment(Arc(P("1", "1"), P("0", "0"), P("0", "1"), True)),),
        )
        self.assertEqual(normalize((arc,)), normalize((reverse_arc,)))

    def test_normalization_preserves_via_and_explicit_endpoint_barriers(self):
        route = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (
                m.RouteSegment(Line(P("0", "0"), P("1", "0"))),
                m.RouteSegment(Line(P("1", "0"), P("2", "0"))),
            ),
        )
        self.assertEqual(len(normalize((route,))[0].segments), 1)
        self.assertEqual(len(normalize((route,), barriers=frozenset({P("1", "0")}))), 2)
        protected = replace(route, start_pin="U1.1")
        self.assertEqual(normalize((protected,)), (protected,))

    def test_route_normalization_preserves_width_changes_in_single_readable_chain(self):
        route = m.Route(
            "N",
            "TOP",
            D("0.2"),
            (
                m.RouteSegment(Line(P("0", "0"), P("1", "0"))),
                m.RouteSegment(Line(P("1", "0"), P("2", "0"))),
                m.RouteSegment(Line(P("2", "0"), P("3", "0")), width=D("0.3")),
            ),
        )
        normalized = normalize((route,))
        self.assertEqual(len(normalized), 1)
        self.assertEqual(len(normalized[0].segments), 2)
        self.assertEqual(normalized[0].width, D("0.2"))
        self.assertEqual(normalized[0].segments[1].width, D("0.3"))

    def test_vias_arrays_and_manufacturing_round_trip_without_derived_results(self):
        zero = P("0", "0")
        recipe = Padstack(
            EntityId("via:through"),
            "THROUGH",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D("0.3"), D("0.3"), "PLATED", zero),
            (
                Pad("TOP", "REGULAR", "CIRCLE", D("0.6"), D("0.6"), zero),
                Pad("BOTTOM", "REGULAR", "CIRCLE", D("0.6"), D("0.6"), zero),
            ),
        )
        positions = (P("10", "2"), P("11", "2"))
        vias = tuple(m.Via("GND", at, recipe.id.value, "TOP", "BOTTOM") for at in positions)
        locators = tuple(m.ViaLocator(at, recipe.id.value, "TOP", "BOTTOM") for at in positions)
        value = board(
            technology=technology(),
            logical=m.BoardLogical((m.Net("GND"),)),
            padstacks=(recipe,),
            routing=m.BoardRouting(
                vias=vias, via_arrays=(m.ViaArray("stitch", "GND", locators, rows=1, columns=2),)
            ),
            manufacturing=m.BoardManufacturing(
                films=(m.Film("Top copper", (m.FilmLayer("ETCH", "TOP"),), mirrored=True),),
                backdrill=m.Backdrill(
                    layer_pairs=(m.BackdrillLayerPair("TOP", "BOTTOM"),),
                    overrides=(
                        m.BackdrillOverride(via=locators[0], excluded=False, maximum_stub=D("0.2")),
                    ),
                    maximum_stub=D("0.3"),
                ),
                test_preparation=m.TestPreparation(top=True, bottom=False, grid=D("0.5")),
                waivers=(
                    m.Waiver(
                        "spacing", (m.Target(net="GND"),), "Approved fixture", at=positions[0]
                    ),
                ),
            ),
        )
        with temporary_directory() as root:
            loaded = source.load(source.write_source(value, root / "board.toml"))
            self.assertEqual(loaded.document, source.data(value))
            second = source.load(source.write_source(loaded.value, root / "second" / "board.toml"))
            self.assertEqual(second.document, loaded.document)
        required = source.required_features(value)
        for feature in (
            Feature.DEFINITIONS,
            Feature.VIA_ARRAY,
            Feature.MANUFACTURING,
            Feature.BACKDRILL,
        ):
            self.assertIn(feature, required)
        self.assertNotIn("actual", canonical_json(source.data(value)))

    def test_padstack_names_follow_every_typed_board_via_reference_and_rename(self):
        zero, end = P("0", "0"), P("2", "0")
        recipe = Padstack(
            EntityId("legacy:pad"),
            "THROUGH",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D("0.3"), D("0.3"), "PLATED", zero),
            (),
        )
        locators = tuple(m.ViaLocator(at, recipe.id.value, "TOP", "BOTTOM") for at in (zero, end))
        value = board(
            technology=technology(),
            padstacks=(recipe,),
            logical=m.BoardLogical((m.Net("GND"),)),
            routing=m.BoardRouting(
                routes=(
                    m.Route(
                        "GND",
                        "TOP",
                        D("0.2"),
                        (m.RouteSegment(Line(zero, end)),),
                        start_via=locators[0],
                        end_via=locators[1],
                    ),
                ),
                vias=tuple(
                    m.Via("GND", at, recipe.id.value, "TOP", "BOTTOM") for at in (zero, end)
                ),
                via_arrays=(m.ViaArray("array", "GND", locators),),
            ),
            manufacturing=m.BoardManufacturing(
                backdrill=m.Backdrill(
                    overrides=(m.BackdrillOverride(via=locators[0], excluded=True),)
                )
            ),
            properties=m.BoardProperties(groups=(m.GenericGroup("vias", (), vias=locators),)),
        )
        with temporary_directory() as root:
            path = source.write_source(value, root / "first" / "board.toml")
            loaded = source.load(path)
            self.assertEqual(loaded.value.routing.vias[0].padstack, "THROUGH")
            self.assertNotIn("legacy:pad", canonical_json(loaded.document))
            second = source.load(source.write_source(loaded.value, root / "second" / "board.toml"))
            self.assertEqual(second.document, loaded.document)
            plan, validate = prepare(path, "padstack", "THROUGH", "RENAMED", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            changed = source.load(path).value
            self.assertEqual(changed.padstacks[0].name, "RENAMED")
            self.assertTrue(all(v.padstack == "RENAMED" for v in changed.routing.vias))
            self.assertEqual(changed.routing.routes[0].start_via.padstack, "RENAMED")
            self.assertEqual(changed.routing.routes[0].end_via.padstack, "RENAMED")
            self.assertTrue(
                all(v.padstack == "RENAMED" for v in changed.routing.via_arrays[0].members)
            )
            self.assertEqual(changed.manufacturing.backdrill.overrides[0].via.padstack, "RENAMED")
            self.assertTrue(all(v.padstack == "RENAMED" for v in changed.properties.groups[0].vias))

    def test_duplicate_vias_preserve_multiplicity_but_ambiguous_locator_refuses(self):
        zero = P("0", "0")
        recipe = Padstack(
            EntityId("v"),
            "V",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D("0.3"), D("0.3"), "PLATED", zero),
            (),
        )
        via = m.Via("GND", P("1", "1"), "v")
        value = board(
            technology=technology(),
            logical=m.BoardLogical((m.Net("GND"),)),
            padstacks=(recipe,),
            routing=m.BoardRouting(vias=(via, via)),
        )
        self.assertEqual(len(value.routing.vias), 2)
        with self.assertRaises(PlainEDAError):
            replace(
                value,
                routing=replace(
                    value.routing,
                    via_arrays=(m.ViaArray("ambiguous", "GND", (m.ViaLocator(via.at, "v"),)),),
                ),
            )

    def test_module_and_viastructure_definitions_are_owned_typed_source_not_native_bytes(self):
        value = board(
            technology=technology(),
            logical=m.BoardLogical((m.Net("PWR"),)),
            module_definitions=(m.ModuleDefinition(EntityId("channel:A")),),
            via_structure_definitions=(
                m.ViaStructureDefinition(
                    EntityId("transition:1"), logical=m.BoardLogical((m.Net("local"),))
                ),
            ),
            placement=m.BoardPlacement(
                modules=(m.ModuleOccurrence("CHANNEL_A", "channel:A", P("10", "2")),),
                via_structures=(m.ViaStructureOccurrence("transition:1", P("11", "2"), "PWR"),),
            ),
        )
        with temporary_directory() as root:
            loaded = source.load(source.write_source(value, root / "board.toml"))
            self.assertEqual(source.data(value), loaded.document)
            self.assertGreaterEqual(
                sum(edge.relationship == "file" for edge in loaded.snapshot.edges), 4
            )
        self.assertIn(Feature.MODULE, source.required_features(value))
        self.assertIn(Feature.VIA_STRUCTURE, source.required_features(value))
        with self.assertRaises(PlainEDAError):
            replace(
                value,
                placement=replace(
                    value.placement,
                    modules=(m.ModuleOccurrence("BAD", "not-declared", P("0", "0")),),
                ),
            )

    def test_shape_group_membership_selects_authored_geometry_without_shape_ids(self):
        shape = m.CopperShape("GND", "TOP", Circle(P("10", "2"), D(2)))
        locator = m.ShapeLocator("GND", "TOP", shape.boundary)
        value = board(
            technology=technology(),
            logical=m.BoardLogical((m.Net("GND"),)),
            copper=m.BoardCopper((shape,)),
            properties=m.BoardProperties(groups=(m.GenericGroup("pour", (), shapes=(locator,)),)),
        )
        with temporary_directory() as root:
            self.assertEqual(
                source.load(source.write_source(value, root / "board.toml")).document,
                source.data(value),
            )
        with self.assertRaises(PlainEDAError):
            replace(value, copper=m.BoardCopper((shape, shape)))

    def test_shared_sections_including_empty_and_padstacks_keep_deliberate_refs(self):
        with temporary_directory() as root:
            write(
                root / "shared" / "design.toml",
                source.section_data("design", m.BoardDesign(description="shared")),
            )
            write(
                root / "shared" / "technology.toml",
                source.section_data("technology", m.BoardTechnology()),
            )
            recipe = read_footprint(ROOT / "docs/examples/footprint/smd-pair").padstacks[0].document
            write(root / "shared" / "pad.toml", recipe)
            original = (
                source.blank()
                .with_field(
                    "design",
                    table(
                        freeze(
                            {"ref": "shared/design.toml", "schema": source.section_schema("design")}
                        )
                    ),
                )
                .with_field(
                    "technology",
                    table(
                        freeze(
                            {
                                "ref": "shared/technology.toml",
                                "schema": source.section_schema("technology"),
                            }
                        )
                    ),
                )
                .with_field(
                    "padstacks",
                    (
                        table(
                            freeze(
                                {
                                    "ref": "shared/pad.toml",
                                    "schema": "plaineda/footprint-padstack/1",
                                }
                            )
                        ),
                    ),
                )
            )
            write(root / "board.toml", original)
            loaded = source.load(root / "board.toml")
            output = source.write_source(loaded.value, root / "written" / "board.toml")
            written = source.load(output)
            self.assertEqual(loaded.document, written.document)
            self.assertEqual(len(written.value.source_bindings), 3)
            from plaineda.core.document import load as load_document

            declaration = load_document(output)
            self.assertIsNotNone(table(declaration.require("technology")).get("ref"))
            self.assertFalse((output.parent / "board.sources").exists())
            with self.assertRaises(PlainEDAError) as caught:
                source.write_source(
                    replace(
                        loaded.value, design=m.BoardDesign(description="mutated resolved value")
                    ),
                    root / "bad" / "board.toml",
                )
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED")

    def test_local_constraint_override_needs_no_invented_set_name(self):
        value = board(
            logical=m.BoardLogical((m.Net("DATA"),)),
            constraints=m.BoardConstraints(
                overrides=(
                    m.ConstraintOverride(
                        m.Target(net="DATA"),
                        m.ConstraintValues(minimum_width=D("0.125"), vias=()),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
                design_values=(
                    m.ConstraintDesignValue(
                        m.ConstraintFamily.SPACING, m.ConstraintValues(minimum_spacing=D("0.15"))
                    ),
                ),
            ),
        )
        with temporary_directory() as root:
            path = source.write_source(value, root / "board.toml")
            document = (root / "board.sources" / "constraints.toml").read_text(encoding="utf-8")
            self.assertNotIn("name =", document)
            self.assertIn("minimum_width = 0.125", document)
            loaded = source.load(path)
            self.assertEqual(loaded.document, source.data(value))
            exported = table(provide(ReferenceRequest(schema="constraints")).require("types"))
            fields = canonical_json(exported.require("ConstraintValues"))
            self.assertNotIn('"name":"name"', fields)

    def test_operational_source_binding_metadata_is_not_an_authored_field(self):
        for name in ("source_bindings", "bindings"):
            with self.assertRaises(PlainEDAError) as caught:
                source.from_data(source.blank().with_field(name, ()))
            self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")

    def test_source_scope_keeps_cached_reads_and_nested_scope_without_sibling_prefix(self):
        with temporary_directory() as root:
            for name in ("a", "b", "c"):
                write(root / (name + ".toml"), table(freeze({"value": name})))
            graph = SourceGraph()
            graph.document(root / "a.toml")
            with graph.scope() as parent:
                graph.document(root / "b.toml")
                with graph.scope() as child:
                    graph.document(root / "a.toml")
                    graph.record(str(root / "b.toml"), str(root / "a.toml"), "ref")
                graph.document(root / "c.toml")
            self.assertEqual({item.path.name for item in graph.snapshot(child).inputs}, {"a.toml"})
            self.assertEqual(
                {item.path.name for item in graph.snapshot(parent).inputs},
                {"a.toml", "b.toml", "c.toml"},
            )
            self.assertEqual(
                {item.alias.name for item in graph.snapshot(child).path_bindings}, {"a.toml"}
            )
            self.assertEqual(len(graph.snapshot(child).edges), 1)
            self.assertEqual(len(graph.snapshot().inputs), 3)
            write(root / "b.toml", table(freeze({"value": "changed middle"})))
            with self.assertRaises(PlainEDAError):
                graph.snapshot(parent)

    def test_shared_footprint_loader_captures_own_closure_without_prior_sibling_inputs(self):
        with temporary_directory() as root:
            for name in ("first", "second"):
                shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", root / name)
            graph = SourceGraph()
            first_manifest = graph.resolve_table(root / "first" / "footprint.toml")
            first = read_footprint(root / "first", graph=graph, manifest=first_manifest)
            second_manifest = graph.resolve_table(root / "second" / "footprint.toml")
            second = read_footprint(root / "second", graph=graph, manifest=second_manifest)
            self.assertTrue(all(path.is_relative_to(root / "first") for path, _ in first.inputs))
            self.assertTrue(all(path.is_relative_to(root / "second") for path, _ in second.inputs))
            self.assertEqual(len(first.inputs), len(second.inputs))
            self.assertEqual(len(graph.snapshot().inputs), len(first.inputs) + len(second.inputs))
            next(section.path for section in second.sections if section.name == "pins").write_text(
                'schema="changed"', encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError):
                second.snapshot.verify()

    def test_embedded_footprint_scopes_isolate_directory_alias_in_both_orders(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), temporary_directory() as root:
                coupon = root / "coupon"
                shutil.copytree(ROOT / "tests/fixtures/analysis/board/coupon", coupon)
                alias = coupon / "board.sources/footprints/connector-2"
                first = root / "connector-first"
                second = root / "connector-second"
                alias.rename(first)
                shutil.copytree(first, second)
                directory_junction(alias, first)
                try:
                    path = coupon / "board.toml"
                    if reverse:
                        document = SourceGraph().document(path)
                        write(
                            path,
                            document.with_field(
                                "footprints",
                                tuple(reversed(sequence(document.require("footprints")))),
                            ),
                        )
                    loaded = source.load(path)
                    children = {item.id.value: item.footprint for item in loaded.value.footprints}
                    for name, child in children.items():
                        own = (
                            first
                            if name == "connector-2"
                            else (coupon / "board.sources/footprints/r0402")
                        )
                        sibling = children["r0402" if name == "connector-2" else "connector-2"]
                        expected = {path.resolve() for path in own.rglob("*.toml")} | {path}
                        self.assertEqual({item.path for item in child.snapshot.inputs}, expected)
                        self.assertEqual({item for item, _ in child.inputs}, expected)
                        for binding in child.snapshot.path_bindings:
                            self.assertFalse(binding.target.is_relative_to(sibling.root))
                            self.assertFalse(binding.alias.is_relative_to(sibling.root))
                        self.assertTrue(
                            any(
                                edge.owner == str(path)
                                and edge.target == str(child.manifest_path)
                                and edge.relationship == "file"
                                for edge in child.snapshot.edges
                            )
                        )
                        for edge in child.snapshot.edges:
                            self.assertFalse(Path(edge.target).is_relative_to(sibling.root))
                        self.assertEqual(
                            child.snapshot.owned_sources(child.manifest_path), expected - {path}
                        )
                    alias.rmdir()
                    directory_junction(alias, second)
                    children["r0402"].snapshot.verify()
                    for snapshot in (loaded.snapshot, children["connector-2"].snapshot):
                        with self.assertRaises(PlainEDAError) as caught:
                            snapshot.verify()
                        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                        self.assertTrue(
                            Path(caught.exception.diagnostic.location).is_relative_to(alias)
                        )
                finally:
                    if alias.is_junction():
                        alias.rmdir()

    def test_embedded_forwarder_is_guarded_without_changing_semantic_digest(self):
        with temporary_directory() as root:
            coupon = root / "coupon"
            shutil.copytree(ROOT / "tests/fixtures/analysis/board/coupon", coupon)
            target = root / "shared/r0402"
            shutil.copytree(
                ROOT / "tests/fixtures/analysis/occurrence-contact/footprints/r0402", target
            )
            forwarder = coupon / "board.sources/footprints/r0402/footprint.toml"
            locator = Path(os.path.relpath(target / "footprint.toml", forwarder.parent)).as_posix()
            write(forwarder, table(freeze({"ref": locator})))
            loaded = source.load(coupon / "board.toml")
            child = next(
                item.footprint for item in loaded.value.footprints if item.id.value == "r0402"
            )
            self.assertIn(forwarder, {item.path for item in child.snapshot.inputs})
            self.assertTrue(
                any(
                    edge.owner == str(forwarder) and edge.relationship == "ref"
                    for edge in child.snapshot.edges
                )
            )
            before = child.semantic_digest
            forwarder.write_text(
                forwarder.read_text() + "\n# selection comment\n", encoding="utf-8"
            )
            for snapshot in (loaded.snapshot, child.snapshot):
                with self.assertRaises(PlainEDAError) as caught:
                    snapshot.verify()
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertEqual(caught.exception.diagnostic.location, str(forwarder))
            fresh = source.load(coupon / "board.toml")
            self.assertEqual(
                before,
                next(
                    item.footprint.semantic_digest
                    for item in fresh.value.footprints
                    if item.id.value == "r0402"
                ),
            )

    def test_embedded_library_selection_guards_indexes_and_preserves_ref(self):
        with temporary_directory() as root:
            coupon = root / "coupon"
            shutil.copytree(ROOT / "tests/fixtures/analysis/board/coupon", coupon)
            library = root / "library"
            library.mkdir()
            missing = root / "missing"
            missing.mkdir()
            index = library / "plaineda-library.toml"
            write(
                index,
                table(
                    freeze(
                        {
                            "schema": "plaineda/library-index/1",
                            "artifacts": [
                                {
                                    "id": "footprint:r0402",
                                    "path": (
                                        "../coupon/board.sources/footprints/"
                                        "r0402/footprint.toml"
                                    ),
                                }
                            ],
                        }
                    )
                ),
            )
            resolver = Resolver((Provider("missing", missing), Provider("parts", library)))
            path = coupon / "board.toml"
            document = SourceGraph().document(path)
            rows = tuple(
                table(row).without("file").with_field("ref", "footprint:r0402")
                if table(row).get("id") == "r0402"
                else row
                for row in sequence(document.require("footprints"))
            )
            write(path, document.with_field("footprints", rows))
            loaded = source.load(path, graph=resolver.source_graph())
            child = next(
                item.footprint for item in loaded.value.footprints if item.id.value == "r0402"
            )
            for selected in (index, missing / "plaineda-library.toml"):
                self.assertIn(selected, {item.path for item in child.snapshot.inputs})
            self.assertTrue(any(edge.relationship == "library" for edge in child.snapshot.edges))
            written = source.write_source(loaded.value, root / "written/board.toml")
            reopened = source.load(written, graph=resolver.source_graph())
            self.assertEqual(loaded.document, reopened.document)
            ref = next(
                item.relationship for item in reopened.value.footprints if item.id.value == "r0402"
            )
            self.assertEqual(ref.locator, "footprint:r0402")
            standalone_graph = resolver.source_graph()
            selected = resolver.artifact(Reference.parse("footprint:r0402"), standalone_graph)
            standalone = read_footprint(selected, graph=standalone_graph)
            self.assertEqual(child.semantic_state, standalone.semantic_state)
            index.write_text(index.read_text() + "\n# index changed\n", encoding="utf-8")
            for snapshot in (loaded.snapshot, child.snapshot, standalone.snapshot):
                with self.assertRaises(PlainEDAError) as caught:
                    snapshot.verify()
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertEqual(caught.exception.diagnostic.location, str(index))

    def test_inline_footprint_writer_preserves_nested_shared_ref_and_excludes_board_siblings(self):
        with temporary_directory() as root:
            shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", root / "local")
            original = read_footprint(root / "local")
            domains = table(original.manifest.require("domains")).with_field(
                "pins",
                table(
                    freeze(
                        {
                            "ref": "footprint.sources/pins.toml",
                            "schema": "plaineda/footprint-pins/1",
                        }
                    )
                ),
            )
            manifest = original.manifest.with_field("domains", domains)
            write(
                root / "local" / "unrelated-design.toml",
                source.section_data("design", m.BoardDesign(description="Board owned sibling")),
            )
            root_document = (
                source.blank()
                .with_field(
                    "design",
                    table(
                        freeze(
                            {
                                "file": "unrelated-design.toml",
                                "schema": source.section_schema("design"),
                            }
                        )
                    ),
                )
                .with_field("footprints", (Table((("inline", manifest),)),))
            )
            write(root / "local" / "board.toml", root_document)
            loaded = source.load(root / "local" / "board.toml")
            target = source.write_source(loaded.value, root / "written" / "board.toml")
            rebuilt = source.load(target)
            self.assertEqual(loaded.document, rebuilt.document)
            footprint = rebuilt.value.footprints[0].footprint
            pins = table(table(footprint.manifest.require("domains")).require("pins"))
            self.assertIsNotNone(pins.get("ref"))
            self.assertFalse((footprint.root / "footprint.sources/pins.toml").exists())
            self.assertFalse((footprint.root / "unrelated-design.toml").exists())


if __name__ == "__main__":
    unittest.main()
