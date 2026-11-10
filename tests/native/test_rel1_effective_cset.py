"""Causal native oracle for direct Net CSet versus Spacing NetClass CSet."""

import json
import os
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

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
  (let ((count (axlDRCUpdate t)))
    (unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
    (axlDBRefreshId pedaDesign)
    (list label count
          (pedaPathDrcCount "SIG_A")
          (pedaPathDrcCount "SIG_B")
          (axlCNSGetSpacing "DIRECT_SPACING" "TOP" 'line_line t)
          (axlCNSGetSpacing "CLASS_SPACING" "TOP" 'line_line t)
          (axlCNSSpacingModeGet 'line_line))))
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
(setq count (axlDRCUpdate t))
(unless (numberp count) (error "REL1_DRC_COUNT_UNAVAILABLE"))
(axlDBRefreshId (axlDBGetDesign))
(setq out (outfile "reopened-drc.sexp"))
(unless out (error "REL1_REOPEN_OUTPUT_UNAVAILABLE"))
(fprintf out "%L\n" (list count (pedaPathDrcCount "SIG_A")
                              (pedaPathDrcCount "SIG_B")))
(close out)'''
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
            ),
        )
        result = parse((run.directory / "reopened-drc.sexp").read_text(encoding="utf-8"))
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 3)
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
        self.assertEqual(reopened_drc, class_changed[1:4])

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
            }

        (root / "native-facts.json").write_text(
            json.dumps(
                {
                    "schema": "plaineda/rel1-016-causal-native-evidence/1",
                    "profile": PROFILE,
                    "initial": serialized_facts(initial),
                    "direct_cset_only_changed": serialized_facts(direct_changed),
                    "class_cset_only_changed": serialized_facts(class_changed),
                    "fresh_reopen_drc": reopened_drc,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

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


if __name__ == "__main__":
    unittest.main()
