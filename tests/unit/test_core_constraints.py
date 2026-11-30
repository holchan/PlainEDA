"""CSet scope and rule validation use one shared, profile-backed model."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import unittest
from decimal import Decimal as D
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import model as board_model
from plaineda.core.constraints import (
    AnalysisMode,
    ConstraintOwner,
    ConstraintRule,
    ConstraintRuleValue,
    CSet,
    CSetLayerGroup,
    RuleScope,
    RuleType,
    catalog_from_data,
    convert_cset_lengths,
    csets_document,
    csets_from_document,
    normalize_cset,
    normalize_csets,
)
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, loads, sequence, table
from plaineda.core.values import QuantizationPolicy, Units
from plaineda.footprint.constraints import CONSTRAINTS_SCHEMA, Constraints, Mode
from plaineda.native.allegro.constraints import cset_signature as native_cset_signature
from plaineda.native.allegro.constraints import default_values as native_defaults
from plaineda.native.allegro.constraints import plan as native_plan

PROFILE = load(ROOT / "src/plaineda/native/allegro/profiles/constraints-25.1-s010.toml")
from plaineda.core.constraints import cset_catalog
from plaineda.native.allegro.constraint_profile import cset_catalog as native_catalog

CATALOG = cset_catalog()


def source(body: str):
    return loads('schema = "plaineda/constraints/1"\n\n' + body)


class CSetSourceTests(unittest.TestCase):
    def test_shared_constraint_and_mode_types_are_the_domain_types(self):
        self.assertIs(ConstraintRule, ConstraintRuleValue)
        self.assertIs(Mode, AnalysisMode)
        self.assertIs(board_model.ConstraintMode, AnalysisMode)
        self.assertEqual(
            ConstraintRule("width_min", D("0.2")),
            ConstraintRuleValue("width_min", D("0.2")),
        )
        self.assertEqual(AnalysisMode("Physical", "Minimum_Line_Width", "on").value, "on")
        with self.assertRaises(PlainEDAError) as caught:
            AnalysisMode("Physical", "", "on")
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_ANALYSIS_MODE")

    def test_typed_cset_scopes_reject_repeated_rule_slots_before_serialization(self):
        for values in (
            (D("0.20"), D("0.30")),
            (D("0.30"), D("0.20")),
            (D("0.20"), D("0.20")),
        ):
            with self.subTest(scope="common", values=values):
                with self.assertRaises(PlainEDAError) as caught:
                    CSet(
                        "POWER",
                        "physical",
                        tuple(ConstraintRule("width_min", value) for value in values),
                    )
                self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_CONSTRAINT_RULE")

            with self.subTest(scope="layer", values=values):
                with self.assertRaises(PlainEDAError) as caught:
                    CSetLayerGroup(
                        ("TOP",),
                        tuple(ConstraintRule("width_min", value) for value in values),
                    )
                self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_CONSTRAINT_RULE")

    def test_cset_lock_is_typed_optional_and_preserved_by_canonicalization(self):
        default = CSet("POWER", "physical")
        self.assertIs(default.locked, False)
        self.assertIsNone(default.document().get("locked"))

        authored = CSet(
            "POWER",
            "physical",
            (ConstraintRule("width_min", D("0.25")),),
            locked=True,
        )
        self.assertIs(authored.document().get("locked"), True)
        document = source("""
[[csets]]
name = "POWER"
family = "physical"
locked = true
[csets.rules]
width_min = 0.25
""")
        state = Constraints.read(document)
        self.assertEqual(state.csets, (authored,))
        self.assertEqual(Constraints.read(state.document()), state)
        self.assertIs(csets_from_document(document, CATALOG)[0].locked, True)

        (normalized,) = normalize_csets(document, CATALOG)
        self.assertIs(normalized.source.locked, True)
        converted, _ = convert_cset_lengths((authored,), CATALOG, Units("mm", 4), Units("mm", 3))
        self.assertIs(converted[0].locked, True)

        invalid = source("""
[[csets]]
name = "POWER"
family = "physical"
locked = "true"
""")
        with self.assertRaises(PlainEDAError):
            Constraints.read(invalid)
        with self.assertRaises(PlainEDAError) as caught:
            CSet("POWER", "physical", locked=cast(bool, 1))
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_CSET_LOCK")

    def test_generic_locked_cset_plan_and_signature_cover_each_family(self):
        state = Constraints(
            csets=(
                CSet(
                    "POWER",
                    "physical",
                    (ConstraintRule("width_min", D("0.25")),),
                    locked=True,
                ),
                CSet(
                    "CLEARANCE",
                    "spacing",
                    (ConstraintRule("shape_shape", D("0.25")),),
                    locked=True,
                ),
                CSet(
                    "LOCAL",
                    "same_net",
                    (ConstraintRule("shape_shape", D("0.25")),),
                    locked=True,
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        program = native_plan(state, units=Units("mm", 4))
        locks = tuple(line for line in program if "axlCNSCsetLock" in line)
        self.assertEqual(
            locks,
            (
                '(unless (axlCNSCsetLock \'physical "POWER" t) (error "CONSTRAINT_LOCK_FAILED"))',
                '(unless (axlCNSCsetLock \'sameNet "LOCAL" t) (error "CONSTRAINT_LOCK_FAILED"))',
                '(unless (axlCNSCsetLock \'spacing "CLEARANCE" t) '
                '(error "CONSTRAINT_LOCK_FAILED"))',
            ),
        )
        for setter, lock in (
            ("axlCNSSetPhysical", locks[0]),
            ("axlCNSSetSameNet", locks[1]),
            ("axlCNSSetSpacing", locks[2]),
        ):
            setter_index = next(index for index, line in enumerate(program) if setter in line)
            self.assertGreater(program.index(lock), setter_index)

        signature = native_cset_signature(
            state,
            Units("mm", 4),
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        self.assertEqual(len(signature), 3)
        self.assertTrue(all(row[2] is True for row in signature))

    def test_profile_records_typed_owner_routes_and_context_evidence(self):
        physical = native_catalog().find("physical", "width_min")
        vias = native_catalog().find("physical", "vias")
        spacing_line_line = native_catalog().find("spacing", "line_line")
        self.assertEqual(physical.owner, ConstraintOwner.PER_LAYER)
        self.assertEqual(physical.native_name, "width_min")
        self.assertEqual(physical.native_family, "physical")
        self.assertEqual(physical.query_api, "axlCNSGetPhysical")
        self.assertEqual(physical.setter_api, "axlCNSSetPhysical")
        self.assertEqual(
            physical.verified_contexts,
            ("footprint_dra_25.1_s010", "board_brd_25.1_s010"),
        )
        self.assertEqual(physical.unverified_contexts, ())
        self.assertEqual(physical.nullability, "uncharacterized")
        self.assertEqual(physical.side_effects_status, "uncharacterized")
        self.assertEqual(spacing_line_line.scope, RuleScope.PER_LAYER)
        self.assertEqual(spacing_line_line.owner, ConstraintOwner.PER_LAYER)
        self.assertEqual(spacing_line_line.value_type.value, "length")
        self.assertEqual(spacing_line_line.unit, "design")
        self.assertEqual(spacing_line_line.eligible_layers, "conductor")
        self.assertEqual(spacing_line_line.native_name, "line_line")
        self.assertEqual(spacing_line_line.native_family, "spacing")
        self.assertEqual(spacing_line_line.query_api, "axlCNSGetSpacing")
        self.assertEqual(spacing_line_line.setter_api, "axlCNSSetSpacing")
        self.assertEqual(spacing_line_line.api_layer, "layer_argument")
        self.assertEqual(spacing_line_line.profile_default, "Spacing.line_line")
        self.assertEqual(
            spacing_line_line.verified_contexts,
            ("footprint_dra_25.1_s010", "board_brd_25.1_s010"),
        )
        self.assertEqual(spacing_line_line.unverified_contexts, ())
        self.assertEqual(vias.owner, ConstraintOwner.CSET)
        self.assertEqual(vias.api_layer, "TOP")
        self.assertEqual(vias.special_values, ("empty_ordered_list",))
        self.assertEqual(vias.verified_contexts, ("footprint_dra_25.1_s010",))
        self.assertEqual(vias.unverified_contexts, ("board_brd",))
        electrical_max_via_count = native_catalog().find("electrical", "Maximum_Via_Count")
        self.assertEqual(electrical_max_via_count.owner, ConstraintOwner.CSET)
        self.assertEqual(electrical_max_via_count.value_type, RuleType.INTEGER)
        self.assertEqual(electrical_max_via_count.unit, "count")
        self.assertEqual(electrical_max_via_count.query_api, "axlCNSEcsetValueGet")
        self.assertEqual(electrical_max_via_count.setter_api, "axlCNSEcsetValueSet")
        self.assertEqual(electrical_max_via_count.verified_contexts, ("board_brd_25.1_s010",))
        self.assertEqual(len(CATALOG.rules), 207)

    def test_physical_zero_means_unused_rules_are_catalogued_and_written_explicitly(self):
        names = ("dp_neck_gap", "dp_primary_gap", "necklength_max", "width_max")
        for name in names:
            with self.subTest(rule=name):
                spec = native_catalog().find("physical", name)
                self.assertEqual(spec.owner, ConstraintOwner.PER_LAYER)
                self.assertEqual(spec.value_type.value, "length")
                self.assertEqual(spec.native_name, name)
                self.assertEqual(spec.query_api, "axlCNSGetPhysical")
                self.assertEqual(spec.setter_api, "axlCNSSetPhysical")
                self.assertEqual(spec.api_layer, "layer_argument")
                self.assertEqual(spec.profile_default, f"Physical.{name}")
                self.assertEqual(spec.special_values, ("zero_means_unused",))
                self.assertEqual(spec.special_values_status, "characterized")
                self.assertEqual(
                    spec.verified_contexts,
                    ("footprint_dra_25.1_s010", "board_brd_25.1_s010"),
                )
                self.assertEqual(spec.unverified_contexts, ())

        document = source(
            """
[[csets]]
name = "DEFAULT"
family = "physical"
[csets.rules]
width_max = 0.4
dp_neck_gap = 0.4
dp_primary_gap = 0.4
necklength_max = 0.4

[[csets]]
name = "NO_LIMIT"
family = "physical"
[csets.rules]
width_max = 0
dp_neck_gap = 0
dp_primary_gap = 0
necklength_max = 0
"""
        )
        state = Constraints.read(document)
        no_limit = next(item for item in state.csets if item.name == "NO_LIMIT")
        self.assertEqual(tuple(rule.name for rule in no_limit.rules), names)
        self.assertTrue(all(rule.value == 0 for rule in no_limit.rules))
        self.assertEqual(Constraints.read(state.document()), state)

        (normalized,) = normalize_csets(
            source(
                """
[[csets]]
name = "NO_LIMIT"
family = "physical"
[csets.rules]
width_max = 0
dp_neck_gap = 0
dp_primary_gap = 0
necklength_max = 0
"""
            ),
            CATALOG,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        self.assertEqual(
            tuple((rule.name, rule.value) for rule in normalized.values_for("TOP")),
            tuple((name, 0) for name in names),
        )
        converted, losses = convert_cset_lengths(
            (no_limit,), CATALOG, Units("mm", 4), Units("mm", 3)
        )
        self.assertTrue(
            all(loss.difference_mm == 0 and loss.quantization_rounding is None for loss in losses)
        )
        self.assertTrue(all(rule.value == 0 for rule in converted[0].rules))

        program = native_plan(state, units=Units("mm", 4))
        zero_setters = tuple(
            line for line in program if "axlCNSSetPhysical" in line and '"NO_LIMIT"' in line
        )
        self.assertEqual(len(zero_setters), 8)
        for layer in ("TOP", "BOTTOM"):
            for name in names:
                with self.subTest(layer=layer, rule=name):
                    matching = tuple(
                        line for line in zero_setters if f'"NO_LIMIT" "{layer}" \'{name} ' in line
                    )
                    self.assertEqual(len(matching), 1)
                    value = matching[0].split(f"'{name} ", 1)[1].split(" (error", 1)[0]
                    self.assertEqual(D(value.rstrip(")")), D("0"))

    def test_global_bbvia_gap_scope_is_not_the_top_query_argument(self):
        rule = native_catalog().find("spacing", "bbvia_gap")
        self.assertEqual(rule.scope, RuleScope.GLOBAL_CSET)
        self.assertEqual(rule.owner, ConstraintOwner.CSET)
        self.assertEqual(rule.query_api, "axlCNSGetSpacing")
        self.assertEqual(rule.setter_api, "axlCNSSetSpacing")
        self.assertEqual(rule.api_layer, "TOP")

        document = source(
            """
[[csets]]
name = "SIGNAL"
family = "spacing"
[csets.rules]
bbvia_gap = 0.2
"""
        )
        (normalized,) = normalize_csets(
            document,
            CATALOG,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        self.assertEqual(normalized.global_rules, (ConstraintRule("bbvia_gap", D("0.2")),))
        self.assertEqual(normalized.common_rules, ())
        self.assertEqual(normalized.layer_rules, ())

        csets = csets_from_document(document, CATALOG)
        constraints = Constraints(csets=csets, source_schema=CONSTRAINTS_SCHEMA)
        setters = [
            line
            for line in native_plan(constraints, units=Units("mm", 4))
            if "axlCNSSetSpacing" in line
        ]
        self.assertEqual(len(setters), 1)
        self.assertIn('"SIGNAL" "TOP" \'bbvia_gap 0.2', setters[0])

        top_layer_rule = source(
            """
[[csets]]
name = "SIGNAL"
family = "spacing"
[[csets.layers]]
names = ["TOP"]
bbvia_gap = 0.2
"""
        )
        with self.assertRaises(PlainEDAError) as caught:
            csets_from_document(top_layer_rule, CATALOG)
        self.assertEqual(caught.exception.diagnostic.code, "GLOBAL_RULE_IN_LAYER_SCOPE")
        self.assertEqual(caught.exception.diagnostic.location, "csets[0].layers[0].bbvia_gap")

    def test_spacing_line_line_is_a_per_layer_rule_with_its_profile_default(self):
        rule = native_catalog().find("spacing", "line_line")
        self.assertEqual(rule.owner, ConstraintOwner.PER_LAYER)
        self.assertEqual(rule.scope, RuleScope.PER_LAYER)
        self.assertEqual(rule.value_type.value, "length")
        self.assertEqual(rule.unit, "design")
        self.assertEqual(rule.eligible_layers, "conductor")
        self.assertEqual(rule.profile_default, "Spacing.line_line")
        for layer in ("TOP", "BOTTOM"):
            self.assertEqual(
                native_defaults("Spacing", layer, Units("mm", 4))["line_line"], D("0.1270")
            )

        common_source = source(
            """
[[csets]]
name = "SIGNAL"
family = "spacing"
[csets.rules]
line_line = 0.2
"""
        )
        (normalized,) = normalize_csets(
            common_source,
            CATALOG,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        self.assertEqual(normalized.global_rules, ())
        self.assertEqual(normalized.common_rules, (ConstraintRule("line_line", D("0.2")),))
        self.assertEqual(normalized.values_for("TOP"), (ConstraintRule("line_line", D("0.2")),))
        self.assertEqual(normalized.values_for("BOTTOM"), (ConstraintRule("line_line", D("0.2")),))
        common_constraints = Constraints(
            csets=csets_from_document(common_source, CATALOG),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        setters = [
            line
            for line in native_plan(common_constraints, units=Units("mm", 4))
            if "axlCNSSetSpacing" in line
        ]
        self.assertEqual(len(setters), 2)
        self.assertIn('"SIGNAL" "TOP" \'line_line 0.2', setters[0])
        self.assertIn('"SIGNAL" "BOTTOM" \'line_line 0.2', setters[1])

        top_only_source = source(
            """
[[csets]]
name = "SIGNAL"
family = "spacing"
[[csets.layers]]
names = ["TOP"]
line_line = 0.2
"""
        )
        (top_only,) = normalize_csets(
            top_only_source,
            CATALOG,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        self.assertEqual(top_only.values_for("TOP"), (ConstraintRule("line_line", D("0.2")),))
        self.assertEqual(top_only.values_for("BOTTOM"), ())

    def test_named_generic_csets_are_created_before_authored_default_mutations(self):
        cases = (
            ("physical", "width_min", "PHYSICAL_SNAPSHOT"),
            ("spacing", "line_line", "SPACING_SNAPSHOT"),
            ("same_net", "shape_shape", "SAMENET_SNAPSHOT"),
        )
        for family, rule, snapshot_name in cases:
            with self.subTest(family=family):
                state = Constraints(
                    csets=(
                        CSet("DEFAULT", family, (ConstraintRule(rule, D("0.4")),)),
                        CSet(snapshot_name, family),
                    ),
                    source_schema=CONSTRAINTS_SCHEMA,
                )
                plan = native_plan(state, units=Units("mm", 4))
                create_positions = [
                    index for index, line in enumerate(plan) if "axlCNSCreate" in line
                ]
                default_write_positions = [
                    index
                    for index, line in enumerate(plan)
                    if "axlCNSSet" in line and '"DEFAULT"' in line
                ]

                self.assertEqual(len(create_positions), 1)
                self.assertTrue(default_write_positions)
                self.assertLess(max(create_positions), min(default_write_positions))

    def test_legacy_rule_catalog_remains_readable_without_native_route_metadata(self):
        legacy = loads(
            'schema = "plaineda/constraint-rule-catalog/1"\n'
            'profile = "legacy"\n\n'
            "[[rules]]\n"
            'family = "physical"\n'
            'name = "width_min"\n'
            'scope = "per_layer"\n'
            'type = "length"\n'
            'unit = "design"\n'
            'evidence = "LEGACY_PROFILE"\n'
        )
        (rule,) = catalog_from_data(legacy).rules
        self.assertEqual(rule.owner, ConstraintOwner.PER_LAYER)
        self.assertFalse(hasattr(rule, "query_api"))

    def test_native_slice_rejects_off_grid_lengths_and_unmodeled_electrical_family(self):
        off_grid = Constraints(
            csets=(
                CSet(
                    "POWER",
                    "physical",
                    (ConstraintRule("width_min", D("0.20001")),),
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        with self.assertRaises(PlainEDAError) as caught:
            native_plan(off_grid, units=Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "VALUE_OFF_GRID")

        electrical = Constraints(
            csets=(CSet("TIMING", "electrical"),),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        plan = native_plan(electrical)
        self.assertEqual(
            tuple(line for line in plan if "axlCNSEcsetCreate" in line),
            ('(setq pedaConstraint (axlCNSEcsetCreate "TIMING"))',),
        )
        self.assertFalse(any("axlCNSEcsetValueSet" in line for line in plan))
        self.assertFalse(any("DEFAULT" in line for line in plan))

        unsupported = (
            CSet("TIMING", "electrical", (ConstraintRule("Rule", D(1)),)),
            CSet(
                "TIMING",
                "electrical",
                layers=(CSetLayerGroup(("TOP",), (ConstraintRule("Rule", D(1)),)),),
            ),
        )
        for cset in unsupported:
            with self.subTest(cset=cset):
                populated = Constraints(csets=(cset,), source_schema=CONSTRAINTS_SCHEMA)
                with self.assertRaises(PlainEDAError) as caught:
                    native_plan(populated)
                self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")

    def test_rule_from_another_family_fails_before_native_planning(self):
        wrong_family = Constraints(
            csets=(CSet("SIGNAL", "spacing", (ConstraintRule("width_min", D("0.20")),)),),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        with self.assertRaises(PlainEDAError) as caught:
            native_plan(wrong_family, units=Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_RULE_FAMILY")
        self.assertEqual(caught.exception.diagnostic.location, "csets.spacing.rules.width_min")

        unknown_rule = source(
            """
[[csets]]
name = "SIGNAL"
family = "spacing"
[csets.rules]
not_in_profile = 0.20
"""
        )
        with self.assertRaises(PlainEDAError) as caught:
            csets_from_document(unknown_rule, CATALOG)
        self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_CONSTRAINT_RULE")

    def test_profile_value_types_and_owners_are_enforced_without_cadence(self):
        typed_catalog = catalog_from_data(
            loads(
                'schema = "plaineda/constraint-rule-catalog/1"\n'
                'profile = "typed-values"\n'
                "[[rules]]\n"
                'family = "physical"\n'
                'name = "allow_ts"\n'
                'scope = "global_cset"\n'
                'type = "boolean"\n'
                'unit = "none"\n'
                'evidence = "synthetic type-validation fixture"\n'
                "[[rules]]\n"
                'family = "physical"\n'
                'name = "padconnect"\n'
                'scope = "global_cset"\n'
                'type = "enum"\n'
                'unit = "none"\n'
                'evidence = "synthetic type-validation fixture"\n'
                'choices = ["ALL_ALLOWED", "NO_ALLOWED"]\n'
                "[[rules]]\n"
                'family = "physical"\n'
                'name = "vias"\n'
                'scope = "global_cset"\n'
                'type = "ordered_padstack_list"\n'
                'unit = "none"\n'
                'evidence = "synthetic type-validation fixture"\n'
                "[[rules]]\n"
                'family = "physical"\n'
                'name = "width_min"\n'
                'scope = "per_layer"\n'
                'type = "length"\n'
                'unit = "design"\n'
                'evidence = "synthetic type-validation fixture"\n'
                'eligible_layers = "conductor"\n'
            )
        )
        self.assertEqual(typed_catalog.find("physical", "allow_ts").owner, ConstraintOwner.CSET)
        self.assertEqual(typed_catalog.find("physical", "padconnect").owner, ConstraintOwner.CSET)
        self.assertEqual(typed_catalog.find("physical", "vias").owner, ConstraintOwner.CSET)
        self.assertEqual(
            typed_catalog.find("physical", "width_min").owner, ConstraintOwner.PER_LAYER
        )

        valid = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
allow_ts = true
padconnect = "ALL_ALLOWED"
vias = ["VIA_A", "VIA_B"]
width_min = 0.20
[[csets.layers]]
names = ["TOP"]
width_min = 0.25
"""
        )
        (expanded,) = normalize_csets(
            valid,
            typed_catalog,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        self.assertEqual(
            expanded.global_rules,
            (
                ConstraintRule("allow_ts", True),
                ConstraintRule("padconnect", "ALL_ALLOWED"),
                ConstraintRule("vias", ("VIA_A", "VIA_B")),
            ),
        )
        self.assertEqual(expanded.common_rules, (ConstraintRule("width_min", D("0.20")),))
        self.assertEqual(expanded.values_for("TOP"), (ConstraintRule("width_min", D("0.25")),))
        self.assertEqual(expanded.values_for("BOTTOM"), (ConstraintRule("width_min", D("0.20")),))

        invalid_documents = (
            ('allow_ts = "true"', "INVALID_RULE_TYPE"),
            ('padconnect = "UNPROFILED"', "INVALID_RULE_TYPE"),
            ('vias = ["", "VIA_A"]', "INVALID_RULE_TYPE"),
            ("width_min = true", "INVALID_RULE_TYPE"),
        )
        for assignment, code in invalid_documents:
            document = source(
                f"""
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
{assignment}
"""
            )
            with self.subTest(assignment=assignment), self.assertRaises(PlainEDAError) as caught:
                csets_from_document(document, typed_catalog)
            self.assertEqual(caught.exception.diagnostic.code, code)

        global_rule_in_layer = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[[csets.layers]]
names = ["TOP"]
allow_ts = true
"""
        )
        with self.assertRaises(PlainEDAError) as caught:
            csets_from_document(global_rule_in_layer, typed_catalog)
        self.assertEqual(caught.exception.diagnostic.code, "GLOBAL_RULE_IN_LAYER_SCOPE")

    def test_cset_names_are_unique_case_insensitively_per_family(self):
        duplicates = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[[csets]]
name = "power"
family = "physical"
"""
        )
        with self.assertRaises(PlainEDAError) as caught:
            csets_from_document(duplicates, CATALOG)
        self.assertEqual(caught.exception.diagnostic.code, "CSET_KEY_CONFLICT")

        shared_name = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[[csets]]
name = "POWER"
family = "spacing"
"""
        )
        result = csets_from_document(shared_name, CATALOG)
        self.assertEqual(
            tuple((item.family, item.name) for item in result),
            (("physical", "POWER"), ("spacing", "POWER")),
        )

    def test_common_rules_are_open_layer_scope_and_groups_are_closed(self):
        document = source(
            """
[[csets]]
name = "POWER"
family = "physical"

[csets.rules]
width_min = 0.20
vias = ["V18R8-BGA", "V20R10-BGA"]

[[csets.layers]]
names = ["TOP", "BOTTOM"]
width_min = 0.25

[[csets.layers]]
names = ["INNER1", "INNER2"]
neckwidth_min = 0.12
"""
        )
        layers = ("TOP", "INNER1", "INNER2", "BOTTOM")
        stackup_layers = (*layers, "DIELECTRIC")
        (cset,) = csets_from_document(
            document, CATALOG, layers=stackup_layers, eligible_layers=layers
        )
        expanded = normalize_cset(
            cset,
            CATALOG,
            layers=stackup_layers,
            eligible_layers=set(layers),
            layer_order={name: index for index, name in enumerate(stackup_layers)},
        )
        self.assertEqual(expanded.values_for("TOP"), (ConstraintRule("width_min", D("0.25")),))
        self.assertEqual(
            expanded.values_for("INNER1"),
            (ConstraintRule("neckwidth_min", D("0.12")), ConstraintRule("width_min", D("0.20"))),
        )
        self.assertEqual(expanded.values_for("BOTTOM"), (ConstraintRule("width_min", D("0.25")),))
        self.assertEqual(expanded.values_for("DIELECTRIC"), ())
        self.assertEqual(
            expanded.global_rules, (ConstraintRule("vias", ("V18R8-BGA", "V20R10-BGA")),)
        )

        expanded_stackup = (*layers, "INNER3", "DIELECTRIC")
        future = normalize_cset(
            cset,
            CATALOG,
            layers=expanded_stackup,
            eligible_layers=set((*layers, "INNER3")),
            layer_order={name: index for index, name in enumerate(expanded_stackup)},
        )
        self.assertEqual(future.values_for("INNER3"), (ConstraintRule("width_min", D("0.20")),))

    def test_common_per_layer_rule_applies_to_every_current_eligible_layer(self):
        document = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
width_min = 0.20
"""
        )
        layers = ("TOP", "INNER1", "BOTTOM")
        (normalized,) = normalize_csets(
            document,
            CATALOG,
            layers=layers,
            eligible_layers=layers,
        )
        common_rule = (ConstraintRule("width_min", D("0.20")),)

        self.assertEqual(normalized.common_rules, common_rule)
        self.assertEqual(
            tuple(normalized.values_for(layer) for layer in layers),
            (common_rule, common_rule, common_rule),
        )

    def test_distinct_layer_group_conflict_reports_both_values_and_origins(self):
        cset = CSet(
            "POWER",
            "physical",
            layers=(
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.25")),)),
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.30")),)),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            normalize_cset(
                cset,
                CATALOG,
                layers=("TOP", "BOTTOM"),
                eligible_layers={"TOP", "BOTTOM"},
                layer_order={"TOP": 0, "BOTTOM": 1},
            )
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic.code, "CONSTRAINT_LAYER_CONFLICT")
        self.assertIn("layers[0].width_min", diagnostic.message)
        self.assertIn("layers[1].width_min", diagnostic.message)
        self.assertIn("0.25", diagnostic.message)
        self.assertIn("0.30", diagnostic.message)

    def test_cset_group_order_does_not_change_normalized_source(self):
        top_first = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[[csets.layers]]
names = ["TOP"]
width_min = 0.25
[[csets.layers]]
names = ["BOTTOM"]
neckwidth_min = 0.12
"""
        )
        bottom_first = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[[csets.layers]]
names = ["BOTTOM"]
neckwidth_min = 0.12
[[csets.layers]]
names = ["TOP"]
width_min = 0.25
"""
        )
        kwargs = {"layers": ("TOP", "BOTTOM"), "eligible_layers": ("TOP", "BOTTOM")}
        self.assertEqual(
            csets_from_document(top_first, CATALOG, **kwargs),
            csets_from_document(bottom_first, CATALOG, **kwargs),
        )

    def test_unknown_layer_diagnostic_identifies_its_source_path(self):
        missing = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[[csets.layers]]
names = ["MISSING"]
width_min = 0.20
"""
        )
        with self.assertRaises(PlainEDAError) as caught:
            csets_from_document(missing, CATALOG, layers=("TOP", "BOTTOM"))
        self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_LAYER")
        self.assertEqual(caught.exception.diagnostic.location, "csets[0].layers[0].names")

    def test_layer_group_conflict_is_order_independent_even_for_equal_values(self):
        cset = CSet(
            "POWER",
            "physical",
            layers=(
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.25")),)),
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.25")),)),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            normalize_cset(
                cset,
                CATALOG,
                layers=("TOP", "BOTTOM"),
                eligible_layers={"TOP", "BOTTOM"},
                layer_order={"TOP": 0, "BOTTOM": 1},
            )
        self.assertEqual(caught.exception.diagnostic.code, "CONSTRAINT_LAYER_CONFLICT")
        self.assertIn("layers[0].width_min", caught.exception.diagnostic.message)
        self.assertIn("layers[1].width_min", caught.exception.diagnostic.message)

    def test_different_rules_can_share_a_layer_without_conflict(self):
        cset = CSet(
            "POWER",
            "physical",
            layers=(
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.25")),)),
                CSetLayerGroup(("TOP",), (ConstraintRule("neckwidth_min", D("0.12")),)),
            ),
        )
        expanded = normalize_cset(
            cset,
            CATALOG,
            layers=("TOP", "BOTTOM"),
            eligible_layers={"TOP", "BOTTOM"},
            layer_order={"TOP": 0, "BOTTOM": 1},
        )
        self.assertEqual(
            expanded.values_for("TOP"),
            (ConstraintRule("neckwidth_min", D("0.12")), ConstraintRule("width_min", D("0.25"))),
        )

    def test_global_unknown_type_and_ineligible_layer_rules_fail_closed(self):
        cases = (
            (
                source("""
[[csets]]
name = "POWER"
family = "physical"
[[csets.layers]]
names = ["TOP"]
vias = ["A"]
"""),
                "GLOBAL_RULE_IN_LAYER_SCOPE",
            ),
            (
                source("""
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
unknown_rule = 1
"""),
                "UNKNOWN_CONSTRAINT_RULE",
            ),
            (
                source("""
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
width_min = "0.20"
"""),
                "INVALID_RULE_TYPE",
            ),
            (
                source("""
[[csets]]
name = "POWER"
family = "physical"
[[csets.layers]]
names = ["MISSING"]
width_min = 0.2
"""),
                "UNKNOWN_LAYER",
            ),
            (
                source("""
[[csets]]
name = "POWER"
family = "physical"
[[csets.layers]]
names = ["DIELECTRIC"]
width_min = 0.2
"""),
                "INVALID_LAYER_SCOPE",
            ),
        )
        for document, code in cases:
            with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                csets_from_document(
                    document,
                    CATALOG,
                    layers=("TOP", "DIELECTRIC"),
                    eligible_layers=("TOP",),
                )
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_canonical_source_roundtrip_retains_rule_and_scope_meaning(self):
        authored = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
width_min = 0.20
[[csets.layers]]
names = ["TOP"]
width_min = 0.25
"""
        )
        (cset,) = csets_from_document(authored, CATALOG)
        written = csets_document((cset,))
        (again,) = csets_from_document(written, CATALOG)
        self.assertEqual(cset, again)
        encoded = loads(dumps(written))
        self.assertEqual(table(sequence(encoded.require("csets"))[0]), cset.document())

    def test_open_common_scope_survives_canonical_roundtrip_and_stackup_growth(self):
        authored = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
width_min = 0.20
[[csets.layers]]
names = ["TOP"]
width_min = 0.25
"""
        )
        three_layers = ("TOP", "INNER1", "BOTTOM")
        four_layers = ("TOP", "INNER1", "INNER2", "BOTTOM")

        (three_layer_cset,) = csets_from_document(
            authored,
            CATALOG,
            layers=three_layers,
            eligible_layers=three_layers,
        )
        reserialized_three = csets_document((three_layer_cset,))
        (reparsed_three,) = csets_from_document(
            reserialized_three,
            CATALOG,
            layers=three_layers,
            eligible_layers=three_layers,
        )
        expanded = normalize_cset(
            reparsed_three,
            CATALOG,
            layers=four_layers,
            eligible_layers=set(four_layers),
            layer_order={name: index for index, name in enumerate(four_layers)},
        )
        common = (ConstraintRule("width_min", D("0.20")),)
        top_override = (ConstraintRule("width_min", D("0.25")),)
        self.assertEqual(expanded.values_for("TOP"), top_override)
        self.assertEqual(expanded.values_for("INNER1"), common)
        self.assertEqual(expanded.values_for("INNER2"), common)
        self.assertEqual(expanded.values_for("BOTTOM"), common)

        (four_layer_cset,) = csets_from_document(
            authored,
            CATALOG,
            layers=four_layers,
            eligible_layers=four_layers,
        )
        reserialized_four = csets_document((four_layer_cset,))
        (reparsed_four,) = csets_from_document(
            reserialized_four,
            CATALOG,
            layers=four_layers,
            eligible_layers=four_layers,
        )
        expanded_four = normalize_cset(
            reparsed_four,
            CATALOG,
            layers=four_layers,
            eligible_layers=set(four_layers),
            layer_order={name: index for index, name in enumerate(four_layers)},
        )
        self.assertEqual(expanded_four.values_for("TOP"), top_override)
        self.assertEqual(expanded_four.values_for("INNER2"), common)

    def test_canonical_writer_emits_csets_schema_without_legacy_sets(self):
        authored = source(
            """
[[csets]]
name = "POWER"
family = "physical"
[csets.rules]
width_min = 0.20
"""
        )
        (cset,) = csets_from_document(authored, CATALOG)
        emitted = csets_document((cset,))
        self.assertEqual(emitted.get("schema"), CONSTRAINTS_SCHEMA)
        self.assertEqual(sequence(emitted.require("csets")), (cset.document(),))
        self.assertIsNone(emitted.get("sets"))

        state = Constraints(csets=(cset,), source_schema=CONSTRAINTS_SCHEMA)
        self.assertEqual(state.document(), emitted)

    def test_cset_unit_conversion_touches_only_typed_lengths_and_reports_losses(self):
        source_cset = CSet(
            "POWER",
            "physical",
            (
                ConstraintRule("width_min", D("1.115")),
                ConstraintRule("vias", ("V18R8-BGA",)),
            ),
            (CSetLayerGroup(("TOP",), (ConstraintRule("neckwidth_min", D("1.0")),)),),
        )
        converted, reports = convert_cset_lengths(
            (source_cset,),
            CATALOG,
            Units("mil", 3),
            Units("mm", 4),
            policies={
                ("physical", "POWER", "common", "width_min"): QuantizationPolicy(
                    "ROUND_HALF_UP", "native-reopen:cset.width_min.mm4"
                )
            },
        )
        (result,) = converted
        self.assertEqual(
            result.rules,
            (
                ConstraintRule("vias", ("V18R8-BGA",)),
                ConstraintRule("width_min", D("0.0283")),
            ),
        )
        self.assertEqual(result.layers[0].rules, (ConstraintRule("neckwidth_min", D("0.0254")),))
        self.assertEqual(len(reports), 2)
        self.assertEqual(reports[0].difference_mm, D("0.000021"))
        self.assertEqual(reports[0].quantization_evidence, "native-reopen:cset.width_min.mm4")
        self.assertEqual(reports[1].difference_mm, D("0"))

    def test_cset_unit_conversion_refuses_uncharacterized_layer_rule_loss(self):
        source_cset = CSet(
            "POWER",
            "physical",
            layers=(CSetLayerGroup(("TOP",), (ConstraintRule("neckwidth_min", D("1.115")),)),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_cset_lengths((source_cset,), CATALOG, Units("mil", 3), Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertIn("layers[0].neckwidth_min", caught.exception.diagnostic.location)

    def test_cset_quantization_policy_does_not_leak_to_another_owner(self):
        first = CSet("POWER", "physical", (ConstraintRule("width_min", D("1.115")),))
        second = CSet("SIGNAL", "physical", (ConstraintRule("width_min", D("1.115")),))
        with self.assertRaises(PlainEDAError) as caught:
            convert_cset_lengths(
                (first, second),
                CATALOG,
                Units("mil", 3),
                Units("mm", 4),
                policies={
                    ("physical", "POWER", "common", "width_min"): QuantizationPolicy(
                        "ROUND_HALF_UP", "native-reopen:cset.POWER.width_min.mm4"
                    )
                },
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertIn("cset[physical:SIGNAL]", caught.exception.diagnostic.location)

    def test_cset_unit_conversion_rejects_a_stale_owner_rule_policy(self):
        source_cset = CSet("POWER", "physical", (ConstraintRule("width_min", D("1.0")),))
        with self.assertRaises(PlainEDAError) as caught:
            convert_cset_lengths(
                (source_cset,),
                CATALOG,
                Units("mil", 3),
                Units("mm", 4),
                policies={
                    ("physical", "POWER", "common", "width_mim"): QuantizationPolicy(
                        "ROUND_HALF_UP", "fixture:stale-cset-policy"
                    )
                },
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")


if __name__ == "__main__":
    unittest.main()


def test_source_operations_without_native_profile_in_fresh_process():
    script = r"""
import io
import json
from contextlib import redirect_stdout
from decimal import Decimal as D
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd() / "src"))
attempts = []
original_open = io.open
def guarded_open(file, *args, **kwargs):
    if str(file).endswith("constraints-25.1-s010.toml"):
        attempts.append(str(file))
        raise FileNotFoundError(str(file))
    return original_open(file, *args, **kwargs)
io.open = guarded_open
from plaineda.board import source, validation
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.constraints import cset_catalog, normalize_csets
from plaineda.core.document import dumps, load, loads
from plaineda.core.values import Units
from plaineda.footprint.constraints import Constraints
from plaineda.core.diagnostics import PlainEDAError
board = source.load(Path("docs/examples/board/generic-csets/board.toml")).value
validation.validate(board)
net, = board.logical.nets
assert net.name == "VCORE" and net.csets.physical == "POWER"
assert net.classes.physical == "POWER_RAILS"
net_class, = board.constraints.net_classes
assert net_class.name == "POWER_RAILS" and net_class.cset == "CLASS_POWER"
def widths(board):
    return {c.name: c.rules[0].value for c in board.constraints.csets if c.family == "physical"}
assert widths(board) == {"POWER": D("0.20"), "CLASS_POWER": D("0.30")}
converted = convert_board_units(board, Units("um", 4), source_only=True).board
assert widths(converted) == {"POWER": D("200"), "CLASS_POWER": D("300")}
layers = ("TOP", "INNER1", "INNER2", "BOTTOM")
path = Path("docs/examples/footprint/sections/csets-v1.toml")
state = Constraints.read(load(path), layers=layers)
again = Constraints.read(loads(dumps(state.document())), layers=layers)
assert state == again
power, = normalize_csets(again.document(), cset_catalog(), layers=layers)
assert dict((r.name, r.value) for r in power.global_rules)["vias"] == ("V18R8-BGA", "V20R10-BGA")
assert dict((r.name, r.value) for r in power.values_for("TOP"))["width_min"] == D("0.25")
assert dict((r.name, r.value) for r in power.values_for("INNER1"))["width_min"] == D("0.20")
try:
    cset_catalog().find("spacing", "width_min")
except PlainEDAError as exc:
    assert exc.diagnostic.code == "INVALID_RULE_FAMILY"
    assert exc.diagnostic.location == "csets.spacing.rules.width_min"
else:
    raise AssertionError("wrong family accepted")
assert attempts == [], attempts
from plaineda.cli import main
output = io.StringIO()
with redirect_stdout(output):
    result = main(["--json", "inspect", "docs/examples/board/generic-csets/board.toml"])
assert result == 0, output.getvalue()
result = json.loads(output.getvalue())
assert "NATIVE_CONSTRAINT_PROFILE_UNAVAILABLE" in output.getvalue(), result
assert '"width_min"' in output.getvalue()
assert attempts, "inspection did not check native planning"
"""
    completed = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_adapter_mapping_keys_and_family_specific_board_routes():
    from unittest.mock import patch

    from plaineda.board.source import load as load_board
    from plaineda.native.allegro import constraint_profile
    from plaineda.native.allegro.board.constraints import plan
    from plaineda.native.allegro.board.port import preflight

    board = load_board(ROOT / "docs/examples/board/generic-csets/board.toml").value
    preflight(board)
    code = "\n".join(plan(board))
    for layer in ("TOP", "BOTTOM"):
        assert f'axlCNSSetPhysical "POWER" "{layer}" \'width_min 0.2' in code
        assert f'axlCNSSetPhysical "CLASS_POWER" "{layer}" \'width_min 0.3' in code
        assert f'axlCNSSetSameNet "LOCAL" "{layer}" \'shape_shape 0.2' in code
        assert f'axlCNSSetSpacing "CLEARANCE" "{layer}" \'shape_shape 0.3' in code
    rows = sequence(PROFILE.require("rules"))
    for bad_rows in (
        (rows[0], rows[0]),
        (table(rows[0]).with_field("name", "unknown"),),
        (table(rows[0]).with_field("setter_typo", "axlCNSSetPhysical"),),
    ):
        with unittest.TestCase().assertRaises(PlainEDAError) as caught:
            constraint_profile.catalog_from_data(PROFILE.with_field("rules", bad_rows))
        assert caught.exception.diagnostic.code == "INVALID_CONSTRAINT_PROFILE"
    missing = constraint_profile.catalog_from_data(
        PROFILE.with_field(
            "rules",
            tuple(
                row
                for row in rows
                if not (
                    table(row).get("family") == "same_net"
                    and table(row).get("name") == "shape_shape"
                )
            ),
        )
    )
    with (
        patch("plaineda.native.allegro.board.constraints.cset_catalog", return_value=missing),
        unittest.TestCase().assertRaises(PlainEDAError) as caught,
    ):
        plan(board)
    assert caught.exception.diagnostic.code == "NATIVE_CONSTRAINT_RULE_UNMAPPED"
