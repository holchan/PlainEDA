"""Native candidate: Task170 routing/Regions composed with the circular local pin recipe."""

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

from plaineda.board import engine, source
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import Padstack
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_sources
from tests.fixtures.board_real_components import real_component_region_board

NATIVE_ROOT = Path(
    os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
)


def _circular_recipe() -> Padstack:
    base = component_sources().padstacks[0]
    return replace(
        base,
        id=EntityId("BOARD_CIRCULAR_PAD"),
        name="BOARD_CIRCULAR_PAD",
        pads=tuple(
            replace(pad, shape="CIRCLE", width=D("0.9"), height=D("0.9"))
            for pad in base.pads
        ),
    )


def _task170_with_circular_pin(root: Path) -> m.Board:
    root.mkdir(parents=True, exist_ok=True)
    board = real_component_region_board(root / "definitions", routed=True)
    recipe = _circular_recipe()
    components = tuple(
        replace(component, pin_overrides=(m.PinOverride("2", padstack=recipe.name),))
        if component.refdes == "R1"
        else component
        for component in board.placement.components
    )
    return replace(
        board,
        padstacks=(*board.padstacks, recipe),
        placement=replace(board.placement, components=components),
    )


def _assert_composed_source(test: unittest.TestCase, authored: m.Board, actual: m.Board) -> None:
    test.assertEqual(compare(authored, actual), ())
    test.assertEqual(len(actual.routing.routes), 4)
    test.assertEqual(len(actual.routing.vias), 2)
    test.assertEqual(len(actual.constraints.regions), 2)
    test.assertEqual(
        {item.refdes: item.pin_overrides for item in actual.placement.components},
        {
            "R1": (m.PinOverride("2", padstack="BOARD_CIRCULAR_PAD"),),
            "C1": (),
        },
    )
    recipe = next(item for item in actual.padstacks if item.name == "BOARD_CIRCULAR_PAD")
    test.assertTrue(recipe.pads)
    test.assertTrue(all(pad.shape == "CIRCLE" for pad in recipe.pads))
    test.assertTrue(all((pad.width, pad.height) == (D("0.9"), D("0.9")) for pad in recipe.pads))


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeTask179BoardCompositionTests(unittest.TestCase):
    def test_task170_integrated_route_composes_with_circular_local_pin_padstack(self) -> None:
        root = NATIVE_ROOT / f"task179-board-composition-{uuid4()}"
        root.mkdir(parents=True)
        authored = _task170_with_circular_pin(root / "authored")
        manifest = source.write_source(authored, root / "authored" / "board.toml")
        port = AllegroBoardPort(Runtime.discover(timeout=240))

        native_g1 = engine.build(manifest, root / "generation-one.brd", root / "build-state", port)
        input_digest = content_digest(native_g1)
        reopened = port.inspect_native(native_g1, root / "independent-reopen")
        _assert_composed_source(self, authored, reopened.board)

        sources = {}
        for mode in ("normal", "debug"):
            extracted = engine.extract(
                native_g1,
                root / f"source-{mode}",
                root / f"state-{mode}",
                port,
                mode=mode,
            )
            actual = source.load(extracted).value
            _assert_composed_source(self, authored, actual)
            sources[mode] = source.data(actual)

        self.assertEqual(sources["normal"], sources["debug"])
        self.assertEqual(content_digest(native_g1), input_digest)


if __name__ == "__main__":
    unittest.main()
