"""Generic assignments remain owned by one numbered physical occurrence pin."""

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import NativeObject, Observation
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board
from tests.native.test_board import retire


def terminals(observed: Observation) -> dict[str, NativeObject]:
    return connections.pins(observed)


def custom_properties(item: NativeObject) -> dict[str, object]:
    raw = item.properties
    if raw is None:
        return {}
    return {
        name: value
        for name, value in raw
        if isinstance(name, str)
        and name.casefold() in {"board_pin_note", "board_pin_count"}
    }


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardPinPropertyTests(unittest.TestCase):
    def test_pin_properties_build_edit_extract_and_rebuild_in_isolation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board physical pin property evidence: {root}", flush=True)
        root.mkdir(parents=True)
        definitions = (
            m.PropertyDefinition("BOARD_PIN_NOTE", "STRING", ("pins",)),
            m.PropertyDefinition("BOARD_PIN_COUNT", "INTEGER", ("pins",)),
            m.PropertyDefinition("BOARD_PIN_UNUSED", "STRING", ("pins",)),
        )
        authored = component_board(root, 2)
        first, second = authored.placement.components
        first = replace(
            first,
            pin_overrides=(
                m.PinOverride("1", properties=(m.Property("BOARD_PIN_COUNT", 4),)),
                m.PinOverride("2", properties=(m.Property("BOARD_PIN_NOTE", "source-pin"),)),
            ),
        )
        authored = replace(
            authored,
            properties=m.BoardProperties(definitions=definitions),
            placement=m.BoardPlacement((first, second)),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = engine.build(source, root / "baseline.brd", root / "state", port)

        initial = observe(native, root / "baseline-independent", runtime)
        initial_pins = terminals(initial)
        self.assertEqual(set(initial_pins), {"R1.1", "R1.2", "R2.1", "R2.2"})
        self.assertEqual(
            custom_properties(initial_pins["R1.1"]), {"BOARD_PIN_COUNT": "4"}
        )
        self.assertEqual(
            custom_properties(initial_pins["R1.2"]), {"BOARD_PIN_NOTE": "source-pin"}
        )
        self.assertFalse(custom_properties(initial_pins["R2.1"]))
        self.assertFalse(custom_properties(initial_pins["R2.2"]))

        runtime.run(
            root / "native-value-edit",
            "\n".join(
                (
                    connections.LOOKUP,
                    '(setq selectedPin (pedaBoardPin "R1" "2"))',
                    '(unless (axlDBDeleteProp selectedPin "BOARD_PIN_NOTE") '
                    '(error "PIN_PROPERTY_DELETE_FAILED"))',
                    '(unless (axlDBAddProp (list selectedPin) '
                    '(list (list "BOARD_PIN_NOTE" "native-pin-edit"))) '
                    '(error "PIN_PROPERTY_EDIT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=native,
            required=(*BASE_FUNCTIONS, "axlDBDeleteProp", "axlDBAddProp"),
        )
        edited = root / "native-value-edit/result.brd"
        after_edit = observe(edited, root / "edited-independent", runtime)
        edited_pins = terminals(after_edit)
        self.assertEqual(
            custom_properties(edited_pins["R1.1"]), {"BOARD_PIN_COUNT": "4"}
        )
        self.assertEqual(
            custom_properties(edited_pins["R1.2"]), {"BOARD_PIN_NOTE": "native-pin-edit"}
        )
        self.assertFalse(custom_properties(edited_pins["R2.1"]))
        self.assertFalse(custom_properties(edited_pins["R2.2"]))

        expected_first = replace(
            first,
            pin_overrides=(
                m.PinOverride("1", properties=(m.Property("BOARD_PIN_COUNT", 4),)),
                m.PinOverride("2", properties=(m.Property("BOARD_PIN_NOTE", "native-pin-edit"),)),
            ),
        )
        expected = replace(
            authored, placement=m.BoardPlacement((expected_first, second))
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        source_guard = content_digest(extracted.parent)

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition-source"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-state"),
            (native, "retired-baseline.brd"),
            (edited, "retired-edited.brd"),
            (root / "baseline-independent", "retired-baseline-independent"),
            (root / "edited-independent", "retired-edited-independent"),
            (root / "native-value-edit", "retired-native-value-edit"),
        ):
            retire(root, path, name)
        second_native = engine.build(
            extracted, root / "generation-two.brd", root / "generation-two-state", port
        )
        second_source = engine.extract(
            second_native,
            root / "generation-two-extracted",
            root / "generation-two-state",
            port,
        )
        self.assertEqual(compare(expected, load(second_source).value), ())
        self.assertEqual(content_digest(extracted.parent), source_guard)
