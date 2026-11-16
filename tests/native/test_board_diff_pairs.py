"""Differential-pair polarity has a directed native membership owner."""

import os
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.constraints import CSet
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.connections import read_diff_pairs
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import NativeObject
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_connections import routed_component_board
from tests.native.test_board import retire

ROOT = Path(__file__).resolve().parents[2]


def pair_members(observed, pair: NativeObject):
    raw = pair.attributes.get("groupMembers")
    if not isinstance(raw, tuple):
        raise AssertionError("DiffPair ordered members were not acquired.")
    return tuple(observed.object(value.representation).attributes.get("name") for value in raw)


def authored_pair_board(root: Path) -> m.Board:
    base = routed_component_board(root)
    return replace(
        base,
        logical=replace(
            base.logical,
            nets=(*base.logical.nets, m.Net("NET_OTHER")),
            diff_pairs=(m.DiffPair("DP_AB", "NET_A", "NET_B"),),
        ),
    )


def native_pair(observed):
    pairs = [
        item
        for item in observed.objects
        if item.attributes.get("objType") == "group"
        and item.attributes.get("type") == "DIFF_PAIR"
    ]
    if len(pairs) != 1:
        raise AssertionError(f"Expected one native DiffPair, got {len(pairs)}.")
    return pairs[0]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardDiffPairTests(unittest.TestCase):
    def test_direct_electrical_cset_reopens_extracts_and_rebuilds_source_only(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board DiffPair Electrical CSet evidence: {root}", flush=True)
        base = authored_pair_board(root)
        authored = replace(
            base,
            logical=replace(
                base.logical,
                diff_pairs=(
                    m.DiffPair(
                        "DP_AB",
                        "NET_A",
                        "NET_B",
                        csets=m.DiffPairCSetAssignments(electrical="PAIR_TIMING"),
                    ),
                ),
            ),
            constraints=replace(
                base.constraints,
                csets=(*base.constraints.csets, CSet("PAIR_TIMING", "electrical", locked=True)),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_observation = observe(first, root / "first-independent", runtime)
        self.assertEqual(
            read_diff_pairs(first_observation),
            (
                m.DiffPair(
                    "DP_AB",
                    "NET_A",
                    "NET_B",
                    csets=m.DiffPairCSetAssignments(electrical="PAIR_TIMING"),
                ),
            ),
        )
        pair = native_pair(first_observation)
        self.assertEqual(
            dict(pair.properties or ()).get("ELECTRICAL_CONSTRAINT_SET"), "PAIR_TIMING"
        )
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "first-independent", "retired-first-observation"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        second_observation = observe(second, root / "second-independent", runtime)
        self.assertEqual(
            read_diff_pairs(second_observation)[0].csets.electrical, "PAIR_TIMING"
        )

    def test_user_defined_pair_builds_directed_native_members(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board differential-pair positive evidence: {root}", flush=True)
        authored = authored_pair_board(root)
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        built = engine.build(source, root / "built.brd", root / "state", port)
        observed = observe(built, root / "independent", runtime)

        pair = native_pair(observed)
        self.assertEqual(pair.attributes.get("name"), "DP_AB")
        self.assertIs(pair.attributes.get("userDefined"), True)
        self.assertEqual(pair_members(observed, pair), ("NET_A", "NET_B"))
        self.assertEqual(read_diff_pairs(observed), (m.DiffPair("DP_AB", "NET_A", "NET_B"),))

    def test_user_defined_pair_reopens_and_rebuilds_source_only(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board differential-pair reopen evidence: {root}", flush=True)
        authored = authored_pair_board(root)
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        source_guard = content_digest(extracted.parent)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)

        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        reopened = observe(second, root / "second-independent", runtime)
        self.assertEqual(compare(authored, load(engine.extract(
            second, root / "second-extracted", root / "second-state", port
        )).value), ())
        self.assertEqual(content_digest(extracted.parent), source_guard)
        self.assertEqual(pair_members(reopened, native_pair(reopened)), ("NET_A", "NET_B"))

    def test_native_polarity_reversal_is_extracted_as_semantic_change(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board differential-pair polarity regression evidence: {root}", flush=True)
        authored = authored_pair_board(root)
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)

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
        edited = root / "polarity-edit/result.brd"
        changed = observe(edited, root / "edited-independent", runtime)
        pair = native_pair(changed)
        self.assertEqual(pair_members(changed, pair), ("NET_B", "NET_A"))
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                diff_pairs=(m.DiffPair("DP_AB", "NET_B", "NET_A"),),
            ),
        )
        self.assertEqual(compare(expected, load(extracted).value), ())

    def test_directed_pair_native_edit_extract_and_source_only_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board differential-pair evidence: {root}", flush=True)
        base = routed_component_board(root)
        authored = replace(
            base,
            logical=replace(
                base.logical,
                nets=(*base.logical.nets, m.Net("NET_OTHER")),
                diff_pairs=(m.DiffPair("DP_AB", "NET_A", "NET_B"),),
            ),
        )
        self.assertIsNone(authored.logical.diff_pairs[0].gap)
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        initial = observe(first, root / "first-independent", runtime)
        self.assertEqual(
            {
                name
                for item in initial.objects
                if item.attributes.get("objType") == "net"
                for name in (item.attributes.get("name"),)
                if isinstance(name, str) and name
            },
            {"NET_A", "NET_B", "NET_OTHER"},
        )
        pairs = [
            item
            for item in initial.objects
            if item.attributes.get("objType") == "group"
            and item.attributes.get("type") == "DIFF_PAIR"
        ]
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].attributes.get("name"), "DP_AB")
        self.assertIs(pairs[0].attributes.get("userDefined"), True)
        self.assertEqual(pair_members(initial, pairs[0]), ("NET_A", "NET_B"))
        self.assertEqual(read_diff_pairs(initial), (m.DiffPair("DP_AB", "NET_A", "NET_B"),))
        self.assertEqual(compare(authored, load(engine.extract(
            first, root / "initial-extracted", root / "state", port
        )).value), ())
        native_guard = content_digest(first)

        runtime.run(
            root / "polarity-edit",
            "\n".join(
                (
                    '(setq targetPair nil)',
                    '(foreach pair (axlDBGetDesign)->diffpair '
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
        edited = root / "polarity-edit/result.brd"
        changed = observe(edited, root / "edited-independent", runtime)
        changed_pair = next(
            item
            for item in changed.objects
            if item.attributes.get("objType") == "group"
            and item.attributes.get("type") == "DIFF_PAIR"
        )
        self.assertEqual(pair_members(changed, changed_pair), ("NET_B", "NET_A"))
        self.assertEqual(read_diff_pairs(changed), (m.DiffPair("DP_AB", "NET_B", "NET_A"),))
        self.assertEqual(content_digest(first), native_guard)
        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                diff_pairs=(m.DiffPair("DP_AB", "NET_B", "NET_A"),),
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "first-independent", "retired-first-observation"),
            (root / "edited-independent", "retired-edited-observation"),
            (root / "initial-extracted", "retired-initial-extracted"),
            (root / "polarity-edit", "retired-polarity-edit"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)
        second_observation = observe(second, root / "second-independent", runtime)
        final_pair = next(
            item
            for item in second_observation.objects
            if item.attributes.get("objType") == "group"
            and item.attributes.get("type") == "DIFF_PAIR"
        )
        self.assertEqual(pair_members(second_observation, final_pair), ("NET_B", "NET_A"))


if __name__ == "__main__":
    unittest.main()
