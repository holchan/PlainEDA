"""A Board owns user-property declarations independently of occurrence values."""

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
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board
from tests.native.test_board import retire


def property_rows(observed: Observation) -> dict[str, Fields]:
    raw = dict(observed.inventory).get("property_definitions")
    if not isinstance(raw, tuple):
        raise AssertionError("Property dictionary inventory was not observed.")
    result: dict[str, Fields] = {}
    for row in raw:
        fields = Fields.from_native(row)
        name = fields.get("name")
        if isinstance(name, str):
            result[name.casefold()] = fields
    return result


def component_symbols(observed: Observation) -> dict[str, NativeObject]:
    from plaineda.native.allegro.contacts import related

    result: dict[str, NativeObject] = {}
    root = observed.object(observed.root)
    for component in related(root.attributes.get("components"), observed):
        name = component.attributes.get("name")
        reference = component.attributes.get("symbol")
        if isinstance(name, str) and isinstance(reference, Foreign):
            result[name] = observed.object(reference.representation)
    return result


def inventory_names(observed: Observation, name: str) -> set[str]:
    values = dict(observed.inventory).get(name)
    if not isinstance(values, tuple) or any(not isinstance(value, str) for value in values):
        raise AssertionError(f"{name} property inventory was not observed.")
    return {value.casefold() for value in values if isinstance(value, str)}


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardPropertyDictionaryTests(unittest.TestCase):
    def test_typed_declarations_survive_assignment_and_occurrence_removal(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board property dictionary evidence: {root}", flush=True)
        definitions = (
            m.PropertyDefinition("BOARD_OCC_NOTE", "STRING", ("symbols",)),
            m.PropertyDefinition("BOARD_OCC_COUNT", "INTEGER", ("symbols",)),
            m.PropertyDefinition("BOARD_UNUSED_NOTE", "STRING", ("symbols",)),
        )
        authored = replace(
            component_board(root, 2), properties=m.BoardProperties(definitions=definitions)
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = engine.build(source, root / "baseline.brd", root / "state", port)
        baseline = observe(native, root / "baseline-independent", runtime)
        expected_names = {"board_occ_note", "board_occ_count", "board_unused_note"}
        baseline_rows = property_rows(baseline)
        self.assertTrue(expected_names <= inventory_names(baseline, "property_user"))
        self.assertTrue(expected_names <= inventory_names(baseline, "property_visibility"))
        for key in expected_names:
            self.assertEqual(baseline_rows[key].get("useCount"), 0)
        self.assertEqual(baseline_rows["board_occ_note"].get("dataType"), "STRING")
        self.assertEqual(baseline_rows["board_occ_count"].get("dataType"), "INTEGER")
        self.assertEqual(baseline_rows["board_unused_note"].get("dataType"), "STRING")
        self.assertTrue(baseline_rows["board_occ_note"].get("readOnly"))
        self.assertTrue(baseline_rows["board_occ_note"].get("write"))

        runtime.run(
            root / "assign",
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach component (axlDBGetDesign)->components "
                    '(when (equal component->name "R1") (setq selected component)))',
                    '(unless selected (error "COMPONENT_MISSING"))',
                    "(unless (axlDBAddProp (list selected->symbol) "
                    '(list (list "BOARD_OCC_NOTE" "alpha") '
                    '(list "BOARD_OCC_COUNT" 7))) (error "PROPERTY_ASSIGNMENT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=native,
            required=(*BASE_FUNCTIONS, "axlDBAddProp"),
        )
        assigned = root / "assign/result.brd"
        first = observe(assigned, root / "assigned-independent", runtime)
        first_rows = property_rows(first)
        for key in expected_names:
            self.assertTrue(key in first_rows)
        self.assertEqual(first_rows["board_occ_note"].get("objects"), ("symbols",))
        self.assertEqual(first_rows["board_occ_count"].get("objects"), ("symbols",))
        self.assertEqual(first_rows["board_unused_note"].get("objects"), ("symbols",))
        self.assertEqual(first_rows["board_occ_note"].get("useCount"), 1)
        self.assertEqual(first_rows["board_occ_count"].get("useCount"), 1)
        self.assertEqual(first_rows["board_unused_note"].get("useCount"), 0)
        first_symbols = component_symbols(first)
        self.assertEqual(
            dict(first_symbols["R1"].properties or ()),
            {"BOARD_OCC_NOTE": "alpha", "BOARD_OCC_COUNT": "7"},
        )
        self.assertFalse(first_symbols["R2"].properties)

        runtime.run(
            root / "delete-assignments",
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach component (axlDBGetDesign)->components "
                    '(when (equal component->name "R1") (setq selected component)))',
                    '(unless selected (error "COMPONENT_MISSING"))',
                    '(unless (axlDBDeleteProp selected->symbol "BOARD_OCC_NOTE") '
                    '(error "STRING_ASSIGNMENT_DELETE_FAILED"))',
                    '(unless (axlDBDeleteProp selected->symbol "BOARD_OCC_COUNT") '
                    '(error "INTEGER_ASSIGNMENT_DELETE_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=assigned,
            required=(*BASE_FUNCTIONS, "axlDBDeleteProp"),
        )
        unassigned = root / "delete-assignments/result.brd"
        second = observe(unassigned, root / "unassigned-independent", runtime)
        second_rows = property_rows(second)
        first_use_counts = {
            "board_occ_note": 1,
            "board_occ_count": 1,
            "board_unused_note": 0,
        }
        for key in expected_names:
            before = dict(first_rows[key].entries)
            after = dict(second_rows[key].entries)
            self.assertEqual(after.pop("useCount"), 0)
            self.assertEqual(before.pop("useCount"), first_use_counts[key])
            self.assertEqual(after, before)
        self.assertFalse(component_symbols(second)["R1"].properties)

        runtime.run(
            root / "delete-occurrence",
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach component (axlDBGetDesign)->components "
                    '(when (equal component->name "R1") (setq selected component)))',
                    '(unless selected (error "COMPONENT_MISSING"))',
                    '(unless (axlDeleteObject selected) (error "COMPONENT_DELETE_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=unassigned,
            required=(*BASE_FUNCTIONS, "axlDeleteObject"),
        )
        removed = root / "delete-occurrence/result.brd"
        third = observe(removed, root / "removed-independent", runtime)
        third_rows = property_rows(third)
        for key in expected_names:
            self.assertEqual(third_rows[key].entries, second_rows[key].entries)
        self.assertEqual(set(component_symbols(third)), {"R2"})

        extracted = engine.extract(removed, root / "extracted", root / "state", port)
        expected = replace(
            authored,
            placement=m.BoardPlacement((authored.placement.components[1],)),
        )
        self.assertEqual(compare(expected, load(extracted).value), ())
        guard = content_digest(extracted.parent)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-state"),
            (root / "baseline-independent", "retired-baseline-independent"),
            (root / "assigned-independent", "retired-assigned-independent"),
            (root / "unassigned-independent", "retired-unassigned-independent"),
            (root / "removed-independent", "retired-removed-independent"),
            (root / "assign", "retired-assign"),
            (root / "delete-assignments", "retired-delete-assignments"),
            (root / "delete-occurrence", "retired-delete-occurrence"),
            (native, "retired-baseline.brd"),
        ):
            retire(root, path, name)
        second_native = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second_native, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), guard)
