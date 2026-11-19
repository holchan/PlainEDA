"""Board-owned generic CSet APIs persist through independent reopening."""

import json
import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import constraints as board_constraints
from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.document import dumps
from plaineda.core.geometry import Line
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro import constraints as native_constraints
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.observation import observe as observe_board
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import Symbol, parse
from tests.fixtures.board_vias import via_board
from tests.fixtures.csets import cset_conversion_loss_fixture, shared_cset_transport_fixture
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardConstraintsTests(unittest.TestCase):
    def assert_no_private_identity_or_state(
        self, native: Path, directory: Path, runtime: Runtime
    ):
        observed = observe_board(native, directory, runtime)
        serialized = (directory / "observation.sexp").read_text(encoding="utf-8").upper()
        self.assertNotIn("PLAINEDA_ENTITY_ID", serialized)
        inventory = dict(observed.inventory)
        self.assertIn("attachments", inventory)
        attachments = inventory["attachments"]
        if attachments is None:
            names: tuple[object, ...] = ()
        elif isinstance(attachments, tuple):
            names = attachments
        else:
            self.fail("Native attachment inventory is not a tuple or empty.")
            return
        self.assertFalse(
            any(
                isinstance(name, str)
                and (
                    name.upper() == "PLAINEDA_STATE_V1"
                    or name.upper().startswith("PLAINEDA_STATE_V1_")
                )
                for name in names
            )
        )
        return observed

    def assert_same_net_only_owner(
        self, native: Path, directory: Path, runtime: Runtime
    ) -> None:
        observed = self.assert_no_private_identity_or_state(native, directory, runtime)
        inventory = dict(observed.inventory)
        self.assertIn("board_net_classes", inventory)
        self.assertIn(inventory["board_net_classes"], (None, ()))
        classes, memberships = connections.read_net_classes(observed)
        self.assertEqual(classes, ())
        self.assertEqual(memberships, {"VCORE": m.NetClassMemberships()})
        nets = connections.read(observed, class_memberships=memberships)
        self.assertEqual(len(nets), 1)
        self.assertEqual(nets[0].name, "VCORE")
        self.assertEqual(nets[0].csets.same_net, "LOCAL")
        self.assertEqual(nets[0].classes, m.NetClassMemberships())

    def test_same_net_net_owner_survives_reopen_and_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board SameNet-only owner evidence: {root}", flush=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net("VCORE", csets=m.NetCSetAssignments(same_net="LOCAL")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet("LOCAL", "same_net", (ConstraintRule("shape_shape", D("0.20")),)),
                )
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "first.brd", root / "state", port)
        self.assert_same_net_only_owner(first, root / "first-independent", runtime)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(initial, root / "second.brd", root / "state", port)
        self.assert_same_net_only_owner(second, root / "second-independent", runtime)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())

    def test_electrical_cset_net_assignment_survives_reopen_and_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / f"electrical-net-cset-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board Electrical Net CSet evidence: {root}", flush=True)
        cset = CSet(
            "PAIR_TIMING",
            "electrical",
            (ConstraintRule("Maximum_Via_Count", 2),),
            locked=True,
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(nets=(
                m.Net("VCORE", csets=m.NetCSetAssignments(electrical="PAIR_TIMING")),
            )),
            constraints=m.BoardConstraints(csets=(cset,)),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        def assert_native_assignment(board_path: Path, label: str) -> None:
            reopened = port.observe_reopened(board_path, root / label)
            self.assertEqual(reopened.unknowns, ())
            self.assertEqual(
                reopened.board.logical.nets[0].csets,
                m.NetCSetAssignments(electrical="PAIR_TIMING"),
            )
            self.assertEqual(
                tuple(
                    (item.family, item.name, item.locked, item.rules)
                    for item in reopened.board.constraints.csets
                ),
                (("electrical", "PAIR_TIMING", True, cset.rules),),
            )
            observed = self.assert_no_private_identity_or_state(
                board_path, root / f"{label}-raw", runtime
            )
            (electrical_record,) = dict(observed.inventory)["electrical_constraints"]
            self.assertEqual(electrical_record[1], "PAIR_TIMING")
            self.assertEqual(dict(electrical_record[3])["Maximum_Via_Count"], 2)

        first = engine.build(source, root / "first.brd", root / "state", port)
        assert_native_assignment(first, "first-independent")
        first_source = engine.extract(first, root / "first-extract", root / "state", port)
        self.assertEqual(compare(authored, load(first_source).value), ())

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(first_source, root / "second.brd", root / "state", port)
        assert_native_assignment(second, "second-independent")
        second_source = engine.extract(second, root / "second-extract", root / "state", port)
        self.assertEqual(compare(authored, load(second_source).value), ())

    def test_locked_generic_csets_survive_independent_reopen_and_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board locked CSet evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        csets = (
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
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(csets=csets),
        )
        source = write_source(authored, root / "authored/board.toml")

        def assert_locked(board_path: Path, label: str) -> None:
            observed = self.assert_no_private_identity_or_state(
                board_path, root / label, runtime
            )
            decoded = board_constraints.read(observed, authored.units, authored)
            self.assertEqual(
                tuple((item.family, item.name, item.locked) for item in decoded),
                (
                    ("physical", "POWER_LOCKED", True),
                    ("same_net", "LOCAL_LOCKED", True),
                    ("spacing", "CLEARANCE_LOCKED", True),
                ),
            )

        first = engine.build(source, root / "first.brd", root / "state", port)
        assert_locked(first, "first-independent")
        second_source = write_source(authored, root / "relocated/board.toml")
        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(second_source, root / "second.brd", root / "state", port)
        assert_locked(second, "second-independent")
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())

    def test_generic_csets_native_edit_reopen_and_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board CSet transport evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        csets = (
            *shared_cset_transport_fixture(),
            CSet("CLASS_POWER", "physical", (ConstraintRule("width_min", D("0.35")),)),
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "VCORE",
                        classes=m.NetClassMemberships(
                            physical="POWER_RAILS", spacing="SUPPLY_SPACING"
                        ),
                        csets=m.NetCSetAssignments(
                            physical="POWER", spacing="CLEARANCE", same_net="LOCAL"
                        ),
                    ),
                    m.Net("GND", classes=m.NetClassMemberships(spacing="SIGNAL_SPACING")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=csets,
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                    m.NetClass("SUPPLY_SPACING", m.NetClassDomain.SPACING, "LOCAL"),
                    m.NetClass("SIGNAL_SPACING", m.NetClassDomain.SPACING, "CLEARANCE"),
                ),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        first = engine.build(source, root / "first.brd", root / "state", port)
        self.assert_no_private_identity_or_state(first, root / "first-independent", runtime)
        initial_source = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial_source).value), ())

        edit = (
            '(unless (axlCNSSetPhysical "POWER" "TOP" \'width_min 0.30) '
            '(error "BOARD_CSET_EDIT_FAILED"))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))'
        )
        runtime.run(
            root / "native-edit",
            edit,
            source=first,
            required=(*BASE_FUNCTIONS, "axlCNSSetPhysical"),
        )
        edited = root / "native-edit/result.brd"
        updated = (
            CSet(
                "POWER",
                "physical",
                (ConstraintRule("width_min", D("0.20")),),
                (
                    CSetLayerGroup(
                        ("TOP",),
                        (ConstraintRule("width_min", D("0.30")),),
                    ),
                ),
            ),
            *csets[1:],
        )
        expected = replace(
            authored,
            constraints=replace(
                authored.constraints,
                csets=updated,
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        self.assert_no_private_identity_or_state(second, root / "second-independent", runtime)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())

    def test_quantized_board_cset_families_reopen_from_converted_board(self):
        root = ROOT / ".plaineda/native-tests" / f"quantized-board-csets-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Quantized Board CSet conversion evidence: {root}", flush=True)

        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        authored = replace(
            from_data(blank(unit="mil", accuracy=3)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_CONVERSION",
                        csets=m.NetCSetAssignments(
                            physical="PHYSICAL_UNIT",
                            spacing="SPACING_UNIT",
                            same_net="SAMENET_UNIT",
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(csets=cset_conversion_loss_fixture()),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        authored_digest = content_digest(authored_source.parent)
        converted = convert_board_units(authored, target_units)
        converted_source = write_source(converted.board, root / "converted" / "board.toml")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )

        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        built = engine.build(converted_source, root / "converted.brd", root / "state", port)
        reopened = port.observe_reopened(built, root / "independent-reopen")

        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(reopened.board.units, target_units)
        self.assertEqual(compare(converted.board, reopened.board), ())
        actual = {
            (cset.family, cset.name): {rule.name: rule.value for rule in cset.rules}
            for cset in reopened.board.constraints.csets
        }
        self.assertEqual(
            actual,
            {
                ("physical", "PHYSICAL_UNIT"): {"width_min": D("0.20")},
                ("spacing", "SPACING_UNIT"): {"line_line": D("0.20")},
                ("same_net", "SAMENET_UNIT"): {"shape_shape": D("0.20")},
            },
        )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_source.parent), authored_digest)

    def test_quantized_board_global_spacing_bbvia_gap_reopens_without_layer_override(self):
        root = ROOT / ".plaineda/native-tests" / f"quantized-board-global-bbvia-gap-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board global Spacing bbvia_gap conversion evidence: {root}", flush=True)

        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        cset_name = "SPACING_GLOBAL_BBVIA_GAP"
        authored = replace(
            from_data(blank(unit="mil", accuracy=3)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_GLOBAL_BBVIA_CONVERSION",
                        csets=m.NetCSetAssignments(spacing=cset_name),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        cset_name,
                        "spacing",
                        rules=(ConstraintRule("bbvia_gap", D("0.205")),),
                    ),
                )
            ),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        authored_digest = content_digest(authored_source.parent)
        converted = convert_board_units(authored, target_units)
        converted_source = write_source(converted.board, root / "converted" / "board.toml")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )

        self.assertEqual(len(converted.report), 1)
        row = converted.report[0]
        self.assertEqual(row.owner, f"constraints.cset[spacing:{cset_name}]")
        self.assertEqual(row.field, "rules.bbvia_gap")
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
        port = AllegroBoardPort(runtime)
        built = engine.build(converted_source, root / "converted.brd", root / "state", port)
        reopened = port.observe_reopened(built, root / "independent-reopen")

        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(reopened.board.units, target_units)
        self.assertEqual(compare(converted.board, reopened.board), ())
        (reopened_cset,) = tuple(
            cset
            for cset in reopened.board.constraints.csets
            if cset.family == "spacing" and cset.name == cset_name
        )
        self.assertEqual(reopened_cset.rules, (ConstraintRule("bbvia_gap", D("0.20")),))
        self.assertEqual(reopened_cset.layers, ())
        self.assertEqual(
            reopened.board.logical.nets[0].csets,
            m.NetCSetAssignments(spacing=cset_name),
        )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_source.parent), authored_digest)

    def test_quantized_board_physical_cset_layer_reopens_from_converted_board(self):
        root = ROOT / ".plaineda/native-tests" / f"quantized-board-cset-layer-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board Physical layer CSet conversion evidence: {root}", flush=True)

        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        authored = replace(
            from_data(blank(unit="mil", accuracy=3)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_LAYER_CONVERSION",
                        csets=m.NetCSetAssignments(physical="PHYSICAL_LAYER"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "PHYSICAL_LAYER",
                        "physical",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",),
                                (ConstraintRule("width_min", D("0.205")),),
                            ),
                        ),
                    ),
                )
            ),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        authored_digest = content_digest(authored_source.parent)
        converted = convert_board_units(authored, target_units)
        converted_source = write_source(converted.board, root / "converted" / "board.toml")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )

        self.assertEqual(len(converted.report), 1)
        row = converted.report[0]
        self.assertEqual(row.owner, "constraints.cset[physical:PHYSICAL_LAYER]")
        self.assertEqual(row.field, "layers[0].width_min")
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
        port = AllegroBoardPort(runtime)
        built = engine.build(converted_source, root / "converted.brd", root / "state", port)
        reopened = port.observe_reopened(built, root / "independent-reopen")

        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(reopened.board.units, target_units)
        self.assertEqual(compare(converted.board, reopened.board), ())
        physical_layer = next(
            item
            for item in reopened.board.constraints.csets
            if item.family == "physical" and item.name == "PHYSICAL_LAYER"
        )
        self.assertEqual(
            physical_layer.layers,
            (CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.20")),)),),
        )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_source.parent), authored_digest)

    def test_quantized_board_spacing_and_samenet_layer_csets_reopen(self):
        root = ROOT / ".plaineda/native-tests" / f"quantized-board-spacing-samenet-layer-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board Spacing/SameNet per-layer conversion evidence: {root}", flush=True)
        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        authored = replace(
            from_data(blank(unit="mil", accuracy=3)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_LAYER_CONVERSION",
                        csets=m.NetCSetAssignments(
                            spacing="SPACING_LAYER",
                            same_net="SAMENET_LAYER",
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "SPACING_LAYER",
                        "spacing",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",), (ConstraintRule("line_line", D("0.205")),)
                            ),
                        ),
                    ),
                    CSet(
                        "SAMENET_LAYER",
                        "same_net",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",), (ConstraintRule("shape_shape", D("0.205")),)
                            ),
                        ),
                    ),
                )
            ),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        authored_digest = content_digest(authored_source.parent)
        converted = convert_board_units(authored, target_units)
        converted_source = write_source(converted.board, root / "converted" / "board.toml")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )

        expected_rows = {
            (
                "constraints.cset[spacing:SPACING_LAYER]",
                "layers[0].line_line",
            ),
            (
                "constraints.cset[same_net:SAMENET_LAYER]",
                "layers[0].shape_shape",
            ),
        }
        rows = [row for row in converted.report if row.owner.startswith("constraints.cset[")]
        self.assertEqual({(row.owner, row.field) for row in rows}, expected_rows)
        self.assertEqual(len(rows), 2)
        for row in rows:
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
        port = AllegroBoardPort(runtime)
        built = engine.build(converted_source, root / "converted.brd", root / "state", port)
        reopened = port.observe_reopened(built, root / "independent-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(reopened.board.units, target_units)
        self.assertEqual(compare(converted.board, reopened.board), ())
        csets = {(cset.family, cset.name): cset for cset in reopened.board.constraints.csets}
        self.assertEqual(
            csets[("spacing", "SPACING_LAYER")].layers,
            (CSetLayerGroup(("TOP",), (ConstraintRule("line_line", D("0.20")),)),),
        )
        self.assertEqual(
            csets[("same_net", "SAMENET_LAYER")].layers,
            (CSetLayerGroup(("TOP",), (ConstraintRule("shape_shape", D("0.20")),)),),
        )
        self.assertEqual(
            reopened.board.logical.nets[0].csets,
            m.NetCSetAssignments(spacing="SPACING_LAYER", same_net="SAMENET_LAYER"),
        )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_source.parent), authored_digest)

    def test_quantized_board_remaining_physical_and_spacing_layer_csets_reopen(self):
        root = ROOT / ".plaineda/native-tests" / f"quantized-board-layer-remaining-{uuid4()}"
        root.mkdir(parents=True)
        print(
            f"Board remaining Physical/Spacing layer CSet conversion evidence: {root}",
            flush=True,
        )
        authored_units = Units("mil", 3)
        target_units = Units("mil", 2)
        physical_name = "PHYSICAL_LAYER_REMAINING"
        spacing_name = "SPACING_LAYER_REMAINING"
        physical_fields = (
            "width_max",
            "dp_neck_gap",
            "dp_primary_gap",
            "neckwidth_min",
            "necklength_max",
        )
        authored = replace(
            from_data(blank(unit="mil", accuracy=3)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "CSET_LAYER_CONVERSION",
                        csets=m.NetCSetAssignments(
                            physical=physical_name,
                            spacing=spacing_name,
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        physical_name,
                        "physical",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",),
                                tuple(
                                    ConstraintRule(field, D("0.205"))
                                    for field in physical_fields
                                ),
                            ),
                        ),
                    ),
                    CSet(
                        spacing_name,
                        "spacing",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",), (ConstraintRule("shape_shape", D("0.205")),)
                            ),
                        ),
                    ),
                )
            ),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        authored_digest = content_digest(authored_source.parent)
        converted = convert_board_units(authored, target_units)
        converted_source = write_source(converted.board, root / "converted" / "board.toml")
        report_path = root / "conversion-report.toml"
        report_path.write_text(
            dumps(converted.report_document(authored_units, target_units)),
            encoding="utf-8",
            newline="\n",
        )

        expected_rows = {
            (
                f"constraints.cset[physical:{physical_name}]",
                f"layers[0].{field}",
            )
            for field in physical_fields
        } | {
            (
                f"constraints.cset[spacing:{spacing_name}]",
                "layers[0].shape_shape",
            )
        }
        rows = [row for row in converted.report if row.owner.startswith("constraints.cset[")]
        self.assertEqual(len(rows), 6)
        self.assertEqual({(row.owner, row.field) for row in rows}, expected_rows)
        for row in rows:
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
        port = AllegroBoardPort(runtime)
        built = engine.build(converted_source, root / "converted.brd", root / "state", port)
        reopened = port.observe_reopened(built, root / "independent-reopen")

        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(reopened.board.units, target_units)
        self.assertEqual(compare(converted.board, reopened.board), ())
        csets = {(cset.family, cset.name): cset for cset in reopened.board.constraints.csets}
        self.assertEqual(
            csets[("physical", physical_name)].layers,
            (
                CSetLayerGroup(
                    ("TOP",),
                    tuple(ConstraintRule(field, D("0.20")) for field in physical_fields),
                ),
            ),
        )
        self.assertEqual(
            csets[("spacing", spacing_name)].layers,
            (CSetLayerGroup(("TOP",), (ConstraintRule("shape_shape", D("0.20")),)),),
        )
        self.assertEqual(
            reopened.board.logical.nets[0].csets,
            m.NetCSetAssignments(physical=physical_name, spacing=spacing_name),
        )
        self.assertTrue(report_path.is_file())
        self.assertEqual(content_digest(authored_source.parent), authored_digest)

    def test_heterogeneous_physical_cset_does_not_apply_majority_to_new_layer(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board CSet no-majority generation-two evidence: {root}", flush=True)
        units = Units("mm", 4)
        technology = m.BoardTechnology(
            layers=(m.Layer("INNER1"),),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            technology=technology,
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "POWER",
                        "physical",
                        layers=(
                            CSetLayerGroup(
                                ("TOP", "INNER1"),
                                (ConstraintRule("width_min", D("0.30")),),
                            ),
                            CSetLayerGroup(
                                ("BOTTOM",),
                                (ConstraintRule("width_min", D("0.25")),),
                            ),
                        ),
                    ),
                )
            ),
        )
        source = write_source(authored, root / "generation-one/source/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "generation-one/board.brd", root / "state", port)
        first_reopened = port.observe_reopened(first, root / "generation-one/independent-reopen")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(authored, first_reopened.board), ())

        extracted_source = engine.extract(
            first,
            root / "generation-one/extracted",
            root / "state",
            port,
        )
        extracted = load(extracted_source).value
        self.assertEqual(compare(authored, extracted), ())
        expected_groups = (
            CSetLayerGroup(("TOP", "INNER1"), (ConstraintRule("width_min", D("0.30")),)),
            CSetLayerGroup(("BOTTOM",), (ConstraintRule("width_min", D("0.25")),)),
        )
        extracted_power = next(
            cset
            for cset in extracted.constraints.csets
            if cset.family == "physical" and cset.name == "POWER"
        )
        self.assertNotIn("width_min", {rule.name for rule in extracted_power.rules})
        self.assertEqual(extracted_power.layers, expected_groups)
        extracted_source_digest = content_digest(extracted_source.parent)

        extracted_primary = next(
            stack for stack in extracted.technology.effective_stackups if stack.name == "PRIMARY"
        )
        second_stackups = tuple(
            replace(stack, layers=("TOP", "INNER1", "INNER2", "BOTTOM"))
            if stack.name == "PRIMARY"
            else stack
            for stack in extracted.technology.stackups
        )
        self.assertEqual(extracted_primary.layers, ("TOP", "INNER1", "BOTTOM"))
        second_technology = replace(
            extracted.technology,
            layers=(*extracted.technology.layers, m.Layer("INNER2")),
            stackups=second_stackups,
        )
        second_board = replace(extracted, technology=second_technology)
        self.assertEqual(second_board.constraints.csets, extracted.constraints.csets)
        second_source = write_source(
            second_board, root / "generation-two/source/board.toml"
        )
        second = engine.build(
            second_source,
            root / "generation-two/board.brd",
            root / "state",
            port,
        )
        self.assertEqual(content_digest(extracted_source.parent), extracted_source_digest)

        second_reopened = port.observe_reopened(
            second, root / "generation-two/independent-reopen"
        )
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(second_board, second_reopened.board), ())
        self.assertEqual(second_reopened.board.constraints.csets, extracted.constraints.csets)

        raw = observe_board(second, root / "generation-two/raw-owner-observation", runtime)
        families = dict(dict(raw.inventory)["generic_constraints"])
        physical_csets = families["physical"]
        power = next(cset for cset in physical_csets if cset[0] == "POWER")
        layer_values = {layer: dict(values) for layer, values in power[2]}
        self.assertEqual(set(layer_values), {"TOP", "INNER1", "INNER2", "BOTTOM"})
        expected_existing = {"TOP": D("0.30"), "INNER1": D("0.30"), "BOTTOM": D("0.25")}
        for layer, expected in expected_existing.items():
            with self.subTest(layer=layer):
                self.assertEqual(
                    native_constraints.numeric(layer_values[layer]["width_min"], units), expected
                )
        inner2_width = native_constraints.numeric(layer_values["INNER2"]["width_min"], units)
        characterized_default = native_constraints.default_values(
            "Physical", "INNER2", units
        )["width_min"]
        self.assertEqual(inner2_width, characterized_default)
        self.assertNotEqual(inner2_width, D("0.30"))

    def test_per_check_modes_keep_generic_csets_unchanged_through_generation_two(self):
        native_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = native_root / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board per-check Analysis Mode evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        modes = (
            m.ConstraintMode("Physical", "allow_ts", "off"),
            m.ConstraintMode("Spacing", "shape_shape", "off"),
            m.ConstraintMode("SameNet", "shape_shape", "on"),
        )
        csets = tuple(
            sorted(
                (
                    CSet("POWER", "physical", (ConstraintRule("width_min", D("0.25")),)),
                    CSet("CLEARANCE", "spacing", (ConstraintRule("shape_shape", D("0.25")),)),
                    CSet("LOCAL", "same_net", (ConstraintRule("shape_shape", D("0.25")),)),
                ),
                key=lambda item: (item.family, item.name),
            )
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(csets=csets, modes=modes),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)

        def assert_native_state(board_path: Path, label: str) -> None:
            observed = self.assert_no_private_identity_or_state(
                board_path, root / label, runtime
            )
            inventory = dict(observed.inventory)
            raw_modes = inventory["generic_constraint_modes"]
            by_family = {family: dict(rows) for family, rows in raw_modes}
            for mode in modes:
                with self.subTest(label=label, family=mode.family, name=mode.name):
                    self.assertEqual(by_family[mode.family][mode.name], mode.value)
            decoded = board_constraints.read_state(observed, authored.units, authored)
            self.assertEqual(decoded.modes, authored.constraints.modes)
            self.assertEqual(decoded.csets, authored.constraints.csets)

        first = engine.build(source, root / "generation-one/board.brd", root / "state", port)
        assert_native_state(first, "generation-one/independent-reopen")
        extracted = engine.extract(first, root / "generation-one/extracted", root / "state", port)
        extracted_board = load(extracted).value
        self.assertEqual(compare(authored, extracted_board), ())
        self.assertEqual(extracted_board.constraints.csets, csets)
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-generation-one.brd")
        retire(root, source.parent, "retired-authored-source")
        second = engine.build(extracted, root / "generation-two/board.brd", root / "state", port)
        assert_native_state(second, "generation-two/independent-reopen")
        repeated = engine.extract(second, root / "generation-two/extracted", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(load(repeated).value.constraints.csets, csets)

    def test_isolated_physical_mode_change_preserves_native_cset_owner(self):
        native_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = native_root / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board isolated Analysis Mode/CSet owner evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        cset = CSet("POWER", "physical", (ConstraintRule("width_min", D("0.25")),))
        authored_by_mode = {}
        inventory_by_mode = {}
        native_mode_by_mode = {}
        readback_by_mode = {}

        # `allow_ts=on` is Allegro's native default and is omitted by the
        # typed reader. Compare that implicit default with one explicit mode
        # change so the CSet owner is isolated without a default-value mismatch.
        for label, authored_value, native_value in (
            ("default-on", None, "on"),
            ("explicit-off", "off", "off"),
        ):
            case_root = root / label
            case_root.mkdir(parents=True)
            modes = (
                (m.ConstraintMode("Physical", "allow_ts", authored_value),)
                if authored_value is not None
                else ()
            )
            authored = replace(
                from_data(blank(unit="mm", accuracy=4)),
                constraints=m.BoardConstraints(csets=(cset,), modes=modes),
            )
            source = write_source(authored, case_root / "authored/board.toml")
            source_guard = content_digest(source.parent)
            native = engine.build(
                source,
                case_root / "board.brd",
                case_root / "state",
                port,
            )
            self.assertEqual(content_digest(source.parent), source_guard)

            reopened = port.observe_reopened(native, case_root / "independent-reopen")
            self.assertEqual(reopened.unknowns, ())
            self.assertEqual(reopened.board.constraints.csets, (cset,))

            observed = self.assert_no_private_identity_or_state(
                native, case_root / "private-state-observation", runtime
            )
            inventory = dict(observed.inventory)
            self.assertIn("generic_constraints", inventory)
            self.assertIn("generic_constraint_modes", inventory)
            mode_groups = dict(inventory["generic_constraint_modes"])
            self.assertEqual(dict(mode_groups["Physical"])["allow_ts"], native_value)
            authored_by_mode[label] = authored
            inventory_by_mode[label] = inventory["generic_constraints"]
            native_mode_by_mode[label] = dict(mode_groups["Physical"])["allow_ts"]
            readback_by_mode[label] = reopened.board.constraints.csets
            self.assertEqual(content_digest(source.parent), source_guard)

        authored_off = authored_by_mode["explicit-off"]
        authored_default = authored_by_mode["default-on"]
        self.assertEqual(
            replace(
                authored_default,
                constraints=replace(
                    authored_default.constraints,
                    modes=authored_off.constraints.modes,
                ),
            ),
            authored_off,
        )
        self.assertEqual(native_mode_by_mode["explicit-off"], "off")
        self.assertEqual(native_mode_by_mode["default-on"], "on")
        self.assertNotEqual(
            native_mode_by_mode["explicit-off"], native_mode_by_mode["default-on"]
        )
        self.assertEqual(
            inventory_by_mode["explicit-off"], inventory_by_mode["default-on"]
        )
        self.assertEqual(
            readback_by_mode["explicit-off"], readback_by_mode["default-on"]
        )
        self.assertEqual(readback_by_mode["explicit-off"], (cset,))

    def test_documented_electrical_impedance_batch_mode_survives_generation_two(self):
        native_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = native_root / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board Electrical Impedance mode evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        modes = (
            m.ConstraintMode("Physical", "allow_ts", "off"),
            m.ConstraintMode("Spacing", "shape_shape", "off"),
            m.ConstraintMode("SameNet", "shape_shape", "on"),
            m.ConstraintMode("Electrical", "Impedance", "batch"),
        )
        csets = tuple(
            sorted(
                (
                    CSet("POWER", "physical", (ConstraintRule("width_min", D("0.25")),)),
                    CSet("CLEARANCE", "spacing", (ConstraintRule("shape_shape", D("0.25")),)),
                    CSet("LOCAL", "same_net", (ConstraintRule("shape_shape", D("0.25")),)),
                ),
                key=lambda item: (item.family, item.name),
            )
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(csets=csets, modes=modes),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)

        def assert_native_state(board_path: Path, label: str) -> None:
            observed = self.assert_no_private_identity_or_state(
                board_path, root / label, runtime
            )
            inventory = dict(observed.inventory)
            electrical_modes = dict(inventory["electrical_constraint_modes"])
            self.assertEqual(electrical_modes["Impedance"], "batch")
            decoded = board_constraints.read_state(observed, authored.units, authored)
            self.assertEqual(decoded.modes, authored.constraints.modes)
            self.assertEqual(decoded.csets, authored.constraints.csets)

        first = engine.build(source, root / "generation-one/board.brd", root / "state", port)
        assert_native_state(first, "generation-one/independent-reopen")
        extracted = engine.extract(first, root / "generation-one/extracted", root / "state", port)
        extracted_board = load(extracted).value
        self.assertEqual(compare(authored, extracted_board), ())
        self.assertEqual(extracted_board.constraints.csets, csets)
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-generation-one.brd")
        retire(root, source.parent, "retired-authored-source")
        second = engine.build(extracted, root / "generation-two/board.brd", root / "state", port)
        assert_native_state(second, "generation-two/independent-reopen")
        repeated = engine.extract(second, root / "generation-two/extracted", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(load(repeated).value.constraints.csets, csets)

    def test_electrical_relative_propagation_delay_mode_survives_generation_two(self):
        native_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = native_root / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board Electrical Relative_Propagation_Delay mode evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        mode = m.ConstraintMode("Electrical", "Relative_Propagation_Delay", "batch")
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(modes=(mode,)),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)

        def assert_native_state(board_path: Path, label: str) -> None:
            observed = self.assert_no_private_identity_or_state(
                board_path, root / label, runtime
            )
            electrical_modes = dict(dict(observed.inventory)["electrical_constraint_modes"])
            self.assertEqual(electrical_modes["Relative_Propagation_Delay"], "batch")
            decoded = board_constraints.read_state(observed, authored.units, authored)
            self.assertEqual(decoded.modes, authored.constraints.modes)
            self.assertEqual(decoded.csets, authored.constraints.csets)

        first = engine.build(source, root / "generation-one/board.brd", root / "state", port)
        assert_native_state(first, "generation-one/independent-reopen")
        extracted = engine.extract(first, root / "generation-one/extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-generation-one.brd")
        retire(root, source.parent, "retired-authored-source")
        second = engine.build(extracted, root / "generation-two/board.brd", root / "state", port)
        assert_native_state(second, "generation-two/independent-reopen")
        repeated = engine.extract(second, root / "generation-two/extracted", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())

    def test_documented_electrical_maximum_via_count_batch_mode_survives_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board Electrical Maximum_Via_Count mode evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        modes = (
            m.ConstraintMode("Physical", "allow_ts", "off"),
            m.ConstraintMode("Spacing", "shape_shape", "off"),
            m.ConstraintMode("SameNet", "shape_shape", "on"),
            m.ConstraintMode("Electrical", "Impedance", "batch"),
            m.ConstraintMode("Electrical", "Maximum_Via_Count", "batch"),
        )
        csets = tuple(
            sorted(
                (
                    CSet("POWER", "physical", (ConstraintRule("width_min", D("0.25")),)),
                    CSet("CLEARANCE", "spacing", (ConstraintRule("shape_shape", D("0.25")),)),
                    CSet("LOCAL", "same_net", (ConstraintRule("shape_shape", D("0.25")),)),
                ),
                key=lambda item: (item.family, item.name),
            )
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(csets=csets, modes=modes),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)

        def assert_native_state(board_path: Path, label: str) -> None:
            observed = self.assert_no_private_identity_or_state(
                board_path, root / label, runtime
            )
            inventory = dict(observed.inventory)
            electrical_modes = dict(inventory["electrical_constraint_modes"])
            self.assertEqual(electrical_modes["Impedance"], "batch")
            self.assertEqual(electrical_modes["Maximum_Via_Count"], "batch")
            decoded = board_constraints.read_state(observed, authored.units, authored)
            self.assertEqual(decoded.modes, authored.constraints.modes)
            self.assertEqual(decoded.csets, authored.constraints.csets)

        first = engine.build(source, root / "generation-one/board.brd", root / "state", port)
        assert_native_state(first, "generation-one/independent-reopen")
        extracted = engine.extract(first, root / "generation-one/extracted", root / "state", port)
        extracted_board = load(extracted).value
        self.assertEqual(compare(authored, extracted_board), ())
        self.assertEqual(extracted_board.constraints.csets, csets)
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-generation-one.brd")
        retire(root, source.parent, "retired-authored-source")
        second = engine.build(extracted, root / "generation-two/board.brd", root / "state", port)
        assert_native_state(second, "generation-two/independent-reopen")
        repeated = engine.extract(second, root / "generation-two/extracted", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(load(repeated).value.constraints.csets, csets)

    def test_electrical_maximum_via_count_batch_runs_the_native_net_check(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board Electrical Maximum_Via_Count DRC evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        base = via_board()
        first, second = base.routing.vias[:2]
        route = m.Route(
            "SIG_A",
            "TOP",
            D("0.2"),
            (m.RouteSegment(Line(first.at, second.at)),),
        )
        net = m.Net("SIG_A", properties=(m.Property("MAX_VIA_COUNT", 1),))
        required = (
            *BASE_FUNCTIONS,
            "axlDBFindByName",
            "axlCNSEcsetModeGet",
            "axlNetEcsetValueGet",
            "axlDRCUpdate",
            "axlDRCItem",
        )

        def build_and_probe(mode: str):
            authored = replace(
                base,
                logical=m.BoardLogical(nets=(net,)),
                routing=m.BoardRouting(
                    routes=(route,),
                    vias=(
                        replace(first, net="SIG_A"),
                        replace(second, net="SIG_A"),
                    ),
                ),
                padstacks=(base.padstacks[0],),
                constraints=m.BoardConstraints(
                    modes=(
                        m.ConstraintMode("Physical", "allow_ts", "off"),
                        m.ConstraintMode("Spacing", "shape_shape", "off"),
                        *(
                            (m.ConstraintMode("Electrical", "Maximum_Via_Count", "batch"),)
                            if mode == "batch"
                            else ()
                        ),
                    )
                ),
            )
            source = write_source(authored, root / mode / "authored/board.toml")
            native = engine.build(
                source, root / mode / "board.brd", root / mode / "state", port
            )

            observed = self.assert_no_private_identity_or_state(
                native, root / mode / "independent-reopen", runtime
            )
            inventory = dict(observed.inventory)
            electrical_modes = dict(inventory["electrical_constraint_modes"])
            generic_modes = dict(inventory["generic_constraint_modes"])
            self.assertEqual(electrical_modes["Maximum_Via_Count"], mode)
            target = next(
                item
                for item in observed.objects
                if item.attributes.get("objType") == "net"
                and item.attributes.get("name") == "SIG_A"
            )

            def belongs_to_target(item) -> bool:
                relation = item.attributes.get("net")
                return isinstance(relation, Foreign) and relation.representation == target.locator

            self.assertTrue(
                any(
                    item.attributes.get("objType") == "path"
                    and belongs_to_target(item)
                    for item in observed.objects
                ),
                "The native route must remain on the constrained Net.",
            )
            self.assertEqual(
                sum(
                    item.attributes.get("objType") == "via"
                    and belongs_to_target(item)
                    for item in observed.objects
                ),
                2,
                "Both native vias must remain on the constrained Net.",
            )

            probe = root / mode / "native-drc"
            runtime.run(
                probe,
                """
(setq pedaNet (axlDBFindByName 'net "SIG_A"))
(unless pedaNet (error "MAX_VIA_COUNT_NET_MISSING"))
(setq pedaMode (axlCNSEcsetModeGet 'Maximum_Via_Count))
(setq pedaLimit (axlNetEcsetValueGet pedaNet 'Maximum_Via_Count))
(unless pedaLimit (error "MAX_VIA_COUNT_NET_OVERRIDE_MISSING"))
(setq pedaFullDrcCount (axlDRCUpdate t))
(unless (numberp pedaFullDrcCount) (error "FULL_BATCH_DRC_RETURNED_NONCOUNT"))
(setq pedaNetDrcCount (axlDRCItem nil pedaNet))
(unless (numberp pedaNetDrcCount) (error "NET_DRC_RETURNED_NONCOUNT"))
(setq pedaNetDrcItems (axlDRCItem t pedaNet))
(setq pedaNetDrcItemCount (if pedaNetDrcItems (length pedaNetDrcItems) 0))
(setq pedaResultPort (outfile "drc-result.sexp"))
(unless pedaResultPort (error "DRC_RESULT_UNAVAILABLE"))
(fprintf pedaResultPort "(%L %L %L %L %L)\\n"
         pedaMode pedaLimit pedaFullDrcCount pedaNetDrcCount pedaNetDrcItemCount)
(close pedaResultPort)
(setq pedaItemsPort (outfile "net-drc-items.sexp"))
(unless pedaItemsPort (error "DRC_ITEMS_UNAVAILABLE"))
(fprintf pedaItemsPort "%L\\n" pedaNetDrcItems)
(close pedaItemsPort)
""",
                source=native,
                new_kind="BOARD",
                required=required,
            )
            raw_result = (probe / "drc-result.sexp").read_text(encoding="utf-8")
            result = parse(raw_result)
            self.assertIsInstance(result, tuple)
            self.assertEqual(len(result), 5)
            observed_mode, observed_limit, full_count, net_count, marker_count = result
            self.assertIn(observed_mode, (mode, Symbol(mode)))
            self.assertIn(observed_limit, ("1", 1))
            self.assertIsInstance(full_count, int)
            self.assertIsInstance(net_count, int)
            self.assertIsInstance(marker_count, int)
            (root / mode / "native-readback.json").write_text(
                json.dumps(
                    {
                        "mode": mode,
                        "native_mode": repr(observed_mode),
                        "native_net_limit": repr(observed_limit),
                        "full_batch_drc_count": full_count,
                        "net_drc_count": net_count,
                        "net_drc_marker_count": marker_count,
                        "electrical_modes": electrical_modes,
                        "generic_modes": {
                            family: dict(rows) for family, rows in generic_modes.items()
                        },
                        "net_drc_markers": (probe / "net-drc-items.sexp")
                        .read_text(encoding="utf-8")
                        .strip(),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            return full_count, net_count, marker_count, electrical_modes, generic_modes

        off_full, off_net, off_markers, off_electrical, off_generic = build_and_probe("off")
        batch_full, batch_net, batch_markers, batch_electrical, batch_generic = build_and_probe(
            "batch"
        )
        # In this 25.1 S010 profile, the batch-only result appears in the full-design
        # axlDRCUpdate(t) count but not in axlDRCItem for the Net. The paired control is
        # therefore the oracle: the native owner/value and every unrelated mode match,
        # the off design has no DRCs, and enabling this one named check adds exactly one.
        self.assertEqual(off_full, 0, "The off control must have no baseline DRC errors.")
        self.assertEqual(off_net, 0, "The off control must suppress this Net's check.")
        self.assertEqual(off_markers, 0, "The off control must return no Net DRC markers.")
        self.assertEqual(batch_net, 0)
        self.assertEqual(batch_markers, 0)
        self.assertEqual(
            {name: value for name, value in off_electrical.items() if name != "Maximum_Via_Count"},
            {
                name: value
                for name, value in batch_electrical.items()
                if name != "Maximum_Via_Count"
            },
        )
        self.assertEqual(off_generic, batch_generic)
        self.assertEqual(off_electrical["Maximum_Via_Count"], "off")
        self.assertEqual(batch_electrical["Maximum_Via_Count"], "batch")
        self.assertEqual(
            batch_full,
            1,
            "Only the batch control may add the one full-design DRC result for this check.",
        )
        self.assertEqual(
            batch_full - off_full,
            1,
            "The full batch DRC delta must be exactly one with every other native mode equal.",
        )


if __name__ == "__main__":
    unittest.main()
