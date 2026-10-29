"""Sparse authored Electrical constraints retain values, mode presence and locks."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.values import EntityId
from plaineda.footprint.constraints import CONSTRAINTS_SCHEMA, Constraints, Definition, Mode, Value
from plaineda.native.allegro import constraints as native_constraints
from plaineda.native.allegro import metadata
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.csets import shared_cset_transport_fixture
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeConstraintsTests(unittest.TestCase):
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
                                ConstraintRule("width_min", D("0.25")),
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
        native_constraints.verify(
            state,
            first_observed,
            authored.units,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )
        second_package = authored.write(root / "relocated/sources", root / "state")
        second = build(second_package, root / "second.dra", root / "state", runtime)
        second_observed = observe(second.output, root / "second-independent", runtime)
        native_constraints.verify(
            state,
            second_observed,
            authored.units,
            layers=("TOP", "BOTTOM"),
            eligible_layers=("TOP", "BOTTOM"),
        )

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
