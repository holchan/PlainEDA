"""Named-net property ownership, causal edits and source-only Board reconstruction."""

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
from plaineda.native.allegro.observation import Fields, Foreign
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_connections import routed_component_board
from tests.native.test_board import retire


def nets(observed):
    result = {}
    for item in observed.objects:
        if item.attributes.get("objType") == "net":
            name = item.attributes.get("name")
            if isinstance(name, str) and name:
                result[name] = item
    return result


def dictionary(observed, name):
    records = dict(observed.inventory).get("property_definitions")
    if not isinstance(records, tuple):
        raise AssertionError("Property dictionary inventory was not observed.")
    matches = [Fields.from_native(row) for row in records]
    return next(row for row in matches if row.get("name") == name)


def assert_branch(test, observed, net_name, expected_kinds):
    via = next(
        item
        for item in observed.objects
        if item.attributes.get("objType") == "via"
        and isinstance(item.attributes.get("net"), Foreign)
        and observed.object(item.attributes.get("net").representation).attributes.get("name")
        == net_name
    )
    branch = via.attributes.get("branch")
    test.assertIsInstance(branch, Foreign)
    children = observed.object(branch.representation).attributes.get("children")
    kinds = [observed.object(item.representation).attributes.get("objType") for item in children]
    test.assertCountEqual(kinds, expected_kinds)
    for child in children:
        item = observed.object(child.representation)
        net = item.attributes.get("net")
        test.assertIsInstance(net, Foreign)
        test.assertEqual(observed.object(net.representation).attributes.get("name"), net_name)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardNetPropertyTests(unittest.TestCase):
    def test_net_property_native_edit_and_source_only_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board net-property evidence: {root}", flush=True)
        base = routed_component_board(root)
        definition = m.PropertyDefinition("BOARD_NET_NOTE", "STRING", ("nets",))
        route = replace(base.routing.routes[0], net="NET_C")
        via = replace(base.routing.vias[0], net="NET_C")
        shape = replace(base.copper.shapes[0], net="NET_C")
        authored = replace(
            base,
            logical=m.BoardLogical(
                (
                    m.Net("NET_A", ("R1.1",), (m.Property("BOARD_NET_NOTE", "alpha"),)),
                    m.Net("NET_B", ("R1.2",)),
                    m.Net("NET_C"),
                    m.Net("NET_EMPTY"),
                )
            ),
            routing=replace(base.routing, routes=(route,), vias=(via,)),
            copper=replace(base.copper, shapes=(shape,)),
            properties=m.BoardProperties(definitions=(definition,)),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        initial = observe(first, root / "first-independent", runtime)
        first_nets = nets(initial)
        self.assertEqual(set(first_nets), {"NET_A", "NET_B", "NET_C", "NET_EMPTY"})
        self.assertEqual(dict(first_nets["NET_A"].properties or ()), {"BOARD_NET_NOTE": "alpha"})
        self.assertFalse(first_nets["NET_EMPTY"].properties)
        dictionary_row = dictionary(initial, "BOARD_NET_NOTE")
        self.assertEqual(dictionary_row.get("objects"), ("nets",))
        self.assertEqual(dictionary_row.get("dataType"), "STRING")
        self.assertEqual(dictionary_row.get("useCount"), 1)
        assert_branch(self, initial, "NET_C", ["path", "via", "shape"])
        self.assertEqual(compare(authored, load(engine.extract(
            first, root / "initial-extracted", root / "state", port
        )).value), ())
        native_guard = content_digest(first)

        runtime.run(
            root / "edit",
            "\n".join(
                (
                    "(setq selected nil)",
                    "(setq target nil)",
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_C") (setq target net)))',
                    '(unless target (error "TARGET_NET_MISSING"))',
                    "(foreach component (axlDBGetDesign)->components "
                    '(when (equal component->name "R1") '
                    '(foreach pin component->pins '
                    '(when (equal pin->number "1") (setq selected pin)))))',
                    '(unless selected (error "PIN_MISSING"))',
                    '(unless (axlDBAssignNet selected target) (error "PIN_NET_EDIT_FAILED"))',
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq selected net)))',
                    '(unless selected (error "NET_MISSING"))',
                    '(unless (axlDBDeleteProp selected "BOARD_NET_NOTE") '
                    '(error "NET_PROPERTY_DELETE_FAILED"))',
                    '(unless (axlDBAddProp (list selected) '
                    '(list (list "BOARD_NET_NOTE" "beta"))) '
                    '(error "NET_PROPERTY_EDIT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=first,
            required=(
                *BASE_FUNCTIONS,
                "axlDBAssignNet",
                "axlDBDeleteProp",
                "axlDBAddProp",
            ),
        )
        edited = root / "edit/result.brd"
        changed = observe(edited, root / "edited-independent", runtime)
        changed_nets = nets(changed)
        self.assertEqual(dict(changed_nets["NET_A"].properties or ()), {"BOARD_NET_NOTE": "beta"})
        self.assertEqual(set(changed_nets), set(first_nets))
        self.assertEqual(dictionary(changed, "BOARD_NET_NOTE").get("useCount"), 1)
        assert_branch(self, changed, "NET_C", ["pin", "path", "via", "shape"])
        self.assertEqual(content_digest(first), native_guard)

        expected = replace(
            authored,
            logical=m.BoardLogical(
                (
                    m.Net("NET_A", properties=(m.Property("BOARD_NET_NOTE", "beta"),)),
                    m.Net("NET_B", ("R1.2",)),
                    m.Net("NET_C", ("R1.1",)),
                    m.Net("NET_EMPTY"),
                )
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "first-independent", "retired-first-observation"),
            (root / "edited-independent", "retired-edited-observation"),
            (root / "initial-extracted", "retired-initial-extracted"),
            (root / "edit", "retired-edit"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)
        second_observation = observe(second, root / "second-independent", runtime)
        second_nets = nets(second_observation)
        self.assertEqual(dict(second_nets["NET_A"].properties or ()), {"BOARD_NET_NOTE": "beta"})
        self.assertFalse(second_nets["NET_EMPTY"].properties)
        assert_branch(self, second_observation, "NET_C", ["pin", "path", "via", "shape"])


if __name__ == "__main__":
    unittest.main()
