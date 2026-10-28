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
