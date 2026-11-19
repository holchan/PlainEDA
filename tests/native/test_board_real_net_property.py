"""Public Product roundtrip for one Board Net-owned scalar REAL property."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import Fields, NativeObject
from plaineda.native.allegro.property_values import decode
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board import retire

PROPERTY_NAME = "BOARD_NET_RATIO"


def _net(observed, name: str) -> NativeObject:
    matches = [
        item
        for item in observed.objects
        if item.attributes.get("objType") == "net" and item.attributes.get("name") == name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one native Net {name}, found {len(matches)}.")
    return matches[0]


def _dictionary(observed) -> Fields:
    rows = dict(observed.inventory).get("property_definitions")
    if not isinstance(rows, tuple):
        raise AssertionError("Property dictionary inventory was not observed.")
    matches = [
        fields
        for fields in (Fields.from_native(row) for row in rows)
        if fields.get("name") == PROPERTY_NAME
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one {PROPERTY_NAME} definition, found {len(matches)}.")
    return matches[0]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardRealNetPropertyTests(unittest.TestCase):
    def test_public_build_reopen_extract_source_only_generation_two_and_reopen(self):
        root_base = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = root_base / str(uuid4())
        print(f"Board REAL Net property Product roundtrip: {root}", flush=True)
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank("REAL Net property Product roundtrip", "real-net-property-product")),
            logical=m.BoardLogical(
                (
                    m.Net(
                        "NET_A",
                        properties=(m.Property(PROPERTY_NAME, Decimal("1.25")),),
                    ),
                )
            ),
            properties=m.BoardProperties(
                definitions=(m.PropertyDefinition(PROPERTY_NAME, "REAL", ("nets",)),)
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard = content_digest(first)
        first_observation = observe(first, root / "first-independent", runtime)
        first_net = _net(first_observation, "NET_A")
        self.assertEqual(
            decode(dict(first_net.properties or ())[PROPERTY_NAME], "REAL", Units("mm", 4)),
            Decimal("1.25"),
        )
        first_dictionary = _dictionary(first_observation)
        self.assertEqual(first_dictionary.get("dataType"), "REAL")
        self.assertEqual(first_dictionary.get("objects"), ("nets",))
        self.assertEqual(first_dictionary.get("useCount"), 1)

        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), first_guard)

        # Prove G2 can be built from extracted TOML alone. Retire the original
        # authored source, G1 Board and G1 operational state before building.
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "state", "retired-state"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)

        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        second_observation = observe(second, root / "second-independent", runtime)
        second_net = _net(second_observation, "NET_A")
        self.assertEqual(
            decode(dict(second_net.properties or ())[PROPERTY_NAME], "REAL", Units("mm", 4)),
            Decimal("1.25"),
        )
        self.assertEqual(_dictionary(second_observation).get("objects"), ("nets",))
        repeated = engine.extract(second, root / "second-extracted", root / "second-state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)
        self.assertFalse((root / "first.brd").exists())
        self.assertFalse((root / "authored").exists())
        self.assertEqual(content_digest(root / "retired-first.brd"), first_guard)


if __name__ == "__main__":
    unittest.main()
