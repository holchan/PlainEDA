"""Four disjoint Physical Region-Class owners through public source reconstruction."""

import os
import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine, source
from plaineda.board.comparison import compare
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_regions import four_region_class_board
from tests.native import test_board_regions as region_foundation
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeFourRegionTests(unittest.TestCase):
    def test_four_region_owners_survive_normal_debug_and_relocated_generation_two(self):
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path(os.environ["TEMP"]) / "plaineda-native-tests")
            )
        )
        root = base / "four-region-class" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board four-Region normal/debug evidence: {root}", flush=True)
        authored = four_region_class_board()
        manifest = source.write_source(authored, root / "authored/board.toml")
        expected = source.load(manifest).value
        source_guard = content_digest(manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)
        first = engine.build(manifest, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)
        self.assertEqual(content_digest(manifest.parent), source_guard)
        region_foundation.NativeBoardRegionTests._assert_region_state(
            self, first, root / "first-literal", runtime, expected
        )
        first_reopened = port.observe_reopened(first, root / "first-independent")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(expected, first_reopened.board), ())
        extracted = {}
        for mode in ("normal", "debug"):
            extracted[mode] = engine.extract(
                first,
                root / (mode + "-source"),
                root / (mode + "-state"),
                port,
                mode=mode,
                operation_report_output=root / (mode + "-report.toml"),
            )
            actual = source.load(extracted[mode], SourceGraph(portable=True)).value
            self.assertEqual(compare(expected, actual), ())
        self.assertEqual(content_digest(first), native_guard)
        self.assertEqual(
            source.data(source.load(extracted["normal"]).value),
            source.data(source.load(extracted["debug"]).value),
        )
        canonical = source.write_source(
            source.load(extracted["normal"]).value, root / "canonical/board.toml"
        )
        self.assertEqual(
            {
                p.relative_to(canonical.parent): p.read_bytes()
                for p in canonical.parent.rglob("*.toml")
            },
            {
                p.relative_to(extracted["normal"].parent): p.read_bytes()
                for p in extracted["normal"].parent.rglob("*.toml")
            },
        )
        self.assertTrue(
            all(p.suffix == ".toml" for p in extracted["normal"].parent.rglob("*") if p.is_file())
        )
        relocated = root / "relocated"
        shutil.move(extracted["normal"].parent, relocated)
        retire(root, manifest.parent, "retired-authored")
        retire(root, first, "retired-first.brd")
        relocated_manifest = relocated / "board.toml"
        relocated_guard = content_digest(relocated)
        second = engine.build(relocated_manifest, root / "second.brd", root / "second-state", port)
        self.assertEqual(content_digest(relocated), relocated_guard)
        region_foundation.NativeBoardRegionTests._assert_region_state(
            self, second, root / "second-literal", runtime, expected
        )
        reopened = port.observe_reopened(second, root / "second-independent")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(expected, reopened.board), ())
        final = engine.extract(second, root / "second-source", root / "second-state", port)
        self.assertEqual(
            compare(expected, source.load(final, SourceGraph(portable=True)).value), ()
        )
