"""Sparse authored Electrical constraints retain values, mode presence and locks."""

import os
import sys
import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.document import dumps
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.constraints import CONSTRAINTS_SCHEMA, Constraints, Definition, Mode, Value
from plaineda.footprint.unit_conversion import convert_sources_units
from plaineda.native.allegro import constraints as native_constraints
from plaineda.native.allegro import metadata
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import Observation, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.csets import cset_conversion_loss_fixture, shared_cset_transport_fixture
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeConstraintsTests(unittest.TestCase):
    def test_quantized_cset_families_reopen_from_converted_footprint(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Quantized CSet unit conversion evidence: {root}", flush=True)
        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        state = Constraints(
            csets=cset_conversion_loss_fixture(), source_schema=CONSTRAINTS_SCHEMA
        )
        authored = replace(sources(authored_units), padstacks=(), masters=(), constraints=state)
        policy = QuantizationPolicy(
            "ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even"
        )
        converted = convert_sources_units(
            authored,
            target_units,
            policies={
                ("cset[physical:PHYSICAL_UNIT]", "rules.width_min"): policy,
                ("cset[spacing:SPACING_UNIT]", "rules.line_line"): policy,
                ("cset[same_net:SAMENET_UNIT]", "rules.shape_shape"): policy,
            },
        )
        runtime = Runtime.discover(timeout=120)
        authored.write(root / "authored/sources", root / "authored-state")
        package = converted.sources.write(root / "converted/sources", root / "converted-state")
        (root / "conversion-report.toml").write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )

        output = root / "converted.dra"
        self.assertFalse(output.exists())
        result = build(package, output, root / "native-state", runtime)
        observed = observe(result.output, root / "independent-observation", runtime)

        with (root / "converted/sources/footprint.sources/design.toml").open("rb") as stream:
            source_design = tomllib.load(stream)
        native_design = dict(observed.parameters)["paramDesign"]
        self.assertEqual(
            (source_design["units"], source_design["accuracy"]),
            (target_units.name, target_units.accuracy),
        )
        self.assertEqual(
            native_design.get("units"),
            {"mil": "mils", "mm": "millimeters", "in": "inches", "um": "microns"}[
                source_design["units"]
            ],
        )
        self.assertEqual(native_design.get("accuracy"), source_design["accuracy"])

        native_constraints.verify(
            converted.sources.constraints,
            observed,
            target_units,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        decoded = native_constraints.read(observed, target_units)
        native_csets = {
            (item.family.casefold(), item.name): item
            for item in decoded.state.definitions
            if item.family in {"Physical", "Spacing", "SameNet"}
        }
        expected = {
            ("physical", "PHYSICAL_UNIT"): ("width_min", D("0.20")),
            ("spacing", "SPACING_UNIT"): ("line_line", D("0.20")),
            ("samenet", "SAMENET_UNIT"): ("shape_shape", D("0.20")),
        }
        for (family, name), (rule, value) in expected.items():
            with self.subTest(family=family):
                native = native_csets[(family, name)]
                self.assertEqual(
                    {(item.name, item.layer): item.value for item in native.values},
                    {(rule, "TOP"): value, (rule, "BOTTOM"): value},
                )

    def test_quantized_physical_cset_layer_reopens_from_converted_footprint(self):
        root = ROOT / ".plaineda/native-tests" / f"quantized-footprint-cset-layer-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Footprint Physical layer CSet conversion evidence: {root}", flush=True)
        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        cset = CSet(
            "PHYSICAL_LAYER",
            "physical",
            layers=(
                CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.205")),)),
            ),
        )
        authored = replace(
            sources(authored_units),
            padstacks=(),
            masters=(),
            constraints=Constraints(csets=(cset,), source_schema=CONSTRAINTS_SCHEMA),
        )
        policy = QuantizationPolicy(
            "ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even"
        )
        owner = "cset[physical:PHYSICAL_LAYER]"
        field = "layers[0].width_min"
        authored_package = authored.write(root / "authored/sources", root / "authored-state")
        authored_digest = content_digest(authored_package.root)
        converted = convert_sources_units(
            authored,
            target_units,
            policies={(owner, field): policy},
        )
        package = converted.sources.write(root / "converted/sources", root / "converted-state")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )

        rows = [row for row in converted.report if row.owner == owner]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.field, field)
        self.assertEqual((row.observed, row.observed_units), (D("0.205"), authored_units))
        self.assertEqual((row.emitted, row.emitted_units), (D("0.20"), target_units))
        self.assertEqual(row.difference_mm, D("0.000127"))
        self.assertEqual(row.count, 1)
        self.assertTrue(row.quantized)
        self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
        self.assertEqual(
            row.quantization_evidence,
            "footprint/units.adoc#policy-a-half-even",
        )

        runtime = Runtime.discover(timeout=120)
        output = root / "converted.dra"
        self.assertFalse(output.exists())
        result = build(package, output, root / "native-state", runtime)
        observed = observe(result.output, root / "independent-observation", runtime)
        native_constraints.verify(
            converted.sources.constraints,
            observed,
            target_units,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        decoded = native_constraints.read(observed, target_units)
        physical_layer = next(
            item
            for item in decoded.state.definitions
            if item.family == "Physical" and item.name == "PHYSICAL_LAYER"
        )
        self.assertEqual(
            {(item.name, item.layer): item.value for item in physical_layer.values},
            {("width_min", "TOP"): D("0.20")},
        )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_package.root), authored_digest)

    def test_quantized_spacing_and_samenet_layer_csets_reopen_from_converted_footprint(
        self,
    ):
        run_name = f"quantized-footprint-spacing-samenet-layer-{uuid4()}"
        root = ROOT / ".plaineda/native-tests" / run_name
        root.mkdir(parents=True)
        print(f"Footprint Spacing/SameNet layer CSet conversion evidence: {root}", flush=True)
        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        csets = (
            CSet(
                "SPACING_LAYER",
                "spacing",
                layers=(
                    CSetLayerGroup(("TOP",), (ConstraintRule("line_line", D("0.205")),)),
                ),
            ),
            CSet(
                "SAMENET_LAYER",
                "same_net",
                layers=(
                    CSetLayerGroup(("TOP",), (ConstraintRule("shape_shape", D("0.205")),)),
                ),
            ),
        )
        authored = replace(
            sources(authored_units),
            padstacks=(),
            masters=(),
            constraints=Constraints(csets=csets, source_schema=CONSTRAINTS_SCHEMA),
        )
        policy = QuantizationPolicy(
            "ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even"
        )
        expected = {
            ("spacing", "SPACING_LAYER"): (
                "cset[spacing:SPACING_LAYER]",
                "layers[0].line_line",
                "line_line",
            ),
            ("same_net", "SAMENET_LAYER"): (
                "cset[same_net:SAMENET_LAYER]",
                "layers[0].shape_shape",
                "shape_shape",
            ),
        }
        authored_package = authored.write(root / "authored/sources", root / "authored-state")
        authored_digest = content_digest(authored_package.root)
        converted = convert_sources_units(
            authored,
            target_units,
            policies={
                (owner, field): policy
                for owner, field, _ in expected.values()
            },
        )
        cset_rows = [row for row in converted.report if row.owner.startswith("cset[")]
        self.assertEqual(len(cset_rows), 2)
        self.assertEqual(
            {row.owner for row in cset_rows},
            {owner for owner, _, _ in expected.values()},
        )
        package = converted.sources.write(root / "converted/sources", root / "converted-state")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )
        self.assertEqual(content_digest(authored_package.root), authored_digest)

        for family_name, (owner, field, _) in expected.items():
            with self.subTest(owner=owner):
                rows = [row for row in converted.report if row.owner == owner]
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertEqual(row.field, field)
                self.assertEqual((row.observed, row.observed_units), (D("0.205"), authored_units))
                self.assertEqual((row.emitted, row.emitted_units), (D("0.20"), target_units))
                self.assertEqual(row.difference_mm, D("0.000127"))
                self.assertEqual(row.count, 1)
                self.assertTrue(row.quantized)
                self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                self.assertEqual(
                    row.quantization_evidence,
                    "footprint/units.adoc#policy-a-half-even",
                )
                cset = next(
                    item
                    for item in converted.sources.constraints.csets
                    if (item.family, item.name) == family_name
                )
                self.assertEqual(
                    {
                        (rule.name, layer): rule.value
                        for group in cset.layers
                        for layer in group.names
                        for rule in group.rules
                    },
                    {(expected[family_name][2], "TOP"): D("0.20")},
                )

        runtime = Runtime.discover(timeout=120)
        output = root / "converted.dra"
        self.assertFalse(output.exists())
        result = build(package, output, root / "native-state", runtime)
        observed = observe(result.output, root / "independent-observation", runtime)
        native_constraints.verify(
            converted.sources.constraints,
            observed,
            target_units,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        decoded = native_constraints.read(observed, target_units)
        native_csets = {
            (item.family.casefold(), item.name): item
            for item in decoded.state.definitions
        }
        for family_name, (_, _, rule_name) in expected.items():
            with self.subTest(native_owner=family_name):
                native_family = "samenet" if family_name[0] == "same_net" else family_name[0]
                native = native_csets[(native_family, family_name[1])]
                self.assertEqual(
                    {(item.name, item.layer): item.value for item in native.values},
                    {(rule_name, "TOP"): D("0.20")},
                )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_package.root), authored_digest)

    def test_remaining_physical_and_spacing_layer_lengths_reopen_from_footprint(self):
        run_name = f"quantized-footprint-remaining-layer-csets-{uuid4()}"
        root = ROOT / ".plaineda/native-tests" / run_name
        root.mkdir(parents=True)
        print(f"Footprint remaining per-layer CSet conversion evidence: {root}", flush=True)
        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        physical_rules = (
            "width_max",
            "dp_neck_gap",
            "dp_primary_gap",
            "neckwidth_min",
            "necklength_max",
        )
        physical_owner = "cset[physical:PHYSICAL_LAYER_REMAINING]"
        spacing_owner = "cset[spacing:SPACING_LAYER_REMAINING]"
        expected_fields = {
            (physical_owner, f"layers[0].{name}"): name for name in physical_rules
        }
        expected_fields[(spacing_owner, "layers[0].shape_shape")] = "shape_shape"
        csets = (
            CSet(
                "PHYSICAL_LAYER_REMAINING",
                "physical",
                layers=(
                    CSetLayerGroup(
                        ("TOP",),
                        tuple(ConstraintRule(name, D("0.205")) for name in physical_rules),
                    ),
                ),
            ),
            CSet(
                "SPACING_LAYER_REMAINING",
                "spacing",
                layers=(
                    CSetLayerGroup(("TOP",), (ConstraintRule("shape_shape", D("0.205")),)),
                ),
            ),
        )
        authored = replace(
            sources(authored_units),
            padstacks=(),
            masters=(),
            constraints=Constraints(csets=csets, source_schema=CONSTRAINTS_SCHEMA),
        )
        policy = QuantizationPolicy(
            "ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even"
        )
        authored_package = authored.write(root / "authored/sources", root / "authored-state")
        authored_digest = content_digest(authored_package.root)
        converted = convert_sources_units(
            authored,
            target_units,
            policies={key: policy for key in expected_fields},
        )
        package = converted.sources.write(root / "converted/sources", root / "converted-state")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )
        cset_rows = [row for row in converted.report if row.owner.startswith("cset[")]
        self.assertEqual(len(cset_rows), 6)
        self.assertEqual(
            {(row.owner, row.field) for row in cset_rows}, set(expected_fields)
        )
        for row in cset_rows:
            with self.subTest(owner=row.owner, field=row.field):
                self.assertEqual((row.observed, row.observed_units), (D("0.205"), authored_units))
                self.assertEqual((row.emitted, row.emitted_units), (D("0.20"), target_units))
                self.assertEqual(row.difference_mm, D("0.000127"))
                self.assertEqual(row.count, 1)
                self.assertTrue(row.quantized)
                self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                self.assertEqual(
                    row.quantization_evidence,
                    "footprint/units.adoc#policy-a-half-even",
                )

        runtime = Runtime.discover(timeout=120)
        output = root / "converted.dra"
        self.assertFalse(output.exists())
        result = build(package, output, root / "native-state", runtime)
        observed = observe(result.output, root / "independent-observation", runtime)
        native_constraints.verify(
            converted.sources.constraints,
            observed,
            target_units,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        decoded = native_constraints.read(observed, target_units)
        native_csets = {
            (item.family.casefold(), item.name): item
            for item in decoded.state.definitions
        }
        expected_native = {
            ("physical", "PHYSICAL_LAYER_REMAINING"): {
                (rule, "TOP"): D("0.20") for rule in physical_rules
            },
            ("spacing", "SPACING_LAYER_REMAINING"): {
                ("shape_shape", "TOP"): D("0.20")
            },
        }
        for key, expected_values in expected_native.items():
            with self.subTest(native_owner=key):
                native = native_csets[key]
                self.assertEqual(
                    {(item.name, item.layer): item.value for item in native.values},
                    expected_values,
                )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_package.root), authored_digest)

    def test_cset_v1_generic_families_survive_independent_reopen_and_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"CSet v1 evidence: {root}", flush=True)
        state = Constraints(
            csets=(
                *shared_cset_transport_fixture(),
                CSet("DEFAULT", "physical", (ConstraintRule("width_min", D("0.4")),)),
                CSet("EMPTY", "physical"),
                CSet(
                    "POWER_DETAIL",
                    "physical",
                    (
                        ConstraintRule("vias", ()),
                        ConstraintRule("width_min", D("0.20")),
                        ConstraintRule("width_max", D("0.60")),
                    ),
                    (
                        CSetLayerGroup(
                            ("TOP",),
                            (
                                ConstraintRule("width_min", D("0.1270")),
                                ConstraintRule("neckwidth_min", D("0.15")),
                                ConstraintRule("necklength_max", D("0.5")),
                            ),
                        ),
                    ),
                ),
                CSet(
                    "VIA_ORDER",
                    "physical",
                    (ConstraintRule("vias", ("VIA_A", "VIA_B")),),
                ),
                CSet(
                    "SIGNAL",
                    "spacing",
                    (
                        ConstraintRule("bbvia_gap", D("0.2")),
                        ConstraintRule("shape_shape", D("0.2")),
                    ),
                ),
                CSet(
                    "ISOLATED",
                    "same_net",
                    (ConstraintRule("shape_shape", D("0.3")),),
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        authored = replace(sources(), padstacks=(), masters=(), constraints=state)
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "first.dra", root / "state", runtime)
        first_observed = observe(first.output, root / "first-independent", runtime)
        frame = metadata.read(first_observed)
        if frame is not None:
            self.assertEqual(frame.catalog.constraint_sets, ())
            self.assertEqual(frame.catalog.constraint_values, ())

        def assert_default_equal_override_effective_value(observed: Observation) -> None:
            generic = dict(observed.inventory)["generic_constraints"]
            physical = next(values for family, values in generic if family == "physical")
            power_detail = next(cset for cset in physical if cset[0] == "POWER_DETAIL")
            layers = {layer: dict(values) for layer, values in power_detail[2]}
            self.assertEqual(
                native_constraints.numeric(layers["TOP"]["width_min"], authored.units),
                D("0.1270"),
            )
            self.assertEqual(
                native_constraints.numeric(layers["BOTTOM"]["width_min"], authored.units),
                D("0.20"),
            )

            decoded = native_constraints.read(observed, authored.units)
            decoded_power_detail = next(
                item
                for item in decoded.state.definitions
                if item.family == "Physical" and item.name == "POWER_DETAIL"
            )
            self.assertEqual(
                {
                    value.layer: value.value
                    for value in decoded_power_detail.values
                    if value.name == "width_min"
                },
                {"BOTTOM": D("0.20")},
            )

        assert_default_equal_override_effective_value(first_observed)
        self.assertEqual(
            native_constraints.verify(
                state,
                first_observed,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            ),
            (),
        )
        first_extracted = read(first_observed, authored.id, authored.name).sources
        extracted_csets = native_constraints.migrate_footprint_generic_readback_to_cset_v1(
            first_extracted.constraints,
            authored.units,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        power_detail = next(
            item
            for item in extracted_csets.csets
            if item.family == "physical" and item.name == "POWER_DETAIL"
        )
        self.assertNotIn(
            "width_min",
            {
                rule.name
                for group in power_detail.layers
                if "TOP" in group.names
                for rule in group.rules
            },
        )
        self.assertEqual(
            {
                rule.name: rule.value
                for group in power_detail.layers
                if "BOTTOM" in group.names
                for rule in group.rules
            }["width_min"],
            D("0.20"),
        )
        self.assertEqual(
            native_constraints.cset_signature(
                state,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            ),
            native_constraints.cset_signature(
                extracted_csets,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            ),
        )
        second_authored = replace(first_extracted, constraints=extracted_csets)
        second_package = second_authored.write(root / "relocated/sources", root / "state")
        self.assertEqual(
            Constraints.read(
                second_package.section("constraints"),
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            ),
            extracted_csets,
        )
        second = build(second_package, root / "second.dra", root / "state", runtime)
        second_observed = observe(second.output, root / "second-independent", runtime)
        assert_default_equal_override_effective_value(second_observed)
        self.assertEqual(
            native_constraints.verify(
                state,
                second_observed,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            ),
            (),
        )
        self.assertEqual(
            native_constraints.verify(
                extracted_csets,
                second_observed,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            ),
            (),
        )
        second_extracted = read(second_observed, authored.id, authored.name).sources
        self.assertEqual(verify(first_extracted, second_extracted), ())

    def test_locked_generic_csets_survive_independent_reopen_and_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Locked generic CSet evidence: {root}", flush=True)
        state = Constraints(
            csets=(
                CSet(
                    "POWER_LOCKED",
                    "physical",
                    (ConstraintRule("width_min", D("0.25")),),
                    locked=True,
                ),
                CSet(
                    "CLEARANCE_LOCKED",
                    "spacing",
                    (ConstraintRule("shape_shape", D("0.25")),),
                    locked=True,
                ),
                CSet(
                    "LOCAL_LOCKED",
                    "same_net",
                    (ConstraintRule("shape_shape", D("0.25")),),
                    locked=True,
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        authored = replace(sources(), padstacks=(), masters=(), constraints=state)
        runtime = Runtime.discover(timeout=120)

        for generation, source_root, output_name, observation_name in (
            ("first", "sources", "first.dra", "first-independent"),
            ("second", "relocated/sources", "second.dra", "second-independent"),
        ):
            package = authored.write(root / source_root, root / "state")
            output = build(package, root / output_name, root / "state", runtime)
            observed = observe(output.output, root / observation_name, runtime)
            decoded = native_constraints.read(observed, authored.units)
            generic = tuple(
                item
                for item in decoded.state.definitions
                if item.family in {"Physical", "Spacing", "SameNet"}
            )
            self.assertEqual(
                tuple((item.family, item.name, item.locked) for item in generic),
                (
                    ("Physical", "POWER_LOCKED", True),
                    ("SameNet", "LOCAL_LOCKED", True),
                    ("Spacing", "CLEARANCE_LOCKED", True),
                ),
                generation,
            )
            native_constraints.verify(
                state,
                observed,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            )

    def test_physical_zero_not_used_sentinels_survive_independent_reopen_and_generation_two(
        self,
    ):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Physical CSet zero-sentinel evidence: {root}", flush=True)
        names = ("dp_neck_gap", "dp_primary_gap", "necklength_max", "width_max")
        state = Constraints(
            csets=(
                CSet(
                    "DEFAULT",
                    "physical",
                    tuple(ConstraintRule(name, D("0.4")) for name in names),
                ),
                CSet(
                    "NO_LIMIT",
                    "physical",
                    tuple(ConstraintRule(name, D("0")) for name in names),
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        authored = replace(sources(), padstacks=(), masters=(), constraints=state)
        runtime = Runtime.discover(timeout=120)

        def assert_zero_sentinels(dra: Path, label: str) -> None:
            observed = observe(dra, root / label, runtime)
            native_constraints.verify(
                state,
                observed,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            )
            families = dict(dict(observed.inventory)["generic_constraints"])
            physical = {row[0]: row for row in families["physical"]}
            defaults = {layer: dict(rows) for layer, rows in physical["DEFAULT"][2]}
            no_limit = {layer: dict(rows) for layer, rows in physical["NO_LIMIT"][2]}
            for layer in ("TOP", "BOTTOM"):
                for name in names:
                    with self.subTest(generation=label, layer=layer, rule=name):
                        self.assertEqual(
                            native_constraints.numeric(defaults[layer][name], authored.units),
                            D("0.4"),
                        )
                        self.assertEqual(
                            native_constraints.numeric(no_limit[layer][name], authored.units),
                            D("0"),
                        )

        for source_root, output_name, observation_root in (
            ("sources", "first.dra", "first-independent"),
            ("relocated/sources", "second.dra", "second-independent"),
        ):
            package = authored.write(root / source_root, root / "state")
            result = build(package, root / output_name, root / "state", runtime)
            assert_zero_sentinels(result.output, observation_root)

    def test_empty_electrical_cset_survives_independent_reopen_and_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Empty Electrical CSet evidence: {root}", flush=True)
        state = Constraints(
            csets=(CSet("TIMING", "electrical"),),
            source_schema=CONSTRAINTS_SCHEMA,
        )
        plan = native_constraints.plan(state)
        self.assertEqual(
            tuple(line for line in plan if "axlCNSEcsetCreate" in line),
            ('(setq pedaConstraint (axlCNSEcsetCreate "TIMING"))',),
        )
        self.assertFalse(any("axlCNSEcsetValueSet" in line for line in plan))
        self.assertFalse(any("DEFAULT" in line for line in plan))

        authored = replace(sources(), padstacks=(), masters=(), constraints=state)
        runtime = Runtime.discover(timeout=120)

        def assert_empty_electrical(dra: Path, label: str) -> None:
            observed = observe(dra, root / label, runtime)
            decoded = native_constraints.read(observed, authored.units)
            electrical = tuple(
                item for item in decoded.state.definitions if item.family == "Electrical"
            )
            self.assertEqual(tuple(item.name for item in electrical), ("TIMING",))
            self.assertEqual(tuple(item.values for item in electrical), ((),))
            native_constraints.verify(state, observed, authored.units)

        first_package = authored.write(root / "sources", root / "state")
        first = build(first_package, root / "first.dra", root / "state", runtime)
        assert_empty_electrical(first.output, "first-independent")

        second_package = authored.write(root / "relocated/sources", root / "state")
        self.assertEqual(
            second_package.section("constraints").get("schema"), CONSTRAINTS_SCHEMA
        )
        second = build(second_package, root / "second.dra", root / "state", runtime)
        assert_empty_electrical(second.output, "second-independent")

    def test_default_mutation_preserves_named_generic_cset_snapshots(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Generic CSet DEFAULT snapshot evidence: {root}", flush=True)
        values = (
            ("Physical", "physical", "physical", "PHYSICAL_SNAPSHOT", "width_min"),
            ("Spacing", "spacing", "spacing", "SPACING_SNAPSHOT", "line_line"),
            ("SameNet", "same_net", "sameNet", "SAMENET_SNAPSHOT", "shape_shape"),
        )
        runtime = Runtime.discover(timeout=120)

        def assert_snapshot(
            dra: Path,
            observation_root: Path,
            state: Constraints,
            authored,
            source_family: str,
            native_family: str,
            snapshot_name: str,
            rule_name: str,
        ) -> None:
            observed = observe(dra, observation_root, runtime)
            native_constraints.verify(
                state,
                observed,
                authored.units,
                layers=("TOP", "BOTTOM"),
                eligible_layers=("TOP", "BOTTOM"),
            )
            native_families = dict(dict(observed.inventory)["generic_constraints"])
            csets = native_families[native_family]
            default = next(row for row in csets if row[0] == "DEFAULT")
            snapshot = next(row for row in csets if row[0] == snapshot_name)
            default_values = {layer: dict(rows) for layer, rows in default[2]}
            snapshot_values = {layer: dict(rows) for layer, rows in snapshot[2]}
            for layer in ("TOP", "BOTTOM"):
                with self.subTest(family=source_family, layer=layer):
                    expected_default = native_constraints.default_values(
                        source_family, layer, authored.units
                    )[rule_name]
                    actual_default = native_constraints.numeric(
                        default_values[layer][rule_name], authored.units
                    )
                    actual_snapshot = native_constraints.numeric(
                        snapshot_values[layer][rule_name], authored.units
                    )
                    self.assertEqual(actual_default, D("0.4"))
                    self.assertEqual(actual_snapshot, expected_default)

        for source_family, cset_family, native_family, snapshot_name, rule_name in values:
            with self.subTest(family=source_family):
                state = Constraints(
                    csets=(
                        CSet("DEFAULT", cset_family, (ConstraintRule(rule_name, D("0.4")),)),
                        CSet(snapshot_name, cset_family),
                    ),
                    source_schema=CONSTRAINTS_SCHEMA,
                )
                authored = replace(sources(), padstacks=(), masters=(), constraints=state)
                family_root = root / cset_family

                first_package = authored.write(family_root / "sources", family_root / "state")
                first = build(
                    first_package,
                    family_root / "first.dra",
                    family_root / "state",
                    runtime,
                )
                assert_snapshot(
                    first.output,
                    family_root / "first-independent-reopen",
                    state,
                    authored,
                    source_family,
                    native_family,
                    snapshot_name,
                    rule_name,
                )

                second_package = authored.write(
                    family_root / "relocated" / "sources", family_root / "state"
                )
                second = build(
                    second_package,
                    family_root / "second.dra",
                    family_root / "state",
                    runtime,
                )
                assert_snapshot(
                    second.output,
                    family_root / "second-independent-reopen",
                    state,
                    authored,
                    source_family,
                    native_family,
                    snapshot_name,
                    rule_name,
                )

    def test_generic_family_layers_default_snapshot_and_modes_survive_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Generic constraint evidence: {root}", flush=True)
        state = Constraints(
            (
                Definition(
                    EntityId("constraint:physical"),
                    "Physical",
                    "AUTH_PHYSICAL",
                    (
                        Value("width_min", D("0.25"), "TOP"),
                        Value("width_min", D("0.127"), "BOTTOM"),
                        Value("allow_etch", False, "TOP"),
                        Value("vias", "", "TOP"),
                    ),
                ),
                Definition(
                    EntityId("constraint:default-physical"),
                    "Physical",
                    "DEFAULT",
                    (Value("width_min", D("0.4"), "TOP"), Value("vias", "", "TOP")),
                ),
                Definition(
                    EntityId("constraint:spacing"),
                    "Spacing",
                    "AUTH_SPACING",
                    (
                        Value("line_line", D("0.2"), "TOP"),
                        Value("line_shape", D("0.3"), "BOTTOM"),
                    ),
                    locked=True,
                ),
                Definition(
                    EntityId("constraint:same-net"),
                    "SameNet",
                    "AUTH_SAME_NET",
                    (
                        Value("line_line", D(0), "TOP"),
                        Value("same_net", False, "BOTTOM"),
                    ),
                ),
            ),
            (),
            (
                Mode("Physical", "width_min", "on"),
                Mode("Spacing", "line_line", "off"),
                Mode("SameNet", "shape_shape", "on"),
            ),
        )
        authored = replace(sources(), padstacks=(), masters=(), constraints=state)
        runtime = Runtime.discover(timeout=120)
        first = build(
            authored.write(root / "sources", root / "state"),
            root / "first.dra",
            root / "state",
            runtime,
        )
        actual = read(
            observe(first.output, root / "first-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(actual.constraints, state)
        second = build(
            actual.write(root / "relocated/sources", root / "state"),
            root / "second.dra",
            root / "state",
            runtime,
        )
        after = read(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(verify(actual, after), ())

    def test_sparse_value_and_equal_to_default_mode_presence_survive_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Electrical constraints evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        constraint = Constraints(
            (
                Definition(
                    EntityId("constraint:timing"),
                    "Electrical",
                    "PD_TIMING",
                    (Value("Minimum_Line_Width", D("0.25")),),
                ),
            ),
            (),
            (
                Mode("Electrical", "Maximum_Via_Count", "on"),
                Mode("Electrical", "Minimum_Line_Width", "on"),
            ),
        )
        authored = replace(sources(), padstacks=(), masters=(), constraints=constraint)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "first.dra", root / "state", runtime)
        observed = observe(first.output, root / "first-independent", runtime)
        actual = read(observed, authored.id, authored.name).sources
        self.assertEqual(actual.constraints, constraint)
        second = build(
            actual.write(root / "relocated/sources", root / "state"),
            root / "second.dra",
            root / "state",
            runtime,
        )
        after = read(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(verify(actual, after), ())
