"""Current Board port certifies authored vias with causal edits and source isolation."""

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
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_vias import via_board
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardViaTests(unittest.TestCase):
    def test_through_vias_and_connected_route_two_source_isolated_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board through-via evidence: {root}", flush=True)
        authored = via_board()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard, source_guard = content_digest(first), content_digest(source.parent)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        # Real intervening placement edit: the unconnected SIG_B via can move
        # without changing the independent SIG_A route or its net membership.
        runtime.run(
            root / "native-edit",
            "(setq selected nil)\n"
            "(foreach net (axlDBGetDesign()->nets)\n"
            ' (when (equal net->name "SIG_B")\n'
            "  (foreach branch net->branches\n"
            "   (foreach child branch->children\n"
            '    (when (equal child->objType "via") (setq selected child))))))\n'
            '(unless selected (error "VIA_MISSING"))\n'
            '(unless (axlTransformObject selected ?move (list 2 3)) (error "VIA_MOVE_FAILED"))\n'
            '(unless (equal selected->xy (list 32.0 18.0)) (error "VIA_MOVE_NOT_OBSERVED"))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
            source=first,
            required=(*BASE_FUNCTIONS, "axlTransformObject"),
        )
        edited = root / "native-edit/result.brd"
        expected = replace(
            authored,
            routing=replace(
                authored.routing,
                vias=(
                    authored.routing.vias[0],
                    replace(authored.routing.vias[1], at=Point(D(32), D(18))),
                    *authored.routing.vias[2:],
                ),
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(first), first_guard)
        self.assertEqual(content_digest(source.parent), source_guard)
        retire(root, first, "retired-first.brd")
        retire(root, edited, "retired-edited.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
