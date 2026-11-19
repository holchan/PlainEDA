"""Definition and occurrence counts follow semantic relationships, not fixture limits."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_scale import scale_board
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardScaleTests(unittest.TestCase):
    def test_four_definitions_twelve_occurrences_source_only_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board scale evidence: {root}", flush=True)
        authored = scale_board(root)
        source = write_source(authored, root / "authored/board.toml")
        guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        def check_native(native, directory):
            observed = observe(native, directory, runtime)
            design = observed.object(observed.root)
            packages = tuple(
                item
                for item in related(design.attributes.get("symdefs"), observed)
                if item.attributes.get("type") == "PACKAGE"
            )
            self.assertCountEqual(
                [item.attributes.get("name") for item in packages],
                ["R0402", "C0402", "U0402", "J0402"],
            )
            self.assertEqual(len(related(design.attributes.get("components"), observed)), 12)
            self.assertCountEqual(
                [
                    item.attributes.get("name")
                    for item in related(design.attributes.get("padstacks"), observed)
                ],
                ["SMD_SHARED", "SMD_SECOND", "SMD_SINGLE"],
            )

        check_native(first, root / "first-independent")
        self.assertEqual(content_digest(source.parent), guard)
        self.assertEqual(content_digest(first), native_guard)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definitions", "retired-definitions"),
            (root / "definition-state", "retired-definition-state"),
            (root / "state", "retired-state"),
            (root / "first-independent", "retired-first-independent"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        actual = load(repeated).value
        self.assertEqual(compare(authored, actual), ())
        self.assertEqual(len(actual.footprints), 4)
        self.assertEqual(len(actual.placement.components), 12)
        self.assertEqual(content_digest(extracted.parent), guard)
        check_native(second, root / "second-independent")
