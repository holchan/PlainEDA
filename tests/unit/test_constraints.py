"""Constraint boundaries reject ambiguous definitions and missing references."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import model as board_model
from plaineda.board.comparison import compare as compare_boards
from plaineda.board.source import blank as blank_board
from plaineda.board.source import from_data as board_from_data
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, equal, load, loads, sequence, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.constraints import (
    CONSTRAINTS_SCHEMA,
    LEGACY_SCHEMA,
    Assignment,
    Constraints,
    Definition,
    Mode,
    Value,
)
from plaineda.native.allegro import constraints as native_constraints
from plaineda.native.allegro import property_reader
from plaineda.native.allegro.build import build as native_build
from plaineda.native.allegro.constraints import Decoded
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.pad_masters import sources as pad_master_sources
from tests.support import temporary_directory


class ConstraintTests(unittest.TestCase):
    def test_cset_v1_verifies_effective_values_for_default_equal_layer_override(self):
        units = Units("mm", 4)
        native_default = native_constraints.default_values("Physical", "TOP", units)["width_min"]
        common_value = D("0.2000")
        state = Constraints(
            csets=(
                CSet(
                    "POWER",
                    "physical",
                    (ConstraintRule("width_min", common_value),),
                    (CSetLayerGroup(("TOP",), (ConstraintRule("width_min", native_default),)),),
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (NativeObject("root", Fields(()), None),),
            (),
            (),
        )

        top_values = native_constraints.default_values("Physical", "TOP", units)
        bottom_values = native_constraints.default_values("Physical", "BOTTOM", units)
        top_values["width_min"] = native_default
        bottom_values["width_min"] = common_value
        modes_by_family: dict[str, list[tuple[str, object]]] = {}
        for (family, name), value in native_constraints.generic_modes().items():
            modes_by_family.setdefault(family, []).append((name, value))
        observed = replace(
            observed,
            inventory=(
                (
                    "generic_constraints",
                    (
                        (
                            "physical",
                            (
                                (
                                    "POWER",
                                    None,
                                    (
                                        ("TOP", tuple(top_values.items())),
                                        ("BOTTOM", tuple(bottom_values.items())),
                                    ),
                                ),
                            ),
                        ),
                        ("spacing", ()),
                        ("sameNet", ()),
                    ),
                ),
                (
                    "generic_constraint_modes",
                    tuple((family, tuple(rows)) for family, rows in modes_by_family.items()),
                ),
            ),
        )
        definitions, _modes = native_constraints.read_generic(observed, units)
        (actual_definition,) = definitions
        self.assertEqual(
            actual_definition.values,
            (Value("width_min", common_value, "BOTTOM"),),
        )
        with patch(
            "plaineda.native.allegro.constraints.read",
            return_value=Decoded(Constraints(definitions), ()),
        ):
            native_constraints.verify(state, observed, units)

        mutated_definition = replace(
            actual_definition,
            values=(
                Value("width_min", common_value, "BOTTOM"),
                Value("width_min", D("0.1280"), "TOP"),
            ),
        )
        with (
            patch(
                "plaineda.native.allegro.constraints.read",
                return_value=Decoded(Constraints((mutated_definition,)), ()),
            ),
            self.assertRaises(PlainEDAError) as caught,
        ):
            native_constraints.verify(state, observed, units)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_MISMATCH")

        plan = native_constraints.plan(state, units=units)
        self.assertIn(
            '(unless (axlCNSSetPhysical "POWER" "TOP" \'width_min 0.127) '
            '(error "CONSTRAINT_VALUE_FAILED"))',
            plan,
        )
        self.assertEqual(
            native_constraints.cset_signature(
                state,
                units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            ),
            (("Physical", "POWER", False, (("BOTTOM", "width_min", common_value),)),),
        )

    def test_board_cset_comparison_keeps_its_existing_default_canonicalization(self):
        units = Units("mm", 4)
        native_default = native_constraints.default_values("Physical", "TOP", units)["width_min"]
        common_value = D("0.2000")
        board = board_from_data(blank_board(unit="mm", accuracy=4))
        common = CSet("POWER", "physical", (ConstraintRule("width_min", common_value),))
        override = CSet(
            "POWER",
            "physical",
            (ConstraintRule("width_min", common_value),),
            (CSetLayerGroup(("TOP",), (ConstraintRule("width_min", native_default),)),),
        )
        before = replace(board, constraints=board_model.BoardConstraints(csets=(common,)))
        after = replace(board, constraints=board_model.BoardConstraints(csets=(override,)))

        changes = tuple(
            (change.path, change.before, change.after) for change in compare_boards(before, after)
        )
        self.assertEqual(
            changes,
            (("constraint_cset_signature[0][3][1]", ("TOP", "width_min", common_value), None),),
        )

    def test_legacy_constraints_explicitly_migrate_to_cset_v1_without_loss(self):
        legacy_document = loads(
            """
schema = "plaineda/footprint-constraints/1"
assignments = []
modes = []

[[sets]]
id = "constraint:legacy-power"
family = "Physical"
name = "POWER"
locked = true

[[sets.values]]
name = "width_min"
value = 0.20

[[sets.values]]
name = "neckwidth_min"
value = 0.25
layer = "TOP"
"""
        )
        legacy = Constraints.read(legacy_document)
        legacy_before = legacy.document()
        migrated = legacy.to_cset_v1(
            layers=("TOP", "INNER1", "BOTTOM"),
            eligible_layers=("TOP", "INNER1", "BOTTOM"),
        )

        self.assertEqual(legacy.source_schema, "plaineda/footprint-constraints/1")
        self.assertEqual(legacy.document(), legacy_before)
        self.assertEqual(migrated.source_schema, CONSTRAINTS_SCHEMA)
        self.assertEqual((migrated.definitions, migrated.assignments, migrated.modes), ((), (), ()))
        (cset,) = migrated.csets
        self.assertEqual((cset.family, cset.name, cset.locked), ("physical", "POWER", True))
        self.assertEqual(
            tuple((rule.name, rule.value) for rule in cset.rules),
            (("width_min", D("0.2")),),
        )
        self.assertEqual(cset.layers[0].names, ("TOP",))
        self.assertEqual(
            tuple((rule.name, rule.value) for rule in cset.layers[0].rules),
            (("neckwidth_min", D("0.25")),),
        )

        canonical = migrated.document()
        (encoded_cset,) = sequence(canonical.require("csets"))
        encoded_cset = table(encoded_cset)
        self.assertEqual(canonical.get("schema"), CONSTRAINTS_SCHEMA)
        self.assertIsNone(canonical.get("sets"))
        self.assertIsNone(encoded_cset.get("id"))
        readback = Constraints.read(
            loads(dumps(canonical)),
            layers=("TOP", "INNER1", "BOTTOM"),
            eligible_layers=("TOP", "INNER1", "BOTTOM"),
        )
        self.assertEqual(readback.document(), canonical)
        self.assertEqual(readback.csets, migrated.csets)

    def test_footprint_readback_migration_normalizes_global_vias_and_global_scalars(self):
        readback = Constraints(
            definitions=(
                Definition(
                    EntityId("constraint:empty-vias"),
                    "Physical",
                    "EMPTY_VIAS",
                    (Value("vias", "", "TOP"),),
                ),
                Definition(
                    EntityId("constraint:ordered-vias"),
                    "Physical",
                    "ORDERED_VIAS",
                    (Value("vias", "VIA:VIA_B:VIA_A:", "TOP"),),
                ),
                Definition(
                    EntityId("constraint:global-gap"),
                    "Spacing",
                    "GLOBAL_GAP",
                    (Value("bbvia_gap", D("0.20"), "TOP"),),
                ),
            )
        )

        migrated = native_constraints.migrate_footprint_generic_readback_to_cset_v1(
            readback,
            Units("mm", 4),
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        csets = {(item.family, item.name): item for item in migrated.csets}
        self.assertEqual(csets["physical", "EMPTY_VIAS"].rules, (ConstraintRule("vias", ()),))
        self.assertEqual(
            csets["physical", "ORDERED_VIAS"].rules,
            (ConstraintRule("vias", ("VIA_B", "VIA_A")),),
        )
        self.assertEqual(
            csets["spacing", "GLOBAL_GAP"].rules,
            (ConstraintRule("bbvia_gap", D("0.20")),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            readback.to_cset_v1(layers=("TOP", "BOTTOM"), eligible_layers=("TOP", "BOTTOM"))
        self.assertEqual(caught.exception.diagnostic.code, "GLOBAL_RULE_IN_LAYER_SCOPE")

    def test_footprint_readback_migration_refuses_malformed_or_multilayer_global_vias(self):
        cases = (
            (("VIA:", "TOP"),),
            (("", "BOTTOM"),),
            (("", "TOP"), ("", "BOTTOM")),
        )
        for values in cases:
            with self.subTest(values=values), self.assertRaises(PlainEDAError) as caught:
                definition = Definition(
                    EntityId("constraint:via"),
                    "Physical",
                    "VIA_SOURCE",
                    tuple(Value("vias", value, layer) for value, layer in values),
                )
                readback = Constraints(definitions=(definition,))
                native_constraints.migrate_footprint_generic_readback_to_cset_v1(
                    readback,
                    Units("mm", 4),
                    layers=("TOP", "BOTTOM"),
                    eligible_layers=("TOP", "BOTTOM"),
                )
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_UNCLASSIFIED")

    def test_footprint_readback_migration_validates_units_and_duplicate_raw_values(self):
        off_grid = Constraints(
            definitions=(
                Definition(
                    EntityId("constraint:gap"),
                    "Spacing",
                    "OFF_GRID_GAP",
                    (Value("bbvia_gap", D("0.20001"), "TOP"),),
                ),
            )
        )
        with self.assertRaises(PlainEDAError) as caught:
            native_constraints.migrate_footprint_generic_readback_to_cset_v1(
                off_grid,
                Units("mm", 4),
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            )
        self.assertEqual(caught.exception.diagnostic.code, "VALUE_OFF_GRID")

        malformed_definition = Definition(
            EntityId("constraint:duplicate-gap"),
            "Spacing",
            "DUPLICATE_GAP",
            (
                Value("bbvia_gap", D("0.2000"), "TOP"),
                Value("bbvia_gap", D("0.2000"), "TOP"),
            ),
        )
        malformed_state = object.__new__(Constraints)
        object.__setattr__(malformed_state, "definitions", (malformed_definition,))
        object.__setattr__(malformed_state, "assignments", ())
        object.__setattr__(malformed_state, "modes", ())
        object.__setattr__(malformed_state, "csets", ())
        object.__setattr__(malformed_state, "source_schema", LEGACY_SCHEMA)
        with self.assertRaises(PlainEDAError) as caught:
            native_constraints.migrate_footprint_generic_readback_to_cset_v1(
                malformed_state,
                Units("mm", 4),
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            )
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_UNCLASSIFIED")

    def test_legacy_cset_migration_refuses_unrepresentable_state_and_owners(self):
        document = loads(
            """
schema = "plaineda/footprint-constraints/1"
assignments = []
modes = []
[[sets]]
id = "constraint:legacy-power"
family = "Physical"
name = "POWER"
[[sets.values]]
name = "width_min"
value = 0.20
layer = "TOP"
"""
        )
        legacy = Constraints.read(document)
        legacy_before = legacy.document()
        cases = (
            (
                replace(
                    legacy,
                    assignments=(Assignment("net:1", legacy.definitions[0].id),),
                ),
                "assignments",
            ),
            (replace(legacy, modes=(Mode("Physical", "DRC", True),)), "modes"),
        )
        for state, location in cases:
            with self.subTest(location=location), self.assertRaises(PlainEDAError) as caught:
                state.to_cset_v1(layers=("TOP", "BOTTOM"), eligible_layers=("TOP",))
            self.assertEqual(caught.exception.diagnostic.code, "LEGACY_CSET_MIGRATION_UNSUPPORTED")
            self.assertEqual(caught.exception.diagnostic.location, location)

        ineligible = legacy.to_cset_v1
        with self.assertRaises(PlainEDAError) as caught:
            ineligible(layers=("TOP", "BOTTOM"), eligible_layers=("BOTTOM",))
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_LAYER_SCOPE")

        unknown_family = replace(
            legacy,
            definitions=(replace(legacy.definitions[0], family="Assembly"),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            unknown_family.to_cset_v1(layers=("TOP", "BOTTOM"), eligible_layers=("TOP",))
        self.assertEqual(caught.exception.diagnostic.code, "UNSUPPORTED_CSET_FAMILY")

        unknown_rule = replace(
            legacy,
            definitions=(
                replace(
                    legacy.definitions[0],
                    values=(Value("uncatalogued", D("0.2"), "TOP"),),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            unknown_rule.to_cset_v1(layers=("TOP", "BOTTOM"), eligible_layers=("TOP",))
        self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_CONSTRAINT_RULE")

        duplicate_owner = loads(
            """
schema = "plaineda/footprint-constraints/1"
assignments = []
modes = []
[[sets]]
id = "constraint:legacy-power-a"
family = "Physical"
name = "POWER"
[[sets]]
id = "constraint:legacy-power-b"
family = "Physical"
name = "POWER"
"""
        )
        with self.assertRaises(PlainEDAError) as caught:
            Constraints.read(duplicate_owner)
        self.assertEqual(caught.exception.diagnostic.code, "SCHEMA_VIOLATION")
        self.assertEqual(legacy.document(), legacy_before)

    def test_native_electrical_csets_use_name_unless_an_external_owner_targets_them(self):
        definition = Definition(EntityId("constraint:authored-id"), "Electrical", "HIGH")
        state = Constraints((definition,))
        program = "\n".join(native_constraints.plan(state))

        self.assertIn('(setarray pedaEntities "constraint:authored-id" pedaConstraint)', program)

    def test_repeated_via_list_is_refused_by_the_native_plan(self):
        distinct = Constraints(
            csets=(CSet("VIA_LIST", "physical", (ConstraintRule("vias", ("VIA_A", "VIA_B")),)),),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        code = "\n".join(native_constraints.plan(distinct))
        self.assertIn("VIA:VIA_A:VIA_B:", code)

        repeated = Constraints(
            csets=(
                CSet(
                    "VIA_LIST",
                    "physical",
                    (ConstraintRule("vias", ("VIA_A", "VIA_B", "VIA_A")),),
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        with self.assertRaises(PlainEDAError) as caught:
            native_constraints.plan(repeated)

        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        self.assertEqual(diagnostic.location, "csets[0].vias")
        self.assertIn("removes repeated identical", diagnostic.message)
        self.assertIn("source is left unchanged", diagnostic.remedy)

    def test_via_list_member_boundaries_survive_source_and_native_readback(self):
        single_member = loads(
            '''
schema = "plaineda/constraints/1"
[[csets]]
name = "VIA_LIST"
family = "physical"
[csets.rules]
vias = ["A:B"]
'''
        )
        second_member_delimiter = loads(
            '''
schema = "plaineda/constraints/1"
[[csets]]
name = "VIA_LIST"
family = "physical"
[csets.rules]
vias = ["A", "B:C"]
'''
        )

        def read_rewrite(document):
            source = Constraints.read(document)
            rewritten = Constraints.read(loads(dumps(source.document())))
            return source, rewritten

        for source_document, expected, bad_index, member in (
            (single_member, ("A:B",), 0, "A:B"),
            (second_member_delimiter, ("A", "B:C"), 1, "B:C"),
        ):
            with self.subTest(expected=expected):
                source, rewritten = read_rewrite(source_document)
                self.assertEqual(source.csets[0].rules[0].value, expected)
                self.assertEqual(rewritten.csets[0].rules[0].value, expected)
                for operation in (
                    lambda rewritten=rewritten: native_constraints.plan(rewritten),
                    lambda rewritten=rewritten: native_constraints.cset_signature(
                        rewritten,
                        Units("mm", 4),
                        layers=("TOP", "BOTTOM"),
                        eligible_layers=("TOP", "BOTTOM"),
                    ),
                ):
                    with self.assertRaises(PlainEDAError) as caught:
                        operation()
                    diagnostic = caught.exception.diagnostic
                    self.assertEqual(diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
                    self.assertEqual(
                        diagnostic.location, f"csets[0].rules.vias[{bad_index}]"
                    )
                    self.assertIn(member, diagnostic.message)
                    self.assertIn("multiple padstack names", diagnostic.message)

        ordered_source, ordered = read_rewrite(
            loads(
                '''
schema = "plaineda/constraints/1"
[[csets]]
name = "VIA_LIST"
family = "physical"
[csets.rules]
vias = ["A", "B"]
'''
            )
        )
        reversed_source, reversed_order = read_rewrite(
            loads(
                '''
schema = "plaineda/constraints/1"
[[csets]]
name = "VIA_LIST"
family = "physical"
[csets.rules]
vias = ["B", "A"]
'''
            )
        )
        self.assertEqual(ordered_source.csets[0].rules[0].value, ("A", "B"))
        self.assertEqual(reversed_source.csets[0].rules[0].value, ("B", "A"))
        self.assertIn("VIA:A:B:", "\n".join(native_constraints.plan(ordered)))
        self.assertIn("VIA:B:A:", "\n".join(native_constraints.plan(reversed_order)))
        ordered_signature = native_constraints.cset_signature(
            ordered,
            Units("mm", 4),
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        reversed_signature = native_constraints.cset_signature(
            reversed_order,
            Units("mm", 4),
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        self.assertNotEqual(ordered_signature, reversed_signature)

        for native_value, expected in (
            ("VIA:A:B:", ("A", "B")),
            ("VIA:B:A:", ("B", "A")),
        ):
            migrated = native_constraints.migrate_footprint_generic_readback_to_cset_v1(
                Constraints(
                    definitions=(
                        Definition(
                            EntityId("constraint:via-readback"),
                            "Physical",
                            "VIA_LIST",
                            (Value("vias", native_value, "TOP"),),
                        ),
                    ),
                ),
                Units("mm", 4),
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            )
            self.assertEqual(migrated.csets[0].rules[0].value, expected)

        empty = Constraints(
            csets=(CSet("EMPTY_VIAS", "physical", (ConstraintRule("vias", ()),)),),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        empty_plan = "\n".join(native_constraints.plan(empty))
        self.assertIn("CONSTRAINT_VIA_CLEAR_FAILED", empty_plan)

    def test_electrical_cset_lock_fails_before_runtime_or_publication(self):
        state = Constraints(
            csets=(CSet("TIMING", "electrical", locked=True),),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        authored = replace(pad_master_sources(), padstacks=(), masters=(), constraints=state)
        with temporary_directory() as directory:
            footprint = authored.write(directory / "sources", directory / "source-state")
            source_file = directory / "sources" / "footprint.sources" / "constraints.toml"
            original_source = source_file.read_bytes()
            destination = directory / "output.dra"
            runtime = Runtime(directory / "unused-cadence-root", "Allegro_Enterprise_PCB_Designe")
            with (
                patch("plaineda.native.allegro.build.Publication") as publication,
                patch.object(Runtime, "run") as runtime_run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                native_build(footprint, destination, directory / "build-state", runtime)

            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
            self.assertEqual(caught.exception.diagnostic.location, "csets[0].locked")
            self.assertIn(
                "Electrical CSet locks are not characterized",
                caught.exception.diagnostic.message,
            )
            publication.assert_not_called()
            runtime_run.assert_not_called()
            self.assertFalse(destination.exists())
            self.assertEqual(source_file.read_bytes(), original_source)

    def test_repeated_via_build_stops_before_publication_or_runtime(self):
        state = Constraints(
            csets=(
                CSet(
                    "VIA_LIST",
                    "physical",
                    (ConstraintRule("vias", ("VIA_A", "VIA_B", "VIA_A")),),
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        authored = replace(pad_master_sources(), padstacks=(), masters=(), constraints=state)
        with temporary_directory() as directory:
            footprint = authored.write(directory / "sources", directory / "source-state")
            source_file = directory / "sources" / "footprint.sources" / "constraints.toml"
            original_source = source_file.read_bytes()
            destination = directory / "output.dra"
            build_state = directory / "build-state"
            runtime = Runtime(directory / "unused-cadence-root", "Allegro_Enterprise_PCB_Designe")
            with (
                patch("plaineda.native.allegro.build.Publication") as publication,
                patch.object(Runtime, "run") as runtime_run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                native_build(footprint, destination, build_state, runtime)

            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
            self.assertEqual(caught.exception.diagnostic.location, "csets[0].vias")
            publication.assert_not_called()
            runtime_run.assert_not_called()
            self.assertFalse(destination.exists())
            self.assertFalse((build_state / "transactions").exists())
            self.assertEqual(source_file.read_bytes(), original_source)

    def test_delimited_via_member_build_preserves_existing_outputs_before_runtime(self):
        state = Constraints(
            csets=(
                CSet("VIA_LIST", "physical", (ConstraintRule("vias", ("A:B",)),)),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        authored = replace(pad_master_sources(), padstacks=(), masters=(), constraints=state)
        with temporary_directory() as directory:
            footprint = authored.write(directory / "sources", directory / "source-state")
            source_file = directory / "sources" / "footprint.sources" / "constraints.toml"
            original_source = source_file.read_bytes()
            destination = directory / "output.dra"
            original_destination = b"previous DRA bytes"
            destination.write_bytes(original_destination)
            build_state = directory / "build-state"
            runtime = Runtime(directory / "unused-cadence-root", "Allegro_Enterprise_PCB_Designe")
            with (
                patch("plaineda.native.allegro.build.Publication") as publication,
                patch.object(Runtime, "run") as runtime_run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                native_build(footprint, destination, build_state, runtime)

            diagnostic = caught.exception.diagnostic
            self.assertEqual(diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
            self.assertEqual(diagnostic.location, "csets[0].rules.vias[0]")
            self.assertIn("A:B", diagnostic.message)
            publication.assert_not_called()
            runtime_run.assert_not_called()
            self.assertEqual(destination.read_bytes(), original_destination)
            self.assertEqual(source_file.read_bytes(), original_source)
            self.assertFalse(build_state.exists())

    def test_electrical_composite_value_is_refused_without_flattening(self):
        root = NativeObject("root", Fields((("ecsets", (Foreign("ecset"),)),)), None)
        cset = NativeObject("ecset", Fields((("name", "TIMING"),)), None)
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, cset),
            (),
            (),
            (
                (
                    "electrical_constraints",
                    (
                        (
                            Foreign("ecset"),
                            "TIMING",
                            None,
                            (("Array_Formula", ("R=1", ("term", "VCORE"))),),
                        ),
                    ),
                ),
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            native_constraints.read(observed, Units("mm", 4))

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_UNCLASSIFIED")
        self.assertEqual(caught.exception.diagnostic.location, "Array_Formula")

    def test_design_owned_generic_cset_assignments_decode_and_build_without_private_owners(self):
        assignments = (
            ("PHYSICAL_CONSTRAINT_SET", "DEFAULT"),
            ("SPACING_CONSTRAINT_SET", "DEFAULT"),
            ("SAME_NET_SPACING_CONSTRAINT_SET", "DEFAULT"),
        )
        root = NativeObject(
            "design-locator",
            Fields((("ecsets", None), ("objType", "design"))),
            assignments,
        )
        observed = Observation("design-locator", ("SYMBOL", "PACKAGE"), (root,), (), ())

        decoded = native_constraints.read(observed, Units("mm", 4))

        self.assertEqual(
            decoded.state.assignments,
            (
                Assignment("design", EntityId("constraint:physical:DEFAULT")),
                Assignment("design", EntityId("constraint:samenet:DEFAULT")),
                Assignment("design", EntityId("constraint:spacing:DEFAULT")),
            ),
        )
        self.assertEqual(
            tuple((item.family, item.name) for item in decoded.state.definitions),
            (("Physical", "DEFAULT"), ("SameNet", "DEFAULT"), ("Spacing", "DEFAULT")),
        )
        program = "\n".join(native_constraints.assignments_plan(decoded.state))
        self.assertEqual(program.count("(axlDBAddProp (list nil)"), 3)
        self.assertNotIn("arrayref pedaEntities", program)

    def test_design_cset_assignment_preserves_other_properties_and_stays_typed(self):
        root = NativeObject(
            "design-locator",
            Fields((("objType", "design"),)),
            (
                ("PHYSICAL_CONSTRAINT_SET", "DEFAULT"),
                ("ECSET_MAPPING_ERROR", "Audit required"),
            ),
        )

        def dictionary(name, data_type, *, read_only=None, use_count=1):
            return (
                "objType",
                "PropDict",
                "readOnly",
                read_only,
                "name",
                name,
                "dataType",
                data_type,
                "objects",
                ("designs", "layouts"),
                "range",
                (None, None),
                "units",
                None,
                "useCount",
                use_count,
                "write",
                None,
            )

        observed = Observation(
            "design-locator",
            ("SYMBOL", "PACKAGE"),
            (root,),
            (),
            (),
            (
                (
                    "property_definitions",
                    (
                        dictionary("PHYSICAL_CONSTRAINT_SET", "NAME", read_only=True),
                        dictionary("ECSET_MAPPING_ERROR", "STRING", read_only=None),
                    ),
                ),
                ("property_visibility", ("PHYSICAL_CONSTRAINT_SET", "ECSET_MAPPING_ERROR")),
            ),
        )

        decoded = property_reader.read(
            observed,
            Units("mm", 4),
            (),
            constraint_owned=((EntityId("design"), "PHYSICAL_CONSTRAINT_SET"),),
        )

        self.assertEqual(
            decoded.classified,
            (
                property_reader.Classification(
                    "design", "PHYSICAL_CONSTRAINT_SET", "constraint-assignment"
                ),
            ),
        )
        self.assertEqual(
            decoded.assignments,
            (property_reader.Assignment("design", "ECSET_MAPPING_ERROR", "Audit required"),),
        )

    def test_cset_assignment_on_non_net_non_design_object_is_rejected(self):
        root = NativeObject("root", Fields((("ecsets", None), ("objType", "design"))), None)
        pin = NativeObject(
            "pin-locator",
            Fields((("objType", "pin"),)),
            (("PHYSICAL_CONSTRAINT_SET", "DEFAULT"),),
        )
        observed = Observation("root", ("SYMBOL", "PACKAGE"), (root, pin), (), ())

        with self.assertRaises(PlainEDAError) as caught:
            native_constraints.read(
                observed,
                Units("mm", 4),
                ((EntityId("pin:1"), "pin-locator"),),
            )

        self.assertEqual(
            caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED"
        )

    def test_empty_electrical_cset_v1_readback_is_typed_and_value_free(self):
        state = Constraints(
            csets=(CSet("TIMING", "electrical"),),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        root = NativeObject("root", Fields((("ecsets", (Foreign("ecset"),)),)), None)
        cset = NativeObject("ecset", Fields((("name", "TIMING"),)), None)
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, cset),
            (),
            (),
            (
                (
                    "electrical_constraints",
                    ((Foreign("ecset"), "TIMING", None, ()),),
                ),
            ),
        )

        native_constraints.verify(state, observed, Units("mm", 4))

        populated = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, cset),
            (),
            (),
            (
                (
                    "electrical_constraints",
                    ((Foreign("ecset"), "TIMING", None, (("Rule", 1),)),),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            native_constraints.verify(state, populated, Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_MISMATCH")

    def test_native_cset_readback_matches_name_and_returns_source_id_alias(self):
        expected_definition = Definition(
            EntityId("constraint:authored-id"), "Electrical", "HIGH", (Value("Rule", 3),)
        )
        actual_definition = Definition(
            EntityId("constraint:HIGH"), "Electrical", "HIGH", (Value("Rule", 3),)
        )
        expected = Constraints((expected_definition,))
        actual = Decoded(Constraints((actual_definition,)), ((actual_definition.id, "cset"),))
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (NativeObject("root", Fields(()), None),),
            (),
            (),
        )

        with patch("plaineda.native.allegro.constraints.read", return_value=actual):
            locators = native_constraints.verify(expected, observed, Units("mm", 4))

        self.assertEqual(locators, ((expected_definition.id, "cset"),))

    def test_cset_ids_are_derived_from_native_name(self):
        root = NativeObject("root", Fields((("ecsets", (Foreign("ecset"),)),)), None)
        cset = NativeObject(
            "ecset",
            Fields((("name", "HIGH/VOLTAGE"),)),
            None,
        )
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, cset),
            (),
            (),
            (("electrical_constraints", ((Foreign("ecset"), "HIGH/VOLTAGE", None, ()),)),),
        )

        decoded = native_constraints.read(observed, Units("mm", 4))

        self.assertEqual(
            decoded.state.definitions,
            (
                Definition(
                    EntityId("constraint:HIGH/VOLTAGE"),
                    "Electrical",
                    "HIGH/VOLTAGE",
                ),
            ),
        )

    def test_legacy_constraint_catalog_ids_are_not_propagated_to_decoded_source(self):
        from plaineda.native.allegro import constraints as constraint_reader

        units = Units("mm", 4)
        defaults = {
            family: constraint_reader.default_values(family, "TOP", units)
            for family in ("Physical", "Spacing")
        }
        modes_by_family = {}
        for (family, name), value in constraint_reader.generic_modes().items():
            modes_by_family.setdefault(family, []).append((name, value))
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (NativeObject("root", Fields(()), None),),
            (),
            (),
            (
                (
                    "generic_constraints",
                    (
                        (
                            "physical",
                            (
                                (
                                    "POWER/CORE",
                                    None,
                                    (("TOP", tuple(defaults["Physical"].items())),),
                                ),
                            ),
                        ),
                        (
                            "spacing",
                            (
                                (
                                    "POWER/CORE",
                                    None,
                                    (("TOP", tuple(defaults["Spacing"].items())),),
                                ),
                            ),
                        ),
                        ("sameNet", ()),
                    ),
                ),
                (
                    "generic_constraint_modes",
                    tuple((family, tuple(rows)) for family, rows in modes_by_family.items()),
                ),
            ),
        )
        definitions, _modes = constraint_reader.read_generic(observed, units)

        self.assertEqual(
            definitions,
            (
                Definition(
                    EntityId("constraint:physical:POWER/CORE"),
                    "Physical",
                    "POWER/CORE",
                ),
                Definition(
                    EntityId("constraint:spacing:POWER/CORE"),
                    "Spacing",
                    "POWER/CORE",
                ),
            ),
        )

    def test_roundtrip_preserves_sparse_zero_false_and_definition_assignment_ownership(self):
        definition = Definition(
            EntityId("constraint:physical"),
            "Physical",
            "PHYSICAL",
            (Value("width_min", D(0)), Value("allow_etch", False)),
        )
        state = Constraints(
            (definition,),
            (Assignment("net:supply", definition.id),),
            (Mode("Electrical", "Maximum_Via_Count", "off"),),
        )
        with temporary_directory() as directory:
            path = directory / "constraints.toml"
            path.write_text(dumps(state.document()), encoding="utf-8")
            self.assertTrue(equal(load(path), state.document()))
            self.assertEqual(Constraints.read(load(path)), state)

    def test_missing_reference_and_duplicate_family_assignment_are_rejected(self):
        first = Definition(EntityId("constraint:a"), "Electrical", "A")
        second = Definition(EntityId("constraint:b"), "Electrical", "B")
        with self.assertRaises(PlainEDAError):
            Constraints((), (Assignment("net:p", first.id),))
        with self.assertRaises(PlainEDAError):
            Constraints(
                (first, second), (Assignment("net:p", first.id), Assignment("net:p", second.id))
            )

    def test_definition_collision_and_duplicate_values_are_rejected(self):
        first = Definition(EntityId("constraint:a"), "Electrical", "A")
        with self.assertRaises(PlainEDAError):
            Constraints((first, first))
        with self.assertRaises(PlainEDAError):
            Constraints(
                (
                    Definition(
                        first.id,
                        "Electrical",
                        "A",
                        (Value("Impedance", D(5)), Value("Impedance", D(10))),
                    ),
                )
            )
