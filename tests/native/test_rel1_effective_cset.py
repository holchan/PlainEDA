"""Causal native oracle for direct Net CSet versus Spacing NetClass CSet."""

import hashlib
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

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.geometry import Circle, Line, Point
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import parse

ROOT = Path(
    os.environ.get(
        "PLAINEDA_NATIVE_TEST_ROOT",
        str(Path(__file__).resolve().parents[2] / ".plaineda/native-tests"),
    )
)
PROFILE = "Allegro Enterprise PCB Designer Allegro 25.1-2025 S010"


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeEffectiveCSetTests(unittest.TestCase):
    def _probe(self, runtime: Runtime, board: Path, root: Path, label: str) -> tuple[object, ...]:
        code = r'''(defun pedaPathsForNet (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "REL1_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(defun pedaPathDrcCount (netName)
  (let ((paths (pedaPathsForNet netName)) (items nil))
    (unless (equal (length paths) 1) (error "REL1_ROUTE_PATH_CARDINALITY"))
    (setq items (axlDRCItem t (car paths)))
    (if items (length items) 0)))
(setq pedaDesign (axlDBGetDesign))
(defun pedaEffectiveFacts (label)
  (let ((count (axlDRCUpdate t)) (pathsA nil) (pathsB nil))
    (unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
    (axlDBRefreshId pedaDesign)
    (setq pathsA (pedaPathsForNet "SIG_A"))
    (setq pathsB (pedaPathsForNet "SIG_B"))
    (unless (and (equal (length pathsA) 1) (equal (length pathsB) 1))
      (error "REL1_ROUTE_PATH_CARDINALITY"))
    (list label count
          (pedaPathDrcCount "SIG_A")
          (pedaPathDrcCount "SIG_B")
          (axlCNSGetSpacing "DIRECT_SPACING" "TOP" 'line_line t)
          (axlCNSGetSpacing "CLASS_SPACING" "TOP" 'line_line t)
          (axlCNSSpacingModeGet 'line_line)
          (axlGetMaxSpacingCNS (car pathsA) (car pathsB))
          (axlGetMaxSpacingCNS (car pathsB) (car pathsA))))))
(setq pedaInitial (pedaEffectiveFacts "initial"))
(unless (axlCNSSetSpacing "DIRECT_SPACING" "TOP" 'line_line 0.30)
  (error "REL1_DIRECT_CSET_EDIT_FAILED"))
(axlDBRefreshId pedaDesign)
(setq pedaAfterDirect (pedaEffectiveFacts "direct_changed_only"))
(unless (axlCNSSetSpacing "CLASS_SPACING" "TOP" 'line_line 0.05)
  (error "REL1_CLASS_CSET_EDIT_FAILED"))
(axlDBRefreshId pedaDesign)
(setq pedaAfterClass (pedaEffectiveFacts "class_changed_only"))
(setq pedaOut (outfile "effective-rule-facts.sexp"))
(unless pedaOut (error "REL1_FACTS_OUTPUT_UNAVAILABLE"))
(fprintf pedaOut "%L\n" (list "rel1-016-effective-rule/1"
                                 pedaInitial pedaAfterDirect pedaAfterClass))
(close pedaOut)
(unless (axlSaveDesign ?design "edited.brd" ?noMru t ?noConfirm t)
  (error "REL1_SAVE_FAILED"))'''
        run = runtime.run(
            root / label,
            code,
            source=board,
            required=(
                *BASE_FUNCTIONS,
                "axlDBFindByName",
                "axlCNSGetSpacing",
                "axlCNSSetSpacing",
                "axlCNSSpacingModeGet",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlGetMaxSpacingCNS",
            ),
        )
        result = parse(
            (run.directory / "effective-rule-facts.sexp").read_text(encoding="utf-8")
        )
        self.assertIsInstance(result, tuple)
        self.assertEqual(result[0], "rel1-016-effective-rule/1")
        return result

    def _recalculate(self, runtime: Runtime, board: Path, root: Path, label: str) -> tuple:
        code = r'''(defun pedaPathsForNet (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "REL1_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(defun pedaPathDrcCount (netName)
  (let ((paths (pedaPathsForNet netName)) (items nil))
    (unless (equal (length paths) 1) (error "REL1_ROUTE_PATH_CARDINALITY"))
    (setq items (axlDRCItem t (car paths)))
    (if items (length items) 0)))
(let ((count (axlDRCUpdate t)) (pathsA nil) (pathsB nil))
  (unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
  (axlDBRefreshId (axlDBGetDesign))
  (setq pathsA (pedaPathsForNet "SIG_A"))
  (setq pathsB (pedaPathsForNet "SIG_B"))
  (unless (and (equal (length pathsA) 1) (equal (length pathsB) 1))
    (error "REL1_ROUTE_PATH_CARDINALITY"))
  (setq out (outfile "reopened-drc.sexp"))
  (unless out (error "REL1_REOPEN_OUTPUT_UNAVAILABLE"))
  (fprintf out "%L\n" (list count (pedaPathDrcCount "SIG_A")
                                (pedaPathDrcCount "SIG_B")
                                (axlGetMaxSpacingCNS (car pathsA) (car pathsB))
                                (axlGetMaxSpacingCNS (car pathsB) (car pathsA))))
  (close out))'''
        run = runtime.run(
            root / label,
            code,
            source=board,
            required=(
                *BASE_FUNCTIONS,
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlGetMaxSpacingCNS",
            ),
        )
        result = parse((run.directory / "reopened-drc.sexp").read_text(encoding="utf-8"))
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 5)
        return result

    def test_effective_rule_is_causal_and_survives_source_only_generation_two(self):
        root = ROOT / str(uuid4())
        root.mkdir(parents=True)
        print(f"REL1-016 effective CSet causal evidence: {root}", flush=True)
        base = from_data(blank(unit="mm", accuracy=4))
        authored = replace(
            base,
            technology=m.BoardTechnology(layers=(m.Layer("TOP"), m.Layer("BOTTOM"))),
            copper=m.BoardCopper(
                (
                    m.CopperShape("SIG_A", "TOP", Circle(Point(D("10"), D("10")), D("0.10"))),
                    m.CopperShape(
                        "SIG_B", "TOP", Circle(Point(D("10"), D("10.30")), D("0.10"))
                    ),
                )
            ),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "SIG_A",
                        classes=m.NetClassMemberships(spacing="SIGNALS"),
                        csets=m.NetCSetAssignments(spacing="DIRECT_SPACING"),
                    ),
                    m.Net("SIG_B", classes=m.NetClassMemberships(spacing="SIGNALS")),
                )
            ),
            routing=m.BoardRouting(
                routes=(
                    m.Route(
                        "SIG_A",
                        "TOP",
                        D("0.20"),
                        (m.RouteSegment(Line(Point(D("10"), D("10")), Point(D("20"), D("10")))),),
                    ),
                    m.Route(
                        "SIG_B",
                        "TOP",
                        D("0.20"),
                        (
                            m.RouteSegment(
                                Line(Point(D("10"), D("10.30")), Point(D("20"), D("10.30")))
                            ),
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet("CLASS_SPACING", "spacing", (ConstraintRule("line_line", D("0.30")),)),
                    CSet("DIRECT_SPACING", "spacing", (ConstraintRule("line_line", D("0.05")),)),
                ),
                modes=(m.ConstraintMode("Spacing", "shape_shape", "off"),),
                net_classes=(m.NetClass("SIGNALS", m.NetClassDomain.SPACING, "CLASS_SPACING"),),
            ),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(authored_source, root / "first.brd", root / "state-one", port)
        before = port.observe_reopened(first, root / "first-independent-reopen")
        self.assertEqual(before.unknowns, ())
        self.assertEqual(compare(authored, before.board), ())

        causal = self._probe(runtime, first, root, "causal-edit")
        initial, direct_changed, class_changed = causal[1:]
        self.assertIsInstance(initial, tuple)
        self.assertIsInstance(direct_changed, tuple)
        self.assertIsInstance(class_changed, tuple)
        self.assertEqual(len(initial), 9)
        self.assertEqual(len(direct_changed), 9)
        self.assertEqual(len(class_changed), 9)
        # The direct owner must change the native DRC result; changing only the
        # class-owned CSet afterward must leave that result unchanged.
        self.assertNotEqual(initial[1:4], direct_changed[1:4])
        self.assertEqual(direct_changed[1:4], class_changed[1:4])
        self.assertEqual(initial[4], "0.05 MM")
        self.assertEqual(initial[5], "0.3 MM")
        self.assertEqual(initial[6].name.casefold(), "on")
        self.assertEqual(direct_changed[4], "0.3 MM")
        self.assertEqual(direct_changed[5], "0.3 MM")
        self.assertEqual(class_changed[4], "0.3 MM")
        self.assertEqual(class_changed[5], "0.05 MM")

        expected = replace(
            authored,
            constraints=replace(
                authored.constraints,
                csets=(
                    CSet(
                        "CLASS_SPACING",
                        "spacing",
                        layers=(
                            CSetLayerGroup(("TOP",), (ConstraintRule("line_line", D("0.05")),)),
                            CSetLayerGroup(("BOTTOM",), (ConstraintRule("line_line", D("0.30")),)),
                        ),
                    ),
                    CSet(
                        "DIRECT_SPACING",
                        "spacing",
                        layers=(
                            CSetLayerGroup(("TOP",), (ConstraintRule("line_line", D("0.30")),)),
                            CSetLayerGroup(("BOTTOM",), (ConstraintRule("line_line", D("0.05")),)),
                        ),
                    ),
                ),
            ),
        )
        edited = root / "causal-edit" / "edited.brd"
        reopened = port.observe_reopened(edited, root / "edited-independent-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(expected, reopened.board), ())
        reopened_drc = self._recalculate(runtime, edited, root, "edited-reopen-drc")
        self.assertEqual(reopened_drc[:3], class_changed[1:4])
        self.assertEqual(reopened_drc[3], class_changed[7])
        self.assertEqual(reopened_drc[4], class_changed[8])

        extracted = engine.extract(edited, root / "generation-one-source", root / "state-one", port)
        self.assertEqual(compare(expected, load(extracted).value), ())

        def serialized_facts(row: tuple) -> dict[str, object]:
            return {
                "stage": row[0],
                "total_drc_items": row[1],
                "sig_a_drc_items": row[2],
                "sig_b_drc_items": row[3],
                "direct_cset_line_line": row[4],
                "class_cset_line_line": row[5],
                "line_line_mode": row[6].name,
                "effective_spacing_forward": [str(value) for value in row[7]],
                "effective_spacing_reverse": [str(value) for value in row[8]],
            }

        first.rename(root / "retired-first.brd")
        edited.rename(root / "retired-edited.brd")
        authored_source.parent.rename(root / "retired-authored-source")
        second = engine.build(extracted, root / "second.brd", root / "state-two", port)
        second_reopen = port.observe_reopened(second, root / "second-independent-reopen")
        self.assertEqual(second_reopen.unknowns, ())
        self.assertEqual(compare(expected, second_reopen.board), ())
        second_drc = self._recalculate(runtime, second, root, "generation-two-drc")
        self.assertEqual(second_drc, reopened_drc)
        repeated = engine.extract(second, root / "generation-two-source", root / "state-two", port)
        self.assertEqual(compare(expected, load(repeated).value), ())

        def serialized_reopened_facts(row: tuple) -> dict[str, object]:
            return {
                "total_drc_items": row[0],
                "sig_a_drc_items": row[1],
                "sig_b_drc_items": row[2],
                "effective_spacing_forward": [str(value) for value in row[3]],
                "effective_spacing_reverse": [str(value) for value in row[4]],
            }

        (root / "native-facts.json").write_text(
            json.dumps(
                {
                    "schema": "plaineda/rel1-016-causal-native-evidence/1",
                    "profile": PROFILE,
                    "initial": serialized_facts(initial),
                    "direct_cset_only_changed": serialized_facts(direct_changed),
                    "class_cset_only_changed": serialized_facts(class_changed),
                    "fresh_reopen": serialized_reopened_facts(reopened_drc),
                    "generation_two_reopen": serialized_reopened_facts(second_drc),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def test_removing_direct_assignment_reveals_class_cset_after_reopen(self):
        """A removed direct owner falls back to the retained class-owned CSet."""
        root = ROOT / str(uuid4())
        root.mkdir(parents=True)
        print(f"REL1-016 direct-removal fallback evidence: {root}", flush=True)
        base = from_data(blank(unit="mm", accuracy=4))
        authored = replace(
            base,
            technology=m.BoardTechnology(layers=(m.Layer("TOP"), m.Layer("BOTTOM"))),
            copper=m.BoardCopper(
                (
                    m.CopperShape("SIG_A", "TOP", Circle(Point(D("10"), D("10")), D("0.10"))),
                    m.CopperShape(
                        "SIG_B", "TOP", Circle(Point(D("10"), D("10.30")), D("0.10"))
                    ),
                )
            ),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "SIG_A",
                        classes=m.NetClassMemberships(spacing="SIGNALS"),
                        csets=m.NetCSetAssignments(spacing="DIRECT_SPACING"),
                    ),
                    m.Net("SIG_B", classes=m.NetClassMemberships(spacing="SIGNALS")),
                )
            ),
            routing=m.BoardRouting(
                routes=(
                    m.Route(
                        "SIG_A",
                        "TOP",
                        D("0.20"),
                        (m.RouteSegment(Line(Point(D("10"), D("10")), Point(D("20"), D("10")))),),
                    ),
                    m.Route(
                        "SIG_B",
                        "TOP",
                        D("0.20"),
                        (
                            m.RouteSegment(
                                Line(Point(D("10"), D("10.30")), Point(D("20"), D("10.30")))
                            ),
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet("CLASS_SPACING", "spacing", (ConstraintRule("line_line", D("0.30")),)),
                    CSet("DIRECT_SPACING", "spacing", (ConstraintRule("line_line", D("0.05")),)),
                ),
                modes=(m.ConstraintMode("Spacing", "shape_shape", "off"),),
                net_classes=(m.NetClass("SIGNALS", m.NetClassDomain.SPACING, "CLASS_SPACING"),),
            ),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(authored_source, root / "first.brd", root / "state-one", port)
        before = port.observe_reopened(first, root / "first-independent-reopen")
        self.assertEqual(before.unknowns, ())
        self.assertEqual(compare(authored, before.board), ())

        edit = r'''(defun pedaPathsForNet (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "REL1_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(defun pedaFacts (label)
  (let ((pathsA (pedaPathsForNet "SIG_A")) (pathsB (pedaPathsForNet "SIG_B"))
        (count nil) (itemsA nil) (itemsB nil) (effective nil) (reverseEffective nil))
    (unless (and (equal (length pathsA) 1) (equal (length pathsB) 1))
      (error "REL1_ROUTE_PATH_CARDINALITY"))
    (setq count (axlDRCUpdate t))
    (unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
    (axlDBRefreshId (axlDBGetDesign))
    (setq pathsA (pedaPathsForNet "SIG_A"))
    (setq pathsB (pedaPathsForNet "SIG_B"))
    (setq itemsA (axlDRCItem t (car pathsA)))
    (setq itemsB (axlDRCItem t (car pathsB)))
    (setq effective (axlGetMaxSpacingCNS (car pathsA) (car pathsB)))
    (setq reverseEffective (axlGetMaxSpacingCNS (car pathsB) (car pathsA)))
    (list label count (if itemsA (length itemsA) 0) (if itemsB (length itemsB) 0)
          effective reverseEffective)))
(setq pedaDesign (axlDBGetDesign))
(setq pedaBefore (pedaFacts "direct-assigned"))
(setq pedaNet (axlDBFindByName 'net "SIG_A"))
(unless pedaNet (error "REL1_NET_MISSING"))
(unless (axlDBDeleteProp (list pedaNet) (list "SPACING_CONSTRAINT_SET"))
  (error "REL1_DIRECT_CSET_DELETE_FAILED"))
(axlDBRefreshId pedaDesign)
(setq pedaAfterRemoval (pedaFacts "direct-removed"))
(setq pedaOut (outfile "direct-removal-facts.sexp"))
(unless pedaOut (error "REL1_FACTS_OUTPUT_UNAVAILABLE"))
(fprintf pedaOut "%L\n" (list "rel1-016-direct-removal/1" pedaBefore pedaAfterRemoval))
(close pedaOut)
(unless (axlSaveDesign ?design "class-fallback.brd" ?noMru t ?noConfirm t)
  (error "REL1_SAVE_FAILED"))'''
        run = runtime.run(
            root / "remove-direct-assignment",
            edit,
            source=first,
            required=(
                *BASE_FUNCTIONS,
                "axlDBFindByName",
                "axlDBDeleteProp",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlGetMaxSpacingCNS",
            ),
        )
        facts = parse(
            (run.directory / "direct-removal-facts.sexp").read_text(encoding="utf-8")
        )
        self.assertIsInstance(facts, tuple)
        self.assertEqual(facts[0], "rel1-016-direct-removal/1")
        self.assertEqual(len(facts), 3)
        before_facts, removed_facts = facts[1:]
        self.assertEqual(before_facts[0], "direct-assigned")
        self.assertEqual(before_facts[4], before_facts[5])
        self.assertEqual(before_facts[4][0], D("0.05"))
        self.assertEqual(before_facts[4][2], "DIRECT_SPACING")
        self.assertEqual(removed_facts[0], "direct-removed")
        self.assertEqual(removed_facts[4], removed_facts[5])
        self.assertNotEqual(before_facts[4], removed_facts[4])
        self.assertEqual(removed_facts[4][0], D("0.3"))
        self.assertEqual(removed_facts[4][2], "CLASS_SPACING")
        self.assertEqual(removed_facts[4], removed_facts[5])
        self.assertNotEqual(before_facts[1:4], removed_facts[1:4])

        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                nets=(
                    replace(
                        authored.logical.nets[0],
                        csets=m.NetCSetAssignments(),
                    ),
                    authored.logical.nets[1],
                ),
            ),
        )
        edited = root / "remove-direct-assignment" / "class-fallback.brd"
        reopened = port.observe_reopened(edited, root / "class-fallback-independent-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(expected, reopened.board), ())
        self.assertEqual(
            reopened.board.logical.nets[0].classes.spacing,
            "SIGNALS",
            "Removing the direct assignment must retain the class membership.",
        )
        self.assertEqual(reopened.board.logical.nets[0].csets.spacing, "")

        reopened_code = r'''(defun pedaPathsForNet (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "REL1_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(let ((pathsA (pedaPathsForNet "SIG_A")) (pathsB (pedaPathsForNet "SIG_B"))
      (count nil) (itemsA nil) (itemsB nil) (effective nil) (reverseEffective nil))
  (unless (and (equal (length pathsA) 1) (equal (length pathsB) 1))
    (error "REL1_ROUTE_PATH_CARDINALITY"))
  (setq count (axlDRCUpdate t))
  (unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
  (axlDBRefreshId (axlDBGetDesign))
  (setq pathsA (pedaPathsForNet "SIG_A"))
  (setq pathsB (pedaPathsForNet "SIG_B"))
  (setq itemsA (axlDRCItem t (car pathsA)))
  (setq itemsB (axlDRCItem t (car pathsB)))
  (setq effective (axlGetMaxSpacingCNS (car pathsA) (car pathsB)))
  (setq reverseEffective (axlGetMaxSpacingCNS (car pathsB) (car pathsA)))
  (setq out (outfile "reopened-class-fallback.sexp"))
  (unless out (error "REL1_REOPEN_OUTPUT_UNAVAILABLE"))
  (fprintf out "%L\n" (list "rel1-016-direct-removal-reopen/1" count
                                (if itemsA (length itemsA) 0)
                                (if itemsB (length itemsB) 0)
                                effective reverseEffective))
  (close out))'''
        reopened_run = runtime.run(
            root / "query-independent-reopen",
            reopened_code,
            source=edited,
            required=(
                *BASE_FUNCTIONS,
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlGetMaxSpacingCNS",
            ),
        )
        reopened_facts = parse(
            (reopened_run.directory / "reopened-class-fallback.sexp").read_text(
                encoding="utf-8"
            )
        )
        self.assertIsInstance(reopened_facts, tuple)
        self.assertEqual(reopened_facts[0], "rel1-016-direct-removal-reopen/1")
        self.assertEqual(reopened_facts[4][0], D("0.3"))
        self.assertEqual(reopened_facts[4][2], "CLASS_SPACING")
        self.assertEqual(reopened_facts[4], reopened_facts[5])
        self.assertEqual(reopened_facts[1:4], removed_facts[1:4])
        print(
            "REL1_016_DIRECT_REMOVAL="
            + json.dumps(
                {
                    "profile": PROFILE,
                    "initial": [str(value) for value in before_facts],
                    "after_removal": [str(value) for value in removed_facts],
                    "after_independent_reopen": [str(value) for value in reopened_facts],
                    "saved_board": str(edited),
                },
                sort_keys=True,
            ),
            flush=True,
        )

    def test_equal_direct_and_class_values_keep_owner_visible_after_removal_reopen(self):
        """Equal authored values still distinguish assignment ownership from effect."""
        root = ROOT / str(uuid4())
        root.mkdir(parents=True)
        print(f"REL1-016 equal-value direct-removal evidence: {root}", flush=True)
        base = from_data(blank(unit="mm", accuracy=4))
        authored = replace(
            base,
            technology=m.BoardTechnology(layers=(m.Layer("TOP"), m.Layer("BOTTOM"))),
            copper=m.BoardCopper(
                (
                    m.CopperShape("SIG_A", "TOP", Circle(Point(D("10"), D("10")), D("0.10"))),
                    m.CopperShape(
                        "SIG_B", "TOP", Circle(Point(D("10"), D("10.30")), D("0.10"))
                    ),
                )
            ),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "SIG_A",
                        classes=m.NetClassMemberships(spacing="SIGNALS"),
                        csets=m.NetCSetAssignments(spacing="DIRECT_SPACING"),
                    ),
                    m.Net("SIG_B", classes=m.NetClassMemberships(spacing="SIGNALS")),
                )
            ),
            routing=m.BoardRouting(
                routes=(
                    m.Route(
                        "SIG_A",
                        "TOP",
                        D("0.20"),
                        (m.RouteSegment(Line(Point(D("10"), D("10")), Point(D("20"), D("10")))),),
                    ),
                    m.Route(
                        "SIG_B",
                        "TOP",
                        D("0.20"),
                        (
                            m.RouteSegment(
                                Line(Point(D("10"), D("10.30")), Point(D("20"), D("10.30")))
                            ),
                        ),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet("CLASS_SPACING", "spacing", (ConstraintRule("line_line", D("0.30")),)),
                    CSet("DIRECT_SPACING", "spacing", (ConstraintRule("line_line", D("0.30")),)),
                ),
                modes=(m.ConstraintMode("Spacing", "shape_shape", "off"),),
                net_classes=(m.NetClass("SIGNALS", m.NetClassDomain.SPACING, "CLASS_SPACING"),),
            ),
        )
        authored_source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(authored_source, root / "first.brd", root / "state-one", port)
        before = port.observe_reopened(first, root / "first-independent-reopen")
        self.assertEqual(before.unknowns, ())
        self.assertEqual(compare(authored, before.board), ())
        self.assertEqual(before.board.logical.nets[0].csets.spacing, "DIRECT_SPACING")
        self.assertEqual(before.board.logical.nets[0].classes.spacing, "SIGNALS")

        edit = r'''(defun pedaPathsForNet (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "REL1_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(defun pedaFacts (label)
  (let ((pathsA (pedaPathsForNet "SIG_A")) (pathsB (pedaPathsForNet "SIG_B"))
        (count nil) (itemsA nil) (itemsB nil)
        (effective nil) (reverseEffective nil))
    (unless (and (equal (length pathsA) 1) (equal (length pathsB) 1))
      (error "REL1_ROUTE_PATH_CARDINALITY"))
    (setq count (axlDRCUpdate t))
    (unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
    (axlDBRefreshId (axlDBGetDesign))
    (setq pathsA (pedaPathsForNet "SIG_A"))
    (setq pathsB (pedaPathsForNet "SIG_B"))
    (setq itemsA (axlDRCItem t (car pathsA)))
    (setq itemsB (axlDRCItem t (car pathsB)))
    (setq effective (axlGetMaxSpacingCNS (car pathsA) (car pathsB)))
    (setq reverseEffective (axlGetMaxSpacingCNS (car pathsB) (car pathsA)))
    (list label count (if itemsA (length itemsA) 0) (if itemsB (length itemsB) 0)
          effective reverseEffective)))
(setq pedaDesign (axlDBGetDesign))
(setq pedaBefore (pedaFacts "equal-values-direct-assigned"))
(setq pedaNet (axlDBFindByName 'net "SIG_A"))
(unless pedaNet (error "REL1_NET_MISSING"))
(unless (axlDBDeleteProp (list pedaNet) (list "SPACING_CONSTRAINT_SET"))
  (error "REL1_DIRECT_CSET_DELETE_FAILED"))
(axlDBRefreshId pedaDesign)
(setq pedaAfterRemoval (pedaFacts "equal-values-direct-removed"))
(setq pedaOut (outfile "equal-direct-removal-facts.sexp"))
(unless pedaOut (error "REL1_FACTS_OUTPUT_UNAVAILABLE"))
(fprintf pedaOut "%L\n" (list "rel1-016-equal-direct-removal/1"
                                 pedaBefore pedaAfterRemoval))
(close pedaOut)
(unless (axlSaveDesign ?design "class-fallback-equal.brd" ?noMru t ?noConfirm t)
  (error "REL1_SAVE_FAILED"))'''
        run = runtime.run(
            root / "remove-equal-direct-assignment",
            edit,
            source=first,
            required=(
                *BASE_FUNCTIONS,
                "axlDBFindByName",
                "axlDBGetProperties",
                "axlDBDeleteProp",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlGetMaxSpacingCNS",
            ),
        )
        facts = parse(
            (run.directory / "equal-direct-removal-facts.sexp").read_text(encoding="utf-8")
        )
        self.assertIsInstance(facts, tuple)
        self.assertEqual(facts[0], "rel1-016-equal-direct-removal/1")
        self.assertEqual(len(facts), 3)
        before_facts, removed_facts = facts[1:]
        self.assertEqual(before_facts[0], "equal-values-direct-assigned")
        self.assertEqual(before_facts[4], before_facts[5])
        self.assertEqual(before_facts[4][0], D("0.3"))
        self.assertEqual(before_facts[4][2], "DIRECT_SPACING")
        self.assertEqual(removed_facts[0], "equal-values-direct-removed")
        self.assertEqual(before_facts[1:4], removed_facts[1:4])
        self.assertEqual(removed_facts[4], removed_facts[5])
        self.assertEqual(removed_facts[4][0], D("0.3"))
        self.assertEqual(removed_facts[4][2], "CLASS_SPACING")

        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                nets=(
                    replace(authored.logical.nets[0], csets=m.NetCSetAssignments()),
                    authored.logical.nets[1],
                ),
            ),
        )
        edited = root / "remove-equal-direct-assignment" / "class-fallback-equal.brd"
        reopened = port.observe_reopened(edited, root / "class-fallback-equal-independent-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(expected, reopened.board), ())
        self.assertEqual(reopened.board.logical.nets[0].csets.spacing, "")
        self.assertEqual(reopened.board.logical.nets[0].classes.spacing, "SIGNALS")

        reopened_code = r'''(defun pedaPathsForNet (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "REL1_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(let ((pathsA (pedaPathsForNet "SIG_A")) (pathsB (pedaPathsForNet "SIG_B"))
      (count nil) (itemsA nil) (itemsB nil)
      (effective nil) (reverseEffective nil))
  (unless (and (equal (length pathsA) 1) (equal (length pathsB) 1))
    (error "REL1_ROUTE_PATH_CARDINALITY"))
  (setq count (axlDRCUpdate t))
  (unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
  (axlDBRefreshId (axlDBGetDesign))
  (setq pathsA (pedaPathsForNet "SIG_A"))
  (setq pathsB (pedaPathsForNet "SIG_B"))
  (setq itemsA (axlDRCItem t (car pathsA)))
  (setq itemsB (axlDRCItem t (car pathsB)))
  (setq effective (axlGetMaxSpacingCNS (car pathsA) (car pathsB)))
  (setq reverseEffective (axlGetMaxSpacingCNS (car pathsB) (car pathsA)))
  (setq out (outfile "equal-reopened-facts.sexp"))
  (unless out (error "REL1_REOPEN_OUTPUT_UNAVAILABLE"))
  (fprintf out "%L\n" (list "rel1-016-equal-direct-removal-reopen/1"
                              count (if itemsA (length itemsA) 0)
                              (if itemsB (length itemsB) 0)
                              effective reverseEffective))
  (close out))'''
        reopened_run = runtime.run(
            root / "query-equal-independent-reopen",
            reopened_code,
            source=edited,
            required=(
                *BASE_FUNCTIONS,
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlGetMaxSpacingCNS",
            ),
        )
        reopened_facts = parse(
            (reopened_run.directory / "equal-reopened-facts.sexp").read_text(encoding="utf-8")
        )
        self.assertIsInstance(reopened_facts, tuple)
        self.assertEqual(reopened_facts[0], "rel1-016-equal-direct-removal-reopen/1")
        self.assertEqual(reopened_facts[1:4], removed_facts[1:4])
        self.assertEqual(reopened_facts[4], reopened_facts[5])
        self.assertEqual(reopened_facts[4][0], D("0.3"))
        self.assertEqual(reopened_facts[4][2], "CLASS_SPACING")
        def sha256(path: Path) -> str:
            return hashlib.sha256(path.read_bytes()).hexdigest()

        print(
            "REL1_016_EQUAL_DIRECT_REMOVAL="
            + json.dumps(
                {
                    "profile": PROFILE,
                    "initial": [str(value) for value in before_facts],
                    "after_removal": [str(value) for value in removed_facts],
                    "after_independent_reopen": [str(value) for value in reopened_facts],
                    "authored_source_sha256": sha256(authored_source),
                    "initial_board_sha256": sha256(first),
                    "edited_board_sha256": sha256(edited),
                    "saved_board": str(edited),
                },
                sort_keys=True,
            ),
            flush=True,
        )


if __name__ == "__main__":
    unittest.main()
