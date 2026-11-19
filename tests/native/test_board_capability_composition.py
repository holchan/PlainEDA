"""Combined Board profile preserves static copper and directed DiffPair semantics."""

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
from plaineda.board.source import load, write_source
from plaineda.core.geometry import Arc
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.connections import read_diff_pairs
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import NativeObject
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_capability_composition import static_arc_policy_diff_pair_board
from tests.native.test_board import retire


def native_test_root() -> Path:
    configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
    parent = Path(configured) if configured else ROOT / ".plaineda/native-tests"
    root = parent / "board-capability-composition" / str(uuid4())
    root.mkdir(parents=True)
    return root


def native_pair(observed) -> NativeObject:
    pairs = [
        item
        for item in observed.objects
        if item.attributes.get("objType") == "group"
        and item.attributes.get("type") == "DIFF_PAIR"
    ]
    if len(pairs) != 1:
        raise AssertionError(f"Expected one native DiffPair, got {len(pairs)}.")
    return pairs[0]


def pair_members(observed, pair: NativeObject) -> tuple[str | None, ...]:
    raw = pair.attributes.get("groupMembers")
    if not isinstance(raw, tuple):
        raise AssertionError("DiffPair ordered members were not acquired.")
    return tuple(observed.object(value.representation).attributes.get("name") for value in raw)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardCapabilityCompositionTests(unittest.TestCase):
    def test_static_arc_area_policy_and_diff_pair_compose_through_source_only_generation_two(self):
        root = native_test_root()
        print(f"Board capability composition evidence: {root}", flush=True)
        authored = static_arc_policy_diff_pair_board()
        source = write_source(authored, root / "authoring" / "board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "generation-1.brd", root / "state-1", port)
        first_guard = content_digest(first)
        first_reopened = port.observe_reopened(first, root / "generation-1-reopen")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(authored, first_reopened.board), ())
        self.assertEqual(
            first_reopened.board.technology.shape_static,
            m.ShapePolicy(minimum_island_area=D("0.25")),
        )
        arc_shape = next(
            shape
            for shape in first_reopened.board.copper.shapes
            if shape.layer == "INNER1"
        )
        self.assertEqual(arc_shape.net, "NET_A")
        self.assertEqual(
            sum(isinstance(segment, Arc) for segment in arc_shape.boundary.segments), 4
        )

        raw_first = observe(first, root / "generation-1-raw", runtime)
        raw_policy = dict(raw_first.parameters)["shapeStatic"]
        self.assertEqual(raw_policy.get("areaSuppress"), D("0.5"))
        self.assertEqual(
            read_diff_pairs(raw_first), (m.DiffPair("DP_AB", "NET_A", "NET_B"),)
        )
        self.assertEqual(pair_members(raw_first, native_pair(raw_first)), ("NET_A", "NET_B"))

        initial_source = engine.extract(
            first, root / "generation-1-extracted", root / "state-1", port
        )
        self.assertEqual(compare(authored, load(initial_source).value), ())

        runtime.run(
            root / "polarity-edit",
            "\n".join(
                (
                    "(setq targetPair nil)",
                    "(foreach pair (axlDBGetDesign)->diffpair "
                    '(when (equal pair->name "DP_AB") (setq targetPair pair)))',
                    '(unless targetPair (error "PAIR_MISSING"))',
                    '(unless (axlDiffPair targetPair "NET_B" "NET_A") '
                    '(error "PAIR_POLARITY_EDIT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=first,
            required=("axlDiffPair",),
        )
        edited = root / "polarity-edit" / "result.brd"
        self.assertEqual(content_digest(first), first_guard)
        self.assertEqual(content_digest(source.parent), source_guard)
        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                diff_pairs=(m.DiffPair("DP_AB", "NET_B", "NET_A"),),
            ),
        )

        edited_reopened = port.observe_reopened(edited, root / "edited-reopen")
        self.assertEqual(edited_reopened.unknowns, ())
        self.assertEqual(compare(expected, edited_reopened.board), ())
        raw_edited = observe(edited, root / "edited-raw", runtime)
        self.assertEqual(
            read_diff_pairs(raw_edited), (m.DiffPair("DP_AB", "NET_B", "NET_A"),)
        )
        self.assertEqual(pair_members(raw_edited, native_pair(raw_edited)), ("NET_B", "NET_A"))

        changed_source = engine.extract(
            edited, root / "changed-generation-1-extracted", root / "state-1", port
        )
        self.assertEqual(compare(expected, load(changed_source).value), ())
        for path, name in (
            (source.parent, "retired-generation-1-authoring"),
            (root / "definition-source", "retired-definition-source"),
            (root / "source-state", "retired-source-state"),
            (root / "state-1", "retired-state-1"),
            (root / "generation-1-extracted", "retired-generation-1-extracted"),
            (root / "polarity-edit", "retired-polarity-edit"),
            (first, "retired-generation-1.brd"),
        ):
            if path.exists():
                retire(root, path, name)

        second = engine.build(
            changed_source, root / "generation-2.brd", root / "state-2", port
        )
        second_reopened = port.observe_reopened(second, root / "generation-2-reopen")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(expected, second_reopened.board), ())
        self.assertEqual(
            second_reopened.board.technology.shape_static,
            m.ShapePolicy(minimum_island_area=D("0.25")),
        )
        raw_second = observe(second, root / "generation-2-raw", runtime)
        self.assertEqual(dict(raw_second.parameters)["shapeStatic"].get("areaSuppress"), D("0.5"))
        self.assertEqual(
            read_diff_pairs(raw_second), (m.DiffPair("DP_AB", "NET_B", "NET_A"),)
        )
        self.assertEqual(pair_members(raw_second, native_pair(raw_second)), ("NET_B", "NET_A"))
        repeated = engine.extract(
            second, root / "generation-2-extracted", root / "state-2", port
        )
        self.assertEqual(compare(expected, load(repeated).value), ())


if __name__ == "__main__":
    unittest.main()
