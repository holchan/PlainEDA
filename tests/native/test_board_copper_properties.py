"""Opt-in native proof for typed properties owned by static copper shapes."""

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
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_copper import copper_board

NATIVE_ROOT = Path(os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", ROOT / ".plaineda/native-tests"))


def _shape_for(test: unittest.TestCase, observed: Observation, net_name: str) -> NativeObject:
    nets = {
        item.attributes.get("name"): item
        for item in observed.objects
        if item.attributes.get("objType") == "net"
    }
    net = nets[net_name]
    result = []
    for item in observed.objects:
        if item.attributes.get("objType") != "shape":
            continue
        relation = item.attributes.get("net")
        if isinstance(relation, Foreign) and observed.object(relation.representation) == net:
            result.append(item)
    test.assertEqual(len(result), 1, f"Expected one authored copper shape on {net_name}.")
    return result[0]


def _board_shape_for(test: unittest.TestCase, board: m.Board, net_name: str) -> m.CopperShape:
    result = [item for item in board.copper.shapes if item.net == net_name]
    test.assertEqual(len(result), 1, f"Expected one authored copper shape on {net_name}.")
    return result[0]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardCopperPropertyTests(unittest.TestCase):
    def test_static_shape_properties_survive_reopen_extraction_and_source_only_generation_two(self):
        root = NATIVE_ROOT / "board-copper-properties" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board static copper property evidence: {root}", flush=True)

        base = copper_board()
        top, bottom = base.copper.shapes
        authored = replace(
            base,
            copper=replace(
                base.copper,
                shapes=(
                    replace(top, properties=(m.Property("COPPER_NOTE", "top pour"),)),
                    replace(
                        bottom,
                        properties=(
                            m.Property("COPPER_CODE", 17),
                            m.Property("COPPER_FACTOR", D("1.23457")),
                        ),
                    ),
                ),
            ),
            properties=m.BoardProperties(
                definitions=(
                    m.PropertyDefinition("COPPER_NOTE", "STRING", ("shapes",)),
                    m.PropertyDefinition("COPPER_CODE", "INTEGER", ("shapes",)),
                    m.PropertyDefinition("COPPER_FACTOR", "REAL", ("shapes",)),
                )
            ),
        )
        source = write_source(authored, root / "authoring" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "generation-1.brd", root / "state-1", port)
        first_digest = content_digest(first)
        reopened = port.observe_reopened(first, root / "generation-1-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(authored, reopened.board), ())
        self.assertEqual(content_digest(first), first_digest)
        reopened_bottom = next(
            item for item in reopened.board.copper.shapes if item.net == "BOTTOM_NET"
        )
        self.assertEqual(
            reopened_bottom.properties,
            (
                m.Property("COPPER_CODE", 17),
                m.Property("COPPER_FACTOR", D("1.23457")),
            ),
        )

        raw = observe(first, root / "generation-1-raw-observation", runtime)
        self.assertEqual(
            dict(_shape_for(self, raw, "TOP_NET").properties or ()),
            {"COPPER_NOTE": "top pour"},
        )
        self.assertEqual(
            dict(_shape_for(self, raw, "BOTTOM_NET").properties or ()),
            {"COPPER_CODE": "17", "COPPER_FACTOR": "1.23457"},
        )
        definitions = tuple(
            Fields.from_native(row) for row in dict(raw.inventory)["property_definitions"]
        )
        for name in ("COPPER_NOTE", "COPPER_CODE", "COPPER_FACTOR"):
            with self.subTest(definition=name):
                definition = next(item for item in definitions if item.get("name") == name)
                self.assertEqual(definition.get("objects"), ("shapes",))
                self.assertEqual(definition.get("useCount"), 1)

        extracted_one = engine.extract(
            first, root / "generation-1-extracted", root / "state-1", port, mode="normal"
        )
        generation_one_source = load(extracted_one).value
        self.assertEqual(compare(authored, generation_one_source), ())
        generation_one_top = next(
            item for item in generation_one_source.copper.shapes if item.net == top.net
        )
        self.assertEqual(
            generation_one_top.properties,
            authored.copper.shapes[0].properties,
        )
        generation_one_bottom = next(
            item for item in generation_one_source.copper.shapes if item.net == bottom.net
        )
        self.assertEqual(
            generation_one_bottom.properties,
            authored.copper.shapes[1].properties,
        )

        second = engine.build(extracted_one, root / "generation-2.brd", root / "state-2", port)
        second_digest = content_digest(second)
        second_reopened = port.observe_reopened(second, root / "generation-2-reopen")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(generation_one_source, second_reopened.board), ())
        self.assertEqual(content_digest(second), second_digest)

        extracted_two = engine.extract(
            second, root / "generation-2-extracted", root / "state-2", port, mode="normal"
        )
        self.assertEqual(compare(authored, load(extracted_two).value), ())

        high_precision = replace(
            authored,
            copper=replace(
                authored.copper,
                shapes=(
                    authored.copper.shapes[0],
                    replace(
                        authored.copper.shapes[1],
                        properties=(
                            m.Property("COPPER_CODE", 17),
                            m.Property("COPPER_FACTOR", D("1.23456789")),
                        ),
                    ),
                ),
            ),
        )
        high_precision_source = write_source(
            high_precision, root / "high-precision-authoring" / "board.toml"
        )
        high_precision_inputs = content_digest(high_precision_source.parent)
        high_precision_output = root / "high-precision.brd"

        class RecordingPort:
            def __init__(self):
                self.profile = port.profile
                self.build_plan = None
                self.reopened = None

            def preflight(self, board: m.Board) -> None:
                port.preflight(board)

            def materialize(self, plan, staging):
                self.build_plan = plan
                return port.materialize(plan, staging)

            def observe_reopened(self, native, staging):
                self.reopened = port.observe_reopened(native, staging)
                return self.reopened

        recording_port = RecordingPort()
        with self.assertRaises(PlainEDAError) as caught:
            engine.build(
                high_precision_source,
                high_precision_output,
                root / "high-precision-state",
                recording_port,
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_SEMANTIC_MISMATCH")
        self.assertIn("copper.shapes", caught.exception.diagnostic.location)
        self.assertIn("properties", caught.exception.diagnostic.location)
        self.assertIsNotNone(recording_port.build_plan)
        self.assertEqual(
            _board_shape_for(self, recording_port.build_plan.board, "BOTTOM_NET").properties,
            _board_shape_for(self, high_precision, "BOTTOM_NET").properties,
        )
        self.assertIsNotNone(recording_port.reopened)
        reopened_high_precision = next(
            item
            for item in recording_port.reopened.board.copper.shapes
            if item.net == "BOTTOM_NET"
        )
        self.assertEqual(
            reopened_high_precision.properties,
            (
                m.Property("COPPER_CODE", 17),
                m.Property("COPPER_FACTOR", D("1.23457")),
            ),
        )
        self.assertEqual(content_digest(high_precision_source.parent), high_precision_inputs)
        self.assertFalse(high_precision_output.exists())


if __name__ == "__main__":
    unittest.main()
