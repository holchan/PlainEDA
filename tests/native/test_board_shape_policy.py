"""Static minimum-island area persists without editing authored copper geometry."""

import os
import sys
import unittest
from collections import Counter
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
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_copper import copper_board
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardShapePolicyTests(unittest.TestCase):
    def test_static_minimum_island_area_two_source_only_generations(self):
        root = ROOT / ".plaineda/native-tests/board-shape-policy" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board static shape policy evidence: {root}", flush=True)

        base = copper_board()
        authored = replace(
            base,
            technology=replace(
                base.technology,
                shape_static=m.ShapePolicy(minimum_island_area=D("0.25")),
            ),
        )
        source = write_source(authored, root / "authoring" / "board.toml")
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "generation-1.brd", root / "state-1", port)
        first_reopened = port.observe_reopened(first, root / "generation-1-reopen")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(authored, first_reopened.board), ())
        self.assertEqual(
            first_reopened.board.technology.shape_static, authored.technology.shape_static
        )
        self.assertEqual(
            Counter((shape.net, shape.layer) for shape in first_reopened.board.copper.shapes),
            Counter((shape.net, shape.layer) for shape in authored.copper.shapes),
        )

        raw = observe(first, root / "generation-1-raw", runtime)
        static = dict(raw.parameters)["shapeStatic"]
        self.assertEqual(static.get("areaSuppress"), D("0.5"))

        generation_one_source = engine.extract(
            first, root / "generation-1-extracted", root / "state-1", port
        )
        first_source_board = load(generation_one_source).value
        self.assertEqual(compare(authored, first_source_board), ())
        self.assertEqual(
            Counter((shape.net, shape.layer) for shape in first_source_board.copper.shapes),
            Counter((shape.net, shape.layer) for shape in authored.copper.shapes),
        )

        retire(root, source.parent, "retired-generation-1-authoring")
        retire(root, first, "retired-generation-1.brd")
        second = engine.build(
            generation_one_source, root / "generation-2.brd", root / "state-2", port
        )
        second_reopened = port.observe_reopened(second, root / "generation-2-reopen")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(authored, second_reopened.board), ())
        self.assertEqual(
            Counter((shape.net, shape.layer) for shape in second_reopened.board.copper.shapes),
            Counter((shape.net, shape.layer) for shape in authored.copper.shapes),
        )

        generation_two_source = engine.extract(
            second, root / "generation-2-extracted", root / "state-2", port
        )
        self.assertEqual(compare(authored, load(generation_two_source).value), ())


if __name__ == "__main__":
    unittest.main()
