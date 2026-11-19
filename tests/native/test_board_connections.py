"""Pin membership comes from live native pins and survives source-only reconstruction."""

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
from plaineda.core.geometry import Path as Contour
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.geometry_reader import read as read_geometry
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read_units
from tests.fixtures.board_connections import connected_component_board, routed_component_board
from tests.native.test_board import retire


def memberships(observed):
    """Independent assertion over native API records, without the source decoder."""
    result = {}
    for component in related(observed.object(observed.root).attributes.get("components"), observed):
        for pin in related(component.attributes.get("pins"), observed):
            net = pin.attributes.get("net")
            if isinstance(net, Foreign):
                result[component.attributes.get("name") + "." + pin.attributes.get("number")] = (
                    observed.object(net.representation).attributes.get("name")
                )
    return result


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardConnectionTests(unittest.TestCase):
    def check_connected_native_branch(self, actual):
        component = related(actual.object(actual.root).attributes.get("components"), actual)[0]
        pin = next(
            item
            for item in related(component.attributes.get("pins"), actual)
            if item.attributes.get("number") == "1"
        )
        branch = pin.attributes.get("branch")
        self.assertIsInstance(branch, Foreign)
        children = related(actual.object(branch.representation).attributes.get("children"), actual)
        self.assertEqual(len(children), 4)
        self.assertIn(pin.locator, {item.locator for item in children})
        self.assertCountEqual(
            [item.attributes.get("objType") for item in children], ["pin", "path", "via", "shape"]
        )
        for item in children:
            self.assertEqual(item.attributes.get("branch"), branch)
            relation = item.attributes.get("net")
            self.assertIsInstance(relation, Foreign)
            self.assertEqual(actual.object(relation.representation).attributes.get("name"), "NET_A")

    def test_component_pin_route_via_copper_and_source_only_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board component-route evidence: {root}", flush=True)
        authored = routed_component_board(root)
        source = write_source(authored, root / "authored/board.toml")
        guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        actual = observe(first, root / "independent", runtime)
        self.check_connected_native_branch(actual)
        self.assertEqual(memberships(actual), {"R1.1": "NET_A", "R1.2": "NET_B"})
        component = related(actual.object(actual.root).attributes.get("components"), actual)[0]
        pin = next(
            item
            for item in related(component.attributes.get("pins"), actual)
            if item.attributes.get("number") == "1"
        )
        via = next(item for item in actual.objects if item.attributes.get("objType") == "via")
        paths = [
            item
            for item in actual.objects
            if item.attributes.get("objType") == "path"
            and dict(item.attributes.entries).get("isEtch") is True
        ]
        self.assertEqual(len(paths), 1)
        path = read_geometry(paths[0], actual, read_units(actual))
        self.assertIsInstance(path, Contour)
        self.assertEqual(
            {path.segments[0].start, path.segments[-1].end},
            {
                native_point(pin.attributes.get("xy"), read_units(actual)),
                native_point(via.attributes.get("xy"), read_units(actual)),
            },
        )
        net = paths[0].attributes.get("net")
        self.assertIsInstance(net, Foreign)
        self.assertEqual(actual.object(net.representation).attributes.get("name"), "NET_A")
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), guard)
        for owned, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "independent", "retired-observation"),
            (first, "retired-first.brd"),
        ):
            retire(root, owned, name)
        source_guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        value = load(repeated).value
        self.assertEqual(compare(authored, value), ())
        self.assertEqual(len(value.footprints), 1)
        self.assertEqual(len(value.routing.vias), 1)
        self.assertEqual(len(value.routing.routes), 1)
        self.assertEqual(len(value.copper.shapes), 1)
        self.assertEqual(content_digest(extracted.parent), source_guard)
        self.check_connected_native_branch(observe(second, root / "second-independent", runtime))

    def test_live_pin_membership_edit_and_source_only_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board pin-net evidence: {root}", flush=True)
        authored = connected_component_board(root)
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)
        independent = observe(first, root / "first-observation", runtime)
        self.assertEqual(memberships(independent), {"R1.1": "NET_A", "R1.2": "NET_B"})
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        runtime.run(
            root / "edit",
            """
(setq selected nil)
(foreach component (axlDBGetDesign)->components
 (when (equal component->name "R1")
  (foreach pin component->pins (when (equal pin->number "1") (setq selected pin)))))
(unless selected (error "PIN_MISSING"))
(setq target (axlDBCreateNet "NET_C"))
(unless (axlDBAssignNet selected target) (error "ASSIGN_FAILED"))
(unless (equal selected->net->name "NET_C") (error "ASSIGN_NOT_OBSERVED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=first,
            required=(*BASE_FUNCTIONS, "axlDBCreateNet", "axlDBAssignNet"),
        )
        expected = replace(
            authored,
            logical=m.BoardLogical(
                (
                    m.Net("NET_A"),
                    m.Net("NET_B", ("R1.2",)),
                    m.Net("NET_C", ("R1.1",)),
                )
            ),
        )
        extracted = engine.extract(
            root / "edit/result.brd", root / "extracted", root / "state", port
        )
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), native_guard)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "edit", "retired-edit"),
            (first, "retired-first.brd"),
            (root / "first-observation", "retired-first-observation"),
            (initial.parent, "retired-initial"),
        ):
            retire(root, path, name)
        guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        witness = observe(second, root / "second-observation", runtime)
        self.assertEqual(memberships(witness), {"R1.1": "NET_C", "R1.2": "NET_B"})
        self.assertEqual(content_digest(extracted.parent), guard)
