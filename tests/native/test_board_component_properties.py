"""Occurrence-local component assignments retain their placed-symbol owner."""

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
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board
from tests.native.test_board import retire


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


def dictionaries(observed: Observation) -> dict[str, Fields]:
    records = dict(observed.inventory).get("property_definitions")
    if not isinstance(records, tuple):
        raise AssertionError("Property dictionary inventory was not observed.")
    result: dict[str, Fields] = {}
    for record in records:
        fields = Fields.from_native(record)
        name = fields.get("name")
        if isinstance(name, str):
            result[name.casefold()] = fields
    return result


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardComponentPropertyTests(unittest.TestCase):
    def test_occurrence_assignments_build_edit_extract_and_rebuild_in_isolation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board component property evidence: {root}", flush=True)
        root.mkdir(parents=True)
        definitions = (
            m.PropertyDefinition("BOARD_OCC_NOTE", "STRING", ("symbols",)),
            m.PropertyDefinition("BOARD_OCC_COUNT", "INTEGER", ("symbols",)),
            m.PropertyDefinition("BOARD_OCC_UNUSED", "STRING", ("symbols",)),
        )
        authored = component_board(root, 2)
        first, second = authored.placement.components
        first = replace(
            first,
            fixed=True,
            properties=(
                m.Property("BOARD_OCC_NOTE", "source-value"),
                m.Property("BOARD_OCC_COUNT", 7),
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

        reopened = observe(native, root / "baseline-independent", runtime)
        occurrences = symbols(reopened)
        self.assertEqual(set(occurrences), {"R1", "R2"})
        self.assertEqual(
            dict(occurrences["R1"].properties or ()),
            {"FIXED": True, "BOARD_OCC_NOTE": "source-value", "BOARD_OCC_COUNT": "7"},
        )
        self.assertFalse(occurrences["R2"].properties)
        dictionary_rows = dictionaries(reopened)
        self.assertEqual(dictionary_rows["board_occ_note"].get("useCount"), 1)
        self.assertEqual(dictionary_rows["board_occ_count"].get("useCount"), 1)
        self.assertEqual(dictionary_rows["board_occ_unused"].get("useCount"), 0)

        runtime.run(
            root / "native-value-edit",
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach component (axlDBGetDesign)->components "
                    '(when (equal component->name "R1") (setq selected component)))',
                    '(unless selected (error "COMPONENT_MISSING"))',
                    '(unless (axlDBDeleteProp selected->symbol "BOARD_OCC_NOTE") '
                    '(error "PROPERTY_DELETE_FAILED"))',
                    '(unless (axlDBAddProp (list selected->symbol) '
                    '(list (list "BOARD_OCC_NOTE" "native-edited"))) '
                    '(error "PROPERTY_EDIT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=native,
            required=(*BASE_FUNCTIONS, "axlDBDeleteProp", "axlDBAddProp"),
        )
        edited = root / "native-value-edit/result.brd"
        after_edit = observe(edited, root / "edited-independent", runtime)
        edited_symbols = symbols(after_edit)
        self.assertEqual(
            dict(edited_symbols["R1"].properties or ()),
            {"FIXED": True, "BOARD_OCC_NOTE": "native-edited", "BOARD_OCC_COUNT": "7"},
        )
        self.assertFalse(edited_symbols["R2"].properties)
        edited_rows = dictionaries(after_edit)
        self.assertEqual(edited_rows["board_occ_note"].get("useCount"), 1)
        self.assertEqual(edited_rows["board_occ_count"].get("useCount"), 1)
        self.assertEqual(edited_rows["board_occ_unused"].get("useCount"), 0)

        expected_first = replace(
            first,
            properties=(
                m.Property("BOARD_OCC_NOTE", "native-edited"),
                m.Property("BOARD_OCC_COUNT", 7),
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
            second_native, root / "generation-two-extracted", root / "generation-two-state", port
        )
        self.assertEqual(compare(expected, load(second_source).value), ())
        self.assertEqual(content_digest(extracted.parent), source_guard)
