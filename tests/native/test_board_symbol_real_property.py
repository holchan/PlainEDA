"""Opt-in Allegro proof for REAL properties owned by placed symbols."""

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
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board
from tests.native.test_board import retire

NATIVE_ROOT = Path(os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", ROOT / ".plaineda/native-tests"))


def authored(root: Path, value: D) -> m.Board:
    board = component_board(root, 2)
    first, second = board.placement.components
    return replace(
        board,
        properties=m.BoardProperties(
            definitions=(m.PropertyDefinition("BOARD_SYMBOL_RATIO", "REAL", ("symbols",)),)
        ),
        placement=m.BoardPlacement(
            (
                replace(first, properties=(m.Property("BOARD_SYMBOL_RATIO", value),)),
                second,
            )
        ),
    )


def symbols(observed: Observation) -> dict[str, NativeObject]:
    components = related(
        observed.object(observed.root).attributes.get("components"), observed
    )
    result: dict[str, NativeObject] = {}
    for component in components:
        name = component.attributes.get("name")
        symbol = component.attributes.get("symbol")
        if isinstance(name, str) and isinstance(symbol, Foreign):
            result[name] = observed.object(symbol.representation)
    return result


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardSymbolRealPropertyTests(unittest.TestCase):
    def test_symbol_real_roundtrip_source_only_generation_two(self):
        root = NATIVE_ROOT / "board-symbol-real-property" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board placed-symbol REAL property evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)

        expected = authored(root / "exact", D("1.23457"))
        source = write_source(expected, root / "exact" / "authoring" / "board.toml")
        first = engine.build(
            source,
            root / "exact" / "generation-1.brd",
            root / "exact" / "state-1",
            port,
        )
        first_guard = content_digest(first)
        reopened = port.observe_reopened(first, root / "exact" / "generation-1-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(expected, reopened.board), ())
        self.assertEqual(content_digest(first), first_guard)

        raw = observe(first, root / "exact" / "generation-1-raw", runtime)
        placed = symbols(raw)
        self.assertEqual(set(placed), {"R1", "R2"})
        self.assertEqual(
            dict(placed["R1"].properties or ()),
            {"BOARD_SYMBOL_RATIO": "1.23457"},
        )
        self.assertFalse(placed["R2"].properties)

        extracted = engine.extract(
            first,
            root / "exact" / "generation-1-extracted",
            root / "exact" / "state-1",
            port,
            mode="normal",
        )
        generation_one_source = load(extracted).value
        self.assertEqual(compare(expected, generation_one_source), ())
        self.assertEqual(
            generation_one_source.placement.components[0].properties,
            (m.Property("BOARD_SYMBOL_RATIO", D("1.23457")),),
        )
        source_guard = content_digest(extracted.parent)

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "exact" / "definition-source", "retired-definition-source"),
            (root / "exact" / "source-state", "retired-source-state"),
            (root / "exact" / "state-1", "retired-state-1"),
            (first, "retired-generation-1.brd"),
            (root / "exact" / "generation-1-reopen", "retired-generation-1-reopen"),
            (root / "exact" / "generation-1-raw", "retired-generation-1-raw"),
        ):
            retire(root / "exact", path, name)

        second = engine.build(
            extracted,
            root / "exact" / "generation-2.brd",
            root / "exact" / "state-2",
            port,
        )
        second_guard = content_digest(second)
        second_reopened = port.observe_reopened(
            second, root / "exact" / "generation-2-reopen"
        )
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(generation_one_source, second_reopened.board), ())
        self.assertEqual(content_digest(second), second_guard)
        second_source = engine.extract(
            second,
            root / "exact" / "generation-2-extracted",
            root / "exact" / "state-2",
            port,
        )
        self.assertEqual(compare(expected, load(second_source).value), ())
        self.assertEqual(content_digest(extracted.parent), source_guard)

    def test_symbol_real_precision_loss_fails_closed_without_publication(self):
        precision_root = NATIVE_ROOT / "board-symbol-real-property" / str(uuid4())
        precision_root.mkdir(parents=True)
        print(f"Board placed-symbol REAL precision-loss evidence: {precision_root}", flush=True)
        high_precision = authored(precision_root, D("1.23456789"))
        high_precision_source = write_source(
            high_precision, precision_root / "authoring" / "board.toml"
        )
        source_before = content_digest(high_precision_source.parent)
        target = precision_root / "must-not-publish.brd"

        port = AllegroBoardPort(Runtime.discover(timeout=240))
        with self.assertRaises(PlainEDAError) as caught:
            engine.build(high_precision_source, target, precision_root / "state", port)
        self.assertEqual(
            caught.exception.diagnostic.code, "BOARD_NATIVE_SEMANTIC_MISMATCH"
        )
        self.assertEqual(
            caught.exception.diagnostic.location,
            "placement.components[0].properties[0].value",
        )
        self.assertEqual(content_digest(high_precision_source.parent), source_before)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
