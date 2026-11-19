"""Unordered PinPairs persist only through named MatchGroup membership."""

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.connections import read_match_groups, read_pin_pairs
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_connections import routed_component_board
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardPinPairMatchGroupTests(unittest.TestCase):
    def test_unordered_pin_pair_and_match_group_membership_edit_roundtrip(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board PinPair/MatchGroup evidence: {root}", flush=True)
        base = routed_component_board(root)
        authored = replace(
            base,
            logical=replace(
                base.logical,
                nets=(m.Net("NET_A", ("R1.1", "R1.2")), m.Net("NET_B")),
                pin_pairs=(m.PinPair(("R1.2", "R1.1")),),
                match_groups=(m.MatchGroup("MG_PIN", ("R1.1:R1.2",), ("NET_B", "NET_A")),),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        initial = observe(first, root / "first-independent", runtime)
        pairs = read_pin_pairs(initial)
        self.assertEqual(pairs, (m.PinPair(("R1.1", "R1.2")),))
        self.assertEqual(
            read_match_groups(initial, pairs),
            (m.MatchGroup("MG_PIN", ("R1.1:R1.2",), ("NET_A", "NET_B")),),
        )
        initial_extracted = engine.extract(first, root / "initial-extracted", root / "state", port)
        self.assertEqual(compare(authored, load(initial_extracted).value), ())
        native_guard = content_digest(first)

        runtime.run(
            root / "membership-edit",
            "\n".join(
                (
                    "(setq targetGroup nil)",
                    "(setq netB nil)",
                    "(setq reversedPair nil)",
                    "(foreach group (axlDBGetDesign)->groups "
                    '(when (equal group->name "MG_PIN") (setq targetGroup group)))',
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_B") (setq netB net)))',
                    '(unless (and targetGroup netB) (error "MATCH_GROUP_OWNER_MISSING"))',
                    '(setq reversedPair (axlPinPair "R1.2" "R1.1"))',
                    '(unless reversedPair (error "REVERSED_PIN_PAIR_MISSING"))',
                    '(unless (axlMatchGroupRemove targetGroup netB) '
                    '(error "MATCH_GROUP_REMOVE_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "MATCH_GROUP_SAVE_FAILED"))',
                )
            ),
            source=first,
            required=("axlPinPair", "axlMatchGroupRemove"),
        )
        edited = root / "membership-edit/result.brd"
        changed = observe(edited, root / "edited-independent", runtime)
        changed_pairs = read_pin_pairs(changed)
        self.assertEqual(changed_pairs, pairs)
        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                match_groups=(m.MatchGroup("MG_PIN", ("R1.1:R1.2",), ("NET_A",)),),
            ),
        )
        self.assertEqual(
            read_match_groups(changed, changed_pairs), expected.logical.match_groups
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(first), native_guard)
        self.assertEqual(content_digest(source.parent), source_guard)

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "first-independent", "retired-first-observation"),
            (root / "edited-independent", "retired-edited-observation"),
            (root / "initial-extracted", "retired-initial-extracted"),
            (root / "membership-edit", "retired-membership-edit"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)
        second_observation = observe(second, root / "second-independent", runtime)
        second_pairs = read_pin_pairs(second_observation)
        self.assertEqual(second_pairs, pairs)
        self.assertEqual(
            read_match_groups(second_observation, second_pairs), expected.logical.match_groups
        )


if __name__ == "__main__":
    unittest.main()
