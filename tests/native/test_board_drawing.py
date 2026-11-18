"""One bounded Board Drawing path through G1, extraction and source-only G2."""

import json
import os
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.capabilities import Feature, Gate, Status
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board import port as board_port
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime

ROOT = Path(__file__).resolve().parents[2]


def _retire(root: Path, path: Path, name: str) -> Path:
    owned = root.resolve()
    source_path = path.resolve()
    destination = (root / name).resolve()
    if not source_path.is_relative_to(owned) or not destination.is_relative_to(owned):
        raise ValueError("Drawing evidence retirement must stay inside the test root.")
    source_path.rename(destination)
    return destination


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardDrawingTests(unittest.TestCase):
    def test_board_owned_drawing_path_reopens_extracts_and_rebuilds_generation_two(self) -> None:
        root = ROOT / ".plaineda/native-tests" / f"board-drawing-line-{uuid4()}"
        root.mkdir(parents=True)
        print(f"Board drawing evidence: {root}", flush=True)

        units = Units("mm", 4)
        geometry = GeometryPath(
            (Line(Point(D("10"), D("10")), Point(D("14"), D("12"))),)
        )
        drawing = m.Drawing(
            m.MechanicalRole.DRAWING,
            geometry,
            "BOARD GEOMETRY/OUTLINE",
            D("0.2"),
        )
        authored = replace(
            from_data(blank(unit=units.name, accuracy=units.accuracy)),
            drawing=m.BoardDrawing(geometry=(drawing,)),
        )
        source = write_source(authored, root / "authoring" / "board.toml")
        runtime = Runtime.discover(timeout=180)
        port = AllegroBoardPort(runtime)

        generation_one = engine.build(source, root / "generation-one.brd", root / "state", port)
        first_reopened = port.observe_reopened(generation_one, root / "generation-one-reopen")
        self.assertEqual(first_reopened.unknowns, ())
        self.assertEqual(compare(authored, first_reopened.board), ())
        self.assertEqual(first_reopened.board.drawing, authored.drawing)

        generation_one_source = engine.extract(
            generation_one, root / "generation-one-source", root / "state", port
        )
        self.assertEqual(compare(authored, load(generation_one_source).value), ())
        input_source_hash = content_digest(source.parent)
        generation_one_hash = content_digest(generation_one)
        generation_one_source_hash = content_digest(generation_one_source.parent)

        _retire(root, source.parent, "retired-authoring")
        _retire(root, generation_one, "retired-generation-one.brd")
        generation_two = engine.build(
            generation_one_source, root / "generation-two.brd", root / "state", port
        )
        second_reopened = port.observe_reopened(generation_two, root / "generation-two-reopen")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(authored, second_reopened.board), ())
        self.assertEqual(second_reopened.board.drawing, authored.drawing)

        generation_two_source = engine.extract(
            generation_two, root / "generation-two-source", root / "state", port
        )
        self.assertEqual(compare(authored, load(generation_two_source).value), ())
        print(
            "BOARD_DRAWING_EVIDENCE="
            + json.dumps(
                {
                    "native_release": runtime.release,
                    "native_product": runtime.product,
                    "units": f"{units.name}/{units.accuracy}",
                    "layer": drawing.layer,
                    "geometry": "one open Line from (10, 10) to (14, 12)",
                    "width_mm": "0.2",
                    "g1_sha256": generation_one_hash,
                    "g1_source_sha256": generation_one_source_hash,
                    "g2_sha256": content_digest(generation_two),
                    "g2_source_sha256": content_digest(generation_two_source.parent),
                    "retired_input_source_sha256": input_source_hash,
                },
                sort_keys=True,
            ),
            flush=True,
        )

    def test_board_owned_multisegment_chain_reopens_extracts_and_rebuilds_generation_two(
        self,
    ) -> None:
        root = ROOT / ".plaineda/native-tests" / "board-drawing-chain-task179-630e36d"
        root.mkdir(parents=True)
        print(f"Board drawing chain evidence: {root}", flush=True)

        units = Units("mm", 4)
        geometry = GeometryPath(
            (
                Line(Point(D("10"), D("10")), Point(D("12"), D("10"))),
                Line(Point(D("12"), D("10")), Point(D("14"), D("12"))),
            )
        )
        drawing = m.Drawing(
            m.MechanicalRole.DRAWING,
            geometry,
            "BOARD GEOMETRY/OUTLINE",
            D("0.2"),
        )
        authored = replace(
            from_data(blank(unit=units.name, accuracy=units.accuracy)),
            drawing=m.BoardDrawing(geometry=(drawing,)),
        )
        source = write_source(authored, root / "authoring" / "board.toml")
        runtime = Runtime.discover(timeout=180)
        gates = tuple(
            Gate(
                gate.feature,
                Status.SUPPORTED,
                "Test-only candidate gate for the scheduled native discriminator.",
            )
            if gate.feature is Feature.DRAWING_MULTI_SEGMENT
            else gate
            for gate in board_port.PROFILE.gates
        )
        candidate_profile = replace(board_port.PROFILE, gates=gates)

        # Keep multi-segment capability test-only until this exact native oracle passes.
        with patch.object(board_port, "PROFILE", candidate_profile):
            port = AllegroBoardPort(runtime)
            generation_one = engine.build(
                source, root / "generation-one.brd", root / "state", port
            )
            first_reopened = port.observe_reopened(
                generation_one, root / "generation-one-reopen"
            )
            self.assertEqual(first_reopened.unknowns, ())
            self.assertEqual(compare(authored, first_reopened.board), ())
            self.assertEqual(first_reopened.board.drawing, authored.drawing)

            generation_one_source = engine.extract(
                generation_one, root / "generation-one-source", root / "state", port
            )
            self.assertEqual(compare(authored, load(generation_one_source).value), ())
            input_source_hash = content_digest(source.parent)
            generation_one_hash = content_digest(generation_one)
            generation_one_source_hash = content_digest(generation_one_source.parent)

            _retire(root, source.parent, "retired-authoring")
            _retire(root, generation_one, "retired-generation-one.brd")
            generation_two = engine.build(
                generation_one_source, root / "generation-two.brd", root / "state", port
            )
            second_reopened = port.observe_reopened(
                generation_two, root / "generation-two-reopen"
            )
            self.assertEqual(second_reopened.unknowns, ())
            self.assertEqual(compare(authored, second_reopened.board), ())
            self.assertEqual(second_reopened.board.drawing, authored.drawing)

            generation_two_source = engine.extract(
                generation_two, root / "generation-two-source", root / "state", port
            )
            self.assertEqual(compare(authored, load(generation_two_source).value), ())
            print(
                "BOARD_DRAWING_CHAIN_EVIDENCE="
                + json.dumps(
                    {
                        "native_release": runtime.release,
                        "native_product": runtime.product,
                        "units": f"{units.name}/{units.accuracy}",
                        "layer": drawing.layer,
                        "geometry": "two open connected Lines: (10,10)->(12,10)->(14,12)",
                        "width_mm": "0.2",
                        "g1_sha256": generation_one_hash,
                        "g1_source_sha256": generation_one_source_hash,
                        "g2_sha256": content_digest(generation_two),
                        "g2_source_sha256": content_digest(generation_two_source.parent),
                        "retired_input_source_sha256": input_source_hash,
                    },
                    sort_keys=True,
                ),
                flush=True,
            )


if __name__ == "__main__":
    unittest.main()
