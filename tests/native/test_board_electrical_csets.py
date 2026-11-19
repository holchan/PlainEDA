"""Board Electrical CSet owner and lock survive independent native reopening."""

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine, model
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.constraints import CSet
from plaineda.native.allegro import constraints as native_constraints
from plaineda.native.allegro.board.observation import observe as observe_board
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardElectricalCSetTests(unittest.TestCase):
    def test_empty_electrical_cset_lock_survives_reopen_and_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board empty Electrical CSet lock evidence: {root}", flush=True)
        cset = CSet("TIMING", "electrical", locked=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=model.BoardConstraints(csets=(cset,)),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        def assert_electrical_owner(native_path: Path, label: str) -> None:
            reopened = port.observe_reopened(native_path, root / f"{label}-reopen")
            self.assertEqual(reopened.unknowns, ())
            self.assertEqual(reopened.board.constraints.csets, (cset,))
            observed = observe_board(native_path, root / f"{label}-inventory", runtime)
            decoded = native_constraints.read(observed, authored.units)
            electrical = tuple(
                value for value in decoded.state.definitions if value.family == "Electrical"
            )
            self.assertEqual(
                tuple((value.name, value.locked, value.values) for value in electrical),
                (("TIMING", True, ()),),
            )

        first = engine.build(source, root / "first.brd", root / "state", port)
        assert_electrical_owner(first, "generation-one")
        extracted = engine.extract(first, root / "generation-one-source", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        assert_electrical_owner(second, "generation-two")
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())


if __name__ == "__main__":
    unittest.main()
