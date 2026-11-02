"""Region ownership and Region-Class CSet survive source-only generation two."""

import os
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe as observe_board
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.geometry_reader import read as read_geometry
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board import retire

ROOT = Path(__file__).resolve().parents[2]
REGION_LAYER = "CONSTRAINT REGION/OUTER_LAYERS"


def _region_board() -> m.Board:
    points = (
        Point(D("100"), D("100")),
        Point(D("200"), D("100")),
        Point(D("200"), D("200")),
        Point(D("100"), D("200")),
    )
    boundary = GeometryPath(
        tuple(
            Line(start, end)
            for start, end in zip(points, (*points[1:], points[0]), strict=True)
        ),
        closed=True,
    )
    return replace(
        source.from_data(source.blank(unit="mm", accuracy=4)),
        logical=m.BoardLogical(
            nets=(
                m.Net("N_POWER", classes=m.NetClassMemberships(physical="POWER")),
            )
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
                    (
                        m.RegionClassRule(
                            m.NetClassDomain.PHYSICAL, "POWER", "REGION_PHYSICAL"
                        ),
                    ),
                ),
            ),
        ),
    )


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardRegionTests(unittest.TestCase):
    def _assert_region_state(
        self, native: Path, root: Path, runtime: Runtime, expected: m.Board
    ) -> None:
        observed = observe_board(native, root, runtime)
        raw = (root / "observation.sexp").read_text(encoding="utf-8").upper()
        self.assertNotIn("PLAINEDA_ENTITY_ID", raw)
        inventories = dict(observed.inventory)
        self.assertEqual(inventories["board_regions"], ("REGION_A",))
        self.assertEqual(inventories["board_other_class_table_scopes"], (1, 0))
        self.assertIn(inventories["board_class_pairs"], (None, ()))
        self.assertEqual(
            inventories["board_region_class_rules"],
            (("POWER", None, "REGION_A", "REGION_PHYSICAL", None, None),),
        )
        region = next(
            item
            for item in observed.objects
            if dict(item.attributes.entries).get("objType") == "group"
            and dict(item.attributes.entries).get("name") == "REGION_A"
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
        self.assertEqual(parent_names.count("REGION_A"), 1)
        geometry = read_geometry(child, observed, expected.units)
        actual = replace(
            expected,
            constraints=replace(
                expected.constraints,
                regions=(replace(expected.constraints.regions[0], boundary=geometry),),
            ),
        )
        self.assertEqual(source.data(actual), source.data(expected))

    def test_region_owner_and_region_class_relation_survive_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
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
        constraints_source = (
            extracted.parent / "board.sources" / "constraints.toml"
        ).read_text(encoding="utf-8")
        self.assertNotIn("DBID", constraints_source)

        retire(root, first, "retired-first.brd")
        retire(root, source_manifest.parent, "retired-authored-source")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        self._assert_region_state(second, root / "second-independent", runtime, expected)
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(authored, source.load(repeated).value), ())


if __name__ == "__main__":
    unittest.main()
