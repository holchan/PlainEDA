"""Region ownership and Region-Class CSet survive source-only generation two."""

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

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe as observe_board
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.geometry_reader import read as read_geometry
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import Symbol, parse
from tests.fixtures.board_vias import via_board
from tests.native.test_board import retire

REGION_LAYER = "CONSTRAINT REGION/OUTER_LAYERS"
def _native_root(name: str) -> Path:
    configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
    base = Path(configured) if configured else Path(os.environ["TEMP"]) / "plaineda-native-tests"
    root = base / name / str(uuid4())
    root.mkdir(parents=True)
    return root


def _region_board() -> m.Board:
    points = (
        Point(D("100"), D("100")),
        Point(D("200"), D("100")),
        Point(D("200"), D("200")),
        Point(D("100"), D("200")),
    )
    boundary = GeometryPath(
        tuple(
            Line(start, end) for start, end in zip(points, (*points[1:], points[0]), strict=True)
        ),
        closed=True,
    )
    return replace(
        source.from_data(source.blank(unit="mm", accuracy=4)),
        logical=m.BoardLogical(
            nets=(m.Net("N_POWER", classes=m.NetClassMemberships(physical="POWER")),)
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "REGION_PHYSICAL",
                    "physical",
                    (ConstraintRule("width_min", D("0.20")),),
                ),
            ),
            net_classes=(m.NetClass("POWER", m.NetClassDomain.PHYSICAL),),
            regions=(
                m.Region(
                    "REGION_A",
                    boundary,
                    (REGION_LAYER,),
                    (m.RegionClassRule(m.NetClassDomain.PHYSICAL, "POWER", "REGION_PHYSICAL"),),
                ),
            ),
        ),
    )


def _two_region_geometry_board() -> m.Board:
    from tests.unit.test_board_regions import two_region_board

    return two_region_board()


def _two_region_class_board() -> m.Board:
    from tests.unit.test_board_regions import two_region_board

    return two_region_board(region_class_relations=True)


def _spacing_region_class_board() -> m.Board:
    base = source.from_data(source.blank(unit="mm", accuracy=4))

    def boundary(offset: D) -> GeometryPath:
        points = (
            Point(D("100") + offset, D("100")),
            Point(D("200") + offset, D("100")),
            Point(D("200") + offset, D("200")),
            Point(D("100") + offset, D("200")),
        )
        return GeometryPath(
            tuple(
                Line(start, end)
                for start, end in zip(points, (*points[1:], points[0]), strict=True)
            ),
            closed=True,
        )

    return replace(
        base,
        logical=m.BoardLogical(
            nets=(
                m.Net("NET_SPACING", classes=m.NetClassMemberships(spacing="CLASS_SPACING")),
                m.Net("NET_SAME_NET", classes=m.NetClassMemberships(spacing="CLASS_SAME_NET")),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "REGION_SPACING",
                    "spacing",
                    (ConstraintRule("shape_shape", D("0.20")),),
                ),
                CSet(
                    "REGION_SAME_NET",
                    "same_net",
                    (ConstraintRule("shape_shape", D("0.15")),),
                ),
            ),
            net_classes=(
                m.NetClass("CLASS_SPACING", m.NetClassDomain.SPACING),
                m.NetClass("CLASS_SAME_NET", m.NetClassDomain.SPACING),
            ),
            regions=(
                m.Region(
                    "REGION_SPACING",
                    boundary(D("0")),
                    (REGION_LAYER,),
                    (
                        m.RegionClassRule(
                            m.NetClassDomain.SPACING, "CLASS_SPACING", "REGION_SPACING"
                        ),
                    ),
                ),
                m.Region(
                    "REGION_SAME_NET",
                    boundary(D("300")),
                    (REGION_LAYER,),
                    (
                        m.RegionClassRule(
                            m.NetClassDomain.SPACING, "CLASS_SAME_NET", "REGION_SAME_NET"
                        ),
                    ),
                ),
            ),
        ),
    )


def _spatial_region_board() -> m.Board:
    base = via_board()
    inside_start, inside_end = Point(D("5"), D("10")), Point(D("15"), D("10"))
    outside_start, outside_end = Point(D("50"), D("20")), Point(D("60"), D("20"))
    moved_start, moved_end = Point(D("25"), D("25")), Point(D("35"), D("25"))
    corners = (
        Point(D("0"), D("0")),
        Point(D("40"), D("0")),
        Point(D("40"), D("40")),
        Point(D("0"), D("40")),
    )
    boundary = GeometryPath(
        tuple(
            Line(start, end) for start, end in zip(corners, (*corners[1:], corners[0]), strict=True)
        ),
        closed=True,
    )
    anchors = tuple(
        m.CopperShape(net, "TOP", Circle(point, D("0.15")))
        for net, points in (
            ("SIG_IN", (inside_start, inside_end)),
            ("SIG_OUT", (outside_start, outside_end, moved_start, moved_end)),
        )
        for point in points
    )
    return replace(
        source.from_data(source.blank(unit="mm", accuracy=4)),
        technology=base.technology,
        logical=m.BoardLogical(
            nets=(
                m.Net("SIG_IN", classes=m.NetClassMemberships(physical="POWER")),
                m.Net("SIG_OUT", classes=m.NetClassMemberships(physical="POWER")),
            )
        ),
        copper=m.BoardCopper(anchors),
        routing=m.BoardRouting(
            routes=(
                m.Route(
                    "SIG_IN",
                    "TOP",
                    D("0.3"),
                    (m.RouteSegment(Line(inside_start, inside_end)),),
                ),
                m.Route(
                    "SIG_OUT",
                    "TOP",
                    D("0.3"),
                    (m.RouteSegment(Line(outside_start, outside_end)),),
                ),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet("GLOBAL_PHYSICAL", "physical", (ConstraintRule("width_min", D("0.2")),)),
                CSet("REGION_PHYSICAL", "physical", (ConstraintRule("width_min", D("0.4")),)),
            ),
            net_classes=(m.NetClass("POWER", m.NetClassDomain.PHYSICAL, "GLOBAL_PHYSICAL"),),
            regions=(
                m.Region(
                    "REGION_A",
                    boundary,
                    (REGION_LAYER,),
                    (m.RegionClassRule(m.NetClassDomain.PHYSICAL, "POWER", "REGION_PHYSICAL"),),
                ),
            ),
        ),
    )


_SPATIAL_PATH_FACTS = r"""(defun pedaPathsFor (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "TASK136_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(defun pedaPathFor (netName)
  (let ((paths (pedaPathsFor netName)))
    (unless (equal (length paths) 1) (error "TASK136_ROUTE_PATH_CARDINALITY"))
    (car paths)))
(defun pedaPathFacts (netName)
  (let ((paths (pedaPathsFor netName)) (path nil) (segments nil) (seg nil)
        (items nil) (markers nil) (item nil) (rows nil))
    (foreach path paths
      (setq segments nil)
      (setq markers nil)
      (foreach seg path->segments
        (setq segments (cons (list seg->objType seg->startEnd seg->width) segments)))
      (setq items (axlDRCItem t path))
      (foreach item items
        (setq markers
          (cons (list item->name item->source item->type item->actual item->expected item->xy)
                markers)))
      (setq rows
        (cons (list path->isSameWidth (reverse segments)
                    (if items (length items) 0) (reverse markers))
              rows)))
    (list netName (length paths) (reverse rows))))"""

_SPATIAL_MOVE_AND_REFRESH = (
    _SPATIAL_PATH_FACTS
    + r"""(setq design (axlDBGetDesign))
(setq mode (axlCNSPhysicalModeGet 'width_min))
(setq globalWidth (axlCNSGetPhysical "GLOBAL_PHYSICAL" "TOP" 'width_min))
(setq regionWidth (axlCNSGetPhysical "REGION_PHYSICAL" "TOP" 'width_min))
(setq region (car (setof r design->region (equal r->name "REGION_A"))))
(setq tables (axlCnsClassTableFind 'classRegion))
(unless (and region tables (equal (length tables) 1)) (error "TASK136_OWNER_MISSING"))
(setq table (car tables))
(setq owner (list table->netclass1->name table->region->name table->physical))
(setq modeOnBefore (axlCNSPhysicalModeGet 'width_min))
(setq drcBefore (axlDRCUpdate t))
(axlDBRefreshId design)
(setq insideBefore (pedaPathFacts "SIG_IN"))
(setq outsideBefore (pedaPathFacts "SIG_OUT"))
(unless (axlCNSPhysicalModeSet 'width_min 'off) (error "TASK136_WIDTH_MIN_OFF_FAILED"))
(setq modeOff (axlCNSPhysicalModeGet 'width_min))
(setq drcOff (axlDRCUpdate t))
(axlDBRefreshId design)
(setq insideOff (pedaPathFacts "SIG_IN"))
(setq outsideOff (pedaPathFacts "SIG_OUT"))
(unless (axlCNSPhysicalModeSet 'width_min 'on) (error "TASK136_WIDTH_MIN_ON_FAILED"))
(setq modeOnAfter (axlCNSPhysicalModeGet 'width_min))
(setq drcOnAfter (axlDRCUpdate t))
(axlDBRefreshId design)
(setq insideOnAfter (pedaPathFacts "SIG_IN"))
(setq outsideOnAfter (pedaPathFacts "SIG_OUT"))
(setq outsidePath (pedaPathFor "SIG_OUT"))
(setq outsideSegs outsidePath->segments)
(unless (equal (length outsideSegs) 1) (error "TASK136_SEGMENT_CARDINALITY"))
(unless (axlTransformObject (car outsideSegs) ?move (list -25 5))
  (error "TASK136_SEGMENT_MOVE_FAILED"))
(axlDBRefreshId design)
(setq movedBeforeRefresh (pedaPathFacts "SIG_OUT"))
(setq drcAfterMove (axlDRCUpdate t))
(axlDBRefreshId design)
(setq insideAfterMove (pedaPathFacts "SIG_IN"))
(setq outsideAfterMove (pedaPathFacts "SIG_OUT"))
(setq facts
  (list "task136-region-spatial-refresh/1"
        (list "width_min_mode" mode)
        (list "global_width_min" globalWidth)
        (list "region_width_min" regionWidth)
        (list "region_class_owner" owner)
        (list "width_min_on_baseline" modeOnBefore drcBefore insideBefore outsideBefore)
        (list "width_min_off_control" modeOff drcOff insideOff outsideOff)
        (list "width_min_on_restored" modeOnAfter drcOnAfter insideOnAfter outsideOnAfter)
        (list "after_move_before_refresh" movedBeforeRefresh)
        (list "after_move_refresh" drcAfterMove insideAfterMove outsideAfterMove)))
(setq out (outfile "native-facts.sexp"))
(unless out (error "TASK136_FACTS_CREATE_FAILED"))
(fprintf out "%L\n" facts)
(close out)
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t)
  (error "TASK136_SAVE_FAILED"))"""
)

_SPATIAL_REOPEN = (
    _SPATIAL_PATH_FACTS
    + r"""(setq design (axlDBGetDesign))
(setq mode (axlCNSPhysicalModeGet 'width_min))
(setq globalWidth (axlCNSGetPhysical "GLOBAL_PHYSICAL" "TOP" 'width_min))
(setq regionWidth (axlCNSGetPhysical "REGION_PHYSICAL" "TOP" 'width_min))
(setq region (car (setof r design->region (equal r->name "REGION_A"))))
(setq count (axlDRCUpdate t))
(axlDBRefreshId design)
(setq facts (list "task136-region-spatial-reopen/1" mode globalWidth regionWidth
                  (if region region->name nil) count
                  (pedaPathFacts "SIG_IN") (pedaPathFacts "SIG_OUT")))
(setq out (outfile "reopen-facts.sexp"))
(unless out (error "TASK136_REOPEN_FACTS_CREATE_FAILED"))
(fprintf out "%L\n" facts)
(close out)"""
)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardRegionTests(unittest.TestCase):
    def _exercise_general_region_source_only_generations(
        self, label: str, authored: m.Board
    ) -> None:
        root = _native_root(label)
        print(f"Board gated Region geometry evidence: {root}", flush=True)
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        source_guard = content_digest(source_manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        self.assertEqual(content_digest(source_manifest.parent), source_guard)
        first_reopened = port.observe_reopened(first, root / "first-independent")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(expected, first_reopened.board), ())
        raw_observation = (
            root / "first-independent" / "independent" / "observation.sexp"
        ).read_text(encoding="utf-8").upper()
        self.assertNotIn("PLAINEDA_ENTITY_ID", raw_observation)
        self.assertNotIn("PLAINEDA_STATE_V1", raw_observation)

        generation_one = engine.extract(
            first,
            root / "generation-one-source",
            root / "state",
            port,
            operation_report_output=root / "generation-one-report.toml",
        )
        self.assertEqual(compare(expected, source.load(generation_one).value), ())
        generation_one_source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in generation_one.parent.rglob("*.toml")
        ).upper()
        self.assertNotIn("PLAINEDA_ENTITY_ID", generation_one_source)
        self.assertNotIn("PLAINEDA_STATE_V1", generation_one_source)
        generation_one_guard = content_digest(generation_one.parent)

        retire(root, source_manifest.parent, "retired-authored-source")
        retire(root, first, "retired-first.brd")
        second = engine.build(
            generation_one,
            root / "second.brd",
            root / "generation-two-state",
            port,
        )
        self.assertEqual(content_digest(generation_one.parent), generation_one_guard)
        second_reopened = port.observe_reopened(second, root / "second-independent")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(expected, second_reopened.board), ())
        generation_two = engine.extract(
            second,
            root / "generation-two-source",
            root / "generation-two-state",
            port,
            operation_report_output=root / "generation-two-report.toml",
        )
        self.assertEqual(compare(expected, source.load(generation_two).value), ())

    def test_simple_line_region_polygon_survives_native_reopen_extraction_and_generation_two(self):
        from tests.unit.test_board_regions import polygon

        authored = _region_board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(m.RegionShape(REGION_LAYER, polygon()),),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        self._exercise_general_region_source_only_generations(
            "task179-general-region-line-polygon", authored
        )

    def test_circle_region_survives_native_reopen_extraction_and_generation_two(self):
        authored = _region_board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                m.RegionShape(
                    REGION_LAYER,
                    Circle(Point(D("100"), D("100")), D("25")),
                ),
            ),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        self._exercise_general_region_source_only_generations(
            "task179-general-region-circle", authored
        )

    def test_arc_sector_region_survives_native_reopen_extraction_and_generation_two(self):
        from tests.unit.test_board_regions import arc_sector

        authored = _region_board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(m.RegionShape(REGION_LAYER, arc_sector()),),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        self._exercise_general_region_source_only_generations(
            "task179-general-region-arc-sector", authored
        )

    def _assert_region_state(
        self, native: Path, root: Path, runtime: Runtime, expected: m.Board
    ) -> None:
        observed = observe_board(native, root, runtime)
        raw = (root / "observation.sexp").read_text(encoding="utf-8").upper()
        self.assertNotIn("PLAINEDA_ENTITY_ID", raw)
        inventories = dict(observed.inventory)
        expected_region_names = tuple(region.name for region in expected.constraints.regions)
        self.assertEqual(set(inventories["board_regions"]), set(expected_region_names))
        csets = {item.name: item.family for item in expected.constraints.csets}
        relation_rows = set()
        for region in expected.constraints.regions:
            for rule in region.class_rules:
                physical = spacing = same_net = None
                family = csets[rule.cset]
                if family == "physical":
                    physical = rule.cset
                elif family == "spacing":
                    spacing = rule.cset
                elif family == "same_net":
                    same_net = rule.cset
                else:
                    self.fail(f"Unexpected Region-Class test family: {family}")
                relation_rows.add(
                    (rule.class_name, None, region.name, physical, spacing, same_net)
                )
        self.assertEqual(set(inventories["board_region_class_rules"] or ()), relation_rows)
        self.assertEqual(
            inventories["board_other_class_table_scopes"],
            (len(relation_rows), 0),
        )
        self.assertIn(inventories["board_class_pairs"], (None, ()))
        actual_regions = []
        for expected_region in expected.constraints.regions:
            region = next(
                item
                for item in observed.objects
                if dict(item.attributes.entries).get("objType") == "group"
                and dict(item.attributes.entries).get("type") == "REGION"
                and dict(item.attributes.entries).get("name") == expected_region.name
            )
            children = related(region.attributes.get("groupMembers"), observed)
            self.assertEqual(len(children), 1)
            child = children[0]
            self.assertEqual(child.attributes.get("objType"), "polygon")
            self.assertEqual(child.attributes.get("layer"), REGION_LAYER)
            parent_names = tuple(
                parent.attributes.get("name")
                for parent in related(child.attributes.get("parentGroups"), observed)
            )
            self.assertEqual(parent_names.count(expected_region.name), 1)
            geometry = read_geometry(child, observed, expected.units)
            actual_regions.append(
                replace(
                    expected_region,
                    shapes=(m.RegionShape(REGION_LAYER, geometry),),
                )
            )
        actual = replace(
            expected,
            constraints=replace(expected.constraints, regions=tuple(actual_regions)),
        )
        self.assertEqual(source.data(actual), source.data(expected))

    def _route_markers(self, route: tuple) -> tuple | None:
        self.assertEqual(route[1], 1)
        self.assertEqual(len(route[2]), 1)
        return route[2][0][3]

    def _route_points(self, route: tuple) -> tuple:
        self.assertEqual(route[1], 1)
        self.assertEqual(len(route[2]), 1)
        self.assertEqual(len(route[2][0][1]), 1)
        return route[2][0][1][0][1]

    def test_region_owner_and_region_class_relation_survive_source_only_generation_two(self):
        root = _native_root("task168-region-one-existing-regression")
        print(f"Board Region ownership evidence: {root}", flush=True)
        authored = _region_board()
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        source_guard = content_digest(source_manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        self.assertEqual(content_digest(source_manifest.parent), source_guard)
        self._assert_region_state(first, root / "first-independent", runtime, expected)
        extracted = engine.extract(first, root / "generation-one-source", root / "state", port)
        self.assertEqual(compare(authored, source.load(extracted).value), ())
        constraints_source = (extracted.parent / "board.sources" / "constraints.toml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("DBID", constraints_source)

        retire(root, first, "retired-first.brd")
        retire(root, source_manifest.parent, "retired-authored-source")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        self._assert_region_state(second, root / "second-independent", runtime, expected)
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(authored, source.load(repeated).value), ())

    def test_two_region_shapes_reopen_extract_and_rebuild_source_only_generation_two(self):
        from tests.unit.test_board_regions import rectangle

        root = _native_root("task179-region-multiple-shapes")
        print(f"Board multi-shape Region evidence: {root}", flush=True)
        authored = _region_board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                *authored.constraints.regions[0].shapes,
                m.RegionShape(REGION_LAYER, rectangle(D("300"))),
            ),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        first_reopened = port.observe_reopened(first, root / "first-independent")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(len(first_reopened.board.constraints.regions[0].shapes), 2)
        self.assertEqual(
            {shape.geometry for shape in first_reopened.board.constraints.regions[0].shapes},
            {rectangle(), rectangle(D("300"))},
        )
        extracted = engine.extract(first, root / "generation-one-source", root / "state", port)
        self.assertEqual(compare(expected, source.load(extracted).value), ())
        constraints_source = (extracted.parent / "board.sources" / "constraints.toml").read_text(
            encoding="utf-8"
        )
        self.assertEqual(constraints_source.count("[[regions.shapes]]"), 2)

        retire(root, first, "retired-first.brd")
        retire(root, source_manifest.parent, "retired-authored-source")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        second_reopened = port.observe_reopened(second, root / "second-independent")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(len(second_reopened.board.constraints.regions[0].shapes), 2)
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(expected, source.load(repeated).value), ())

    @unittest.skipUnless(
        os.environ.get("PLAINEDA_TASK179_THREE_CHILD_REGION_NATIVE") == "1",
        "Awaiting the coordinator's serialized Allegro selector.",
    )
    def test_three_disjoint_region_shapes_reopen_extract_and_rebuild_source_only_generation_two(
        self,
    ):
        from tests.unit.test_board_regions import rectangle

        root = _native_root("task179-region-three-child-profile")
        print(f"Board three-child Region candidate evidence: {root}", flush=True)
        authored = _region_board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                m.RegionShape(REGION_LAYER, rectangle()),
                m.RegionShape(REGION_LAYER, rectangle(D("300"))),
                m.RegionShape(REGION_LAYER, rectangle(D("600"))),
            ),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        first_reopened = port.observe_reopened(first, root / "first-independent")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(expected, first_reopened.board), ())
        first_region = first_reopened.board.constraints.regions[0]
        self.assertEqual(first_region.name, "REGION_A")
        self.assertEqual(len(first_region.shapes), 3)
        self.assertEqual(
            {
                (rule.domain, rule.class_name, rule.cset)
                for rule in first_region.class_rules
            },
            {(m.NetClassDomain.PHYSICAL, "POWER", "REGION_PHYSICAL")},
        )

        generation_one = engine.extract(
            first,
            root / "generation-one-source",
            root / "state",
            port,
        )
        self.assertEqual(compare(expected, source.load(generation_one).value), ())
        constraints_source = (
            generation_one.parent / "board.sources" / "constraints.toml"
        ).read_text(encoding="utf-8")
        self.assertEqual(constraints_source.count("[[regions.shapes]]"), 3)

        retire(root, first, "retired-first.brd")
        retire(root, source_manifest.parent, "retired-authored-source")
        second = engine.build(
            generation_one,
            root / "second.brd",
            root / "generation-two-state",
            port,
        )
        second_reopened = port.observe_reopened(second, root / "second-independent")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(expected, second_reopened.board), ())
        self.assertEqual(len(second_reopened.board.constraints.regions[0].shapes), 3)
        generation_two = engine.extract(
            second,
            root / "generation-two-source",
            root / "generation-two-state",
            port,
        )
        self.assertEqual(compare(expected, source.load(generation_two).value), ())

    @unittest.skipUnless(
        os.environ.get("PLAINEDA_TASK179_TWO_REGION_MULTI_SHAPE_NATIVE") == "1",
        "Awaiting the coordinator's serialized Allegro selector.",
    )
    def test_two_physical_region_owners_with_two_shapes_each_survive_normal_generation_two(
        self,
    ):
        from tests.unit.test_board_regions import rectangle, two_region_board

        root = _native_root("task179-two-region-multi-shape-profile")
        print(f"Board two-Region multi-shape composition evidence: {root}", flush=True)
        authored = two_region_board(region_class_relations=True)
        first_region, second_region = authored.constraints.regions
        authored = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(
                    replace(
                        first_region,
                        shapes=(
                            first_region.shapes[0],
                            m.RegionShape(REGION_LAYER, rectangle(D("300"))),
                        ),
                    ),
                    replace(
                        second_region,
                        shapes=(
                            m.RegionShape(REGION_LAYER, rectangle(D("600"))),
                            m.RegionShape(REGION_LAYER, rectangle(D("900"))),
                        ),
                    ),
                ),
            ),
        )
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        source_guard = content_digest(source_manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        self.assertEqual(content_digest(source_manifest.parent), source_guard)
        first_guard = content_digest(first)
        first_reopened = port.observe_reopened(first, root / "first-independent")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(expected, first_reopened.board), ())
        self.assertEqual(
            tuple(len(region.shapes) for region in first_reopened.board.constraints.regions),
            (2, 2),
        )
        self.assertEqual(content_digest(first), first_guard)

        generation_one = engine.extract(
            first,
            root / "generation-one-source",
            root / "state",
            port,
        )
        generation_one_board = source.load(generation_one).value
        self.assertEqual(compare(expected, generation_one_board), ())
        self.assertEqual(
            tuple(len(region.shapes) for region in generation_one_board.constraints.regions),
            (2, 2),
        )

        second = engine.build(
            generation_one,
            root / "second.brd",
            root / "generation-two-state",
            port,
        )
        second_reopened = port.observe_reopened(second, root / "second-independent")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(expected, second_reopened.board), ())
        generation_two = engine.extract(
            second,
            root / "generation-two-source",
            root / "generation-two-state",
            port,
        )
        self.assertEqual(compare(expected, source.load(generation_two).value), ())

    def test_three_disjoint_region_class_owners_survive_normal_and_debug_extraction(self):
        from tests.unit.test_board_regions import three_region_board

        root = _native_root("task179-three-region-class-profile")
        print(f"Board three-Region normal/debug evidence: {root}", flush=True)
        authored = three_region_board()
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        source_guard = content_digest(source_manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        self.assertEqual(content_digest(source_manifest.parent), source_guard)
        native_guard = content_digest(first)
        self._assert_region_state(first, root / "first-independent", runtime, expected)

        normal = engine.extract(
            first,
            root / "normal-source",
            root / "state",
            port,
            operation_report_output=root / "normal-report.toml",
        )
        debug = engine.extract(
            first,
            root / "debug-source",
            root / "state",
            port,
            mode="debug",
            operation_report_output=root / "debug-report.toml",
        )
        self.assertEqual(content_digest(first), native_guard)
        self.assertEqual(compare(expected, source.load(normal).value), ())
        self.assertEqual(compare(expected, source.load(debug).value), ())
        self.assertEqual(compare(source.load(normal).value, source.load(debug).value), ())

    @unittest.skipUnless(
        os.environ.get("PLAINEDA_TASK179_FIVE_REGION_NATIVE") == "1",
        "Awaiting the coordinator's serialized Allegro selector.",
    )
    def test_five_disjoint_region_class_owners_survive_reopen_extraction_and_generation_two(self):
        from tests.unit.test_board_regions import region_collection_board

        root = _native_root("task179-five-region-class-profile")
        print(f"Board five-Region candidate evidence: {root}", flush=True)
        authored = region_collection_board(5)
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        first_reopened = port.observe_reopened(first, root / "first-independent")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(expected, first_reopened.board), ())
        self.assertEqual(len(first_reopened.board.constraints.regions), 5)
        observed_rules = {
            (region.name, rule.class_name, rule.cset)
            for region in first_reopened.board.constraints.regions
            for rule in region.class_rules
        }
        self.assertEqual(
            observed_rules,
            {
                (f"REGION_{letter}", f"POWER_{letter}", f"REGION_PHYSICAL_{letter}")
                for letter in "ABCDE"
            },
        )

        generation_one = engine.extract(
            first,
            root / "generation-one-source",
            root / "state",
            port,
        )
        self.assertEqual(compare(expected, source.load(generation_one).value), ())
        constraints_source = (
            generation_one.parent / "board.sources" / "constraints.toml"
        ).read_text(encoding="utf-8")
        self.assertEqual(constraints_source.count("[[regions]]"), 5)

        retire(root, first, "retired-first.brd")
        retire(root, source_manifest.parent, "retired-authored-source")
        second = engine.build(
            generation_one,
            root / "second.brd",
            root / "state",
            port,
        )
        second_reopened = port.observe_reopened(second, root / "second-independent")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(expected, second_reopened.board), ())
        generation_two = engine.extract(
            second,
            root / "generation-two-source",
            root / "state",
            port,
        )
        self.assertEqual(compare(expected, source.load(generation_two).value), ())

        overlap = replace(
            expected.constraints.regions[1],
            shapes=(
                m.RegionShape(
                    REGION_LAYER,
                    expected.constraints.regions[0].shapes[0].geometry,
                ),
            ),
        )
        invalid = replace(
            expected,
            constraints=replace(
                expected.constraints,
                regions=(
                    expected.constraints.regions[0],
                    overlap,
                    *expected.constraints.regions[2:],
                ),
            ),
        )
        invalid_manifest = source.write_source(
            invalid,
            root / "overlap-candidate" / "board.toml",
        )
        with self.assertRaises(PlainEDAError) as rejected:
            engine.build(invalid_manifest, root / "invalid.brd", root / "state", port)
        self.assertEqual(
            rejected.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

    def test_spacing_and_same_net_region_class_survive_reopen_and_generation_two(self):
        root = _native_root("task179-spacing-region-class-generation-two")
        print(f"Board Spacing Region-Class evidence: {root}", flush=True)
        authored = _spacing_region_class_board()
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        source_guard = content_digest(source_manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        self.assertEqual(content_digest(source_manifest.parent), source_guard)
        self._assert_region_state(first, root / "first-independent", runtime, expected)
        extracted = engine.extract(first, root / "generation-one-source", root / "state", port)
        extracted_board = source.load(extracted).value
        self.assertEqual(compare(authored, extracted_board), ())
        observed_rules = {
            (region.name, rule.domain, rule.class_name, rule.cset)
            for region in extracted_board.constraints.regions
            for rule in region.class_rules
        }
        self.assertEqual(
            observed_rules,
            {
                (
                    "REGION_SPACING",
                    m.NetClassDomain.SPACING,
                    "CLASS_SPACING",
                    "REGION_SPACING",
                ),
                (
                    "REGION_SAME_NET",
                    m.NetClassDomain.SPACING,
                    "CLASS_SAME_NET",
                    "REGION_SAME_NET",
                ),
            },
        )

        retire(root, first, "retired-first.brd")
        retire(root, source_manifest.parent, "retired-authored-source")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        self._assert_region_state(second, root / "second-independent", runtime, expected)
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(authored, source.load(repeated).value), ())

    def test_physical_width_min_region_calculation_refresh_and_source_only_generation_two(self):
        root = _native_root("task168-region-spatial-existing-regression")
        print(f"Board Region spatial refresh evidence: {root}", flush=True)
        authored = _spatial_region_board()
        source_manifest = source.write_source(authored, root / "authored" / "board.toml")
        expected = source.load(source_manifest).value
        source_guard = content_digest(source_manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source_manifest, root / "first.brd", root / "state", port)
        self.assertEqual(content_digest(source_manifest.parent), source_guard)
        self._assert_region_state(first, root / "first-independent", runtime, expected)

        native = runtime.run(
            root / "move-cross-region",
            _SPATIAL_MOVE_AND_REFRESH,
            source=first,
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlCNSPhysicalModeGet",
                "axlCNSPhysicalModeSet",
                "axlCNSGetPhysical",
                "axlCnsClassTableFind",
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlTransformObject",
            ),
        )
        self.assertEqual(native.errors, ())
        moved = native.directory / "result.brd"
        self.assertTrue(moved.is_file())
        native_facts = parse((native.directory / "native-facts.sexp").read_text(encoding="utf-8"))
        self.assertIsInstance(native_facts, tuple)
        self.assertEqual(native_facts[0], "task136-region-spatial-refresh/1")
        self.assertEqual(native_facts[1], ("width_min_mode", Symbol("on")))
        self.assertEqual(native_facts[2], ("global_width_min", D("0.2")))
        self.assertEqual(native_facts[3], ("region_width_min", D("0.4")))
        self.assertEqual(
            native_facts[4],
            ("region_class_owner", ("POWER", "REGION_A", "REGION_PHYSICAL")),
        )

        baseline = native_facts[5]
        self.assertEqual(baseline[1], Symbol("on"))
        self.assertEqual(baseline[2], 1)
        initial_marker = self._route_markers(baseline[3])
        outside_initial = self._route_markers(baseline[4])
        self.assertIsNone(outside_initial)
        expected_marker = (
            "Maximum Neck Length",
            "REGION_PHYSICAL",
            "PHYSICAL CONSTRAINTS",
            "10 MM",
            "0 MM",
        )
        self.assertEqual(initial_marker[0][:5], expected_marker)

        width_off = native_facts[6]
        self.assertEqual(width_off[1], Symbol("off"))
        self.assertEqual(width_off[2], 0)
        self.assertIsNone(self._route_markers(width_off[3]))
        self.assertIsNone(self._route_markers(width_off[4]))

        width_restored = native_facts[7]
        self.assertEqual(width_restored[1], Symbol("on"))
        self.assertEqual(width_restored[2], 1)
        self.assertEqual(self._route_markers(width_restored[3])[0][:5], expected_marker)
        self.assertIsNone(self._route_markers(width_restored[4]))

        moved_before_refresh = native_facts[8][1]
        self.assertEqual(
            self._route_points(moved_before_refresh),
            ((D("25.0"), D("25.0")), (D("35.0"), D("25.0"))),
        )
        after_refresh = native_facts[9]
        self.assertEqual(after_refresh[1], 2)
        self.assertEqual(self._route_markers(after_refresh[2])[0][:5], expected_marker)
        self.assertEqual(self._route_markers(after_refresh[3])[0][:5], expected_marker)
        self.assertEqual(
            self._route_points(after_refresh[3]),
            ((D("25.0"), D("25.0")), (D("35.0"), D("25.0"))),
        )

        reopened = runtime.run(
            root / "independent-reopen",
            _SPATIAL_REOPEN,
            source=moved,
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlCNSPhysicalModeGet",
                "axlCNSGetPhysical",
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
            ),
        )
        self.assertEqual(reopened.errors, ())
        reopen_facts = parse((reopened.directory / "reopen-facts.sexp").read_text(encoding="utf-8"))
        self.assertIsInstance(reopen_facts, tuple)
        self.assertEqual(reopen_facts[0], "task136-region-spatial-reopen/1")
        self.assertEqual(reopen_facts[1], Symbol("on"))
        self.assertEqual(reopen_facts[2:5], (D("0.2"), D("0.4"), "REGION_A"))
        self.assertEqual(reopen_facts[5], 2)
        self.assertEqual(self._route_markers(reopen_facts[6])[0][:5], expected_marker)
        self.assertEqual(self._route_markers(reopen_facts[7])[0][:5], expected_marker)
        self.assertEqual(
            self._route_points(reopen_facts[7]),
            ((D("25.0"), D("25.0")), (D("35.0"), D("25.0"))),
        )

        moved_route = Line(Point(D("25"), D("25")), Point(D("35"), D("25")))
        expected_moved = replace(
            expected,
            routing=replace(
                expected.routing,
                routes=tuple(
                    replace(route, segments=(m.RouteSegment(moved_route),))
                    if route.net == "SIG_OUT"
                    else route
                    for route in expected.routing.routes
                ),
            ),
        )
        extracted = engine.extract(moved, root / "generation-one-source", root / "state", port)
        self.assertEqual(compare(expected_moved, source.load(extracted).value), ())
        constraints_source = (extracted.parent / "board.sources" / "constraints.toml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("DBID", constraints_source.upper())

        retire(root, first, "retired-first.brd")
        retire(root, source_manifest.parent, "retired-authored-source")
        retire(root, moved, "retired-moved.brd")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        self._assert_region_state(second, root / "second-independent", runtime, expected_moved)
        second_reopen = runtime.run(
            root / "generation-two-drc-refresh",
            _SPATIAL_REOPEN,
            source=second,
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlCNSPhysicalModeGet",
                "axlCNSGetPhysical",
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
            ),
        )
        self.assertEqual(second_reopen.errors, ())
        second_facts = parse(
            (second_reopen.directory / "reopen-facts.sexp").read_text(encoding="utf-8")
        )
        self.assertIsInstance(second_facts, tuple)
        self.assertEqual(second_facts[5], 2)
        self.assertEqual(self._route_markers(second_facts[6])[0][:5], expected_marker)
        self.assertEqual(self._route_markers(second_facts[7])[0][:5], expected_marker)
        self.assertEqual(
            self._route_points(second_facts[7]),
            ((D("25.0"), D("25.0")), (D("35.0"), D("25.0"))),
        )
        self.assertEqual(compare(expected_moved, source.load(extracted).value), ())


if __name__ == "__main__":
    unittest.main()
