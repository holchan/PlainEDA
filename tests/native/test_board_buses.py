"""Ordered native Bus groups survive edits and source-only rebuilds."""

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
from plaineda.native.allegro.board.connections import read_buses
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import Foreign, NativeObject
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_connections import routed_component_board
from tests.native.test_board import retire


def member_names(observed, group: NativeObject) -> tuple[str, ...]:
    raw = group.attributes.get("groupMembers")
    if not isinstance(raw, tuple) or any(not isinstance(item, Foreign) for item in raw):
        raise AssertionError("Bus members were not independently acquired.")
    names = tuple(
        observed.object(item.representation).attributes.get("name") for item in raw
    )
    if any(not isinstance(name, str) for name in names):
        raise AssertionError("A Bus member is not a named native net.")
    return names


def native_bus(observed, name: str) -> NativeObject:
    root = observed.object(observed.root)
    buses = root.attributes.get("bus")
    if not isinstance(buses, tuple):
        raise AssertionError("The design-owned Bus relation was not acquired.")
    matches = [
        observed.object(item.representation)
        for item in buses
        if isinstance(item, Foreign)
        and observed.object(item.representation).attributes.get("name") == name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one design Bus named {name}.")
    return matches[0]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardBusTests(unittest.TestCase):
    def test_ordered_bus_edit_extract_and_source_only_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board Bus evidence: {root}", flush=True)
        base = routed_component_board(root)
        data_nets = tuple(m.Net(f"DATA[{index}]") for index in range(4))
        authored = replace(
            base,
            logical=replace(
                base.logical,
                nets=(*base.logical.nets, *data_nets, m.Net("NET_OTHER")),
                buses=(
                    m.Bus("BUS_ORDER", ("NET_A", "NET_OTHER")),
                    m.Bus("DATA[3:0]", tuple(f"DATA[{index}]" for index in (3, 2, 1, 0))),
                ),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        initial = observe(first, root / "first-independent", runtime)
        self.assertEqual(
            member_names(initial, native_bus(initial, "BUS_ORDER")), ("NET_A", "NET_OTHER")
        )
        self.assertEqual(
            member_names(initial, native_bus(initial, "DATA[3:0]")),
            ("DATA[3]", "DATA[2]", "DATA[1]", "DATA[0]"),
        )
        self.assertEqual(
            read_buses(initial),
            (
                m.Bus("BUS_ORDER", ("NET_A", "NET_OTHER")),
                m.Bus("DATA[3:0]", ("DATA[3]", "DATA[2]", "DATA[1]", "DATA[0]")),
            ),
        )
        self.assertEqual(compare(authored, load(engine.extract(
            first, root / "initial-extracted", root / "state", port
        )).value), ())
        native_guard = content_digest(first)

        runtime.run(
            root / "membership-edit",
            "\n".join(
                (
                    "(setq targetGroup nil)",
                    "(setq removeNet nil)",
                    "(setq addNet nil)",
                    "(foreach group (axlDBGetDesign)->groups "
                    '(when (equal group->name "BUS_ORDER") (setq targetGroup group)))',
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq removeNet net)) '
                    '(when (equal net->name "NET_A") (setq addNet net)))',
                    '(unless (and targetGroup removeNet addNet) (error "BUS_OWNER_MISSING"))',
                    '(unless (axlDBGroupRename targetGroup "BUS_ORDER_RENAMED") '
                    '(error "BUS_RENAME_FAILED"))',
                    '(unless (axlDBRemoveGroupObjects targetGroup (list removeNet)) '
                    '(error "BUS_REMOVE_FAILED"))',
                    '(unless (axlDBAddGroupObjects targetGroup (list addNet)) '
                    '(error "BUS_ADD_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "BUS_SAVE_FAILED"))',
                )
            ),
            source=first,
            required=(
                "axlDBGroupRename",
                "axlDBRemoveGroupObjects",
                "axlDBAddGroupObjects",
            ),
        )
        edited = root / "membership-edit/result.brd"
        changed = observe(edited, root / "edited-independent", runtime)
        self.assertEqual(
            member_names(changed, native_bus(changed, "BUS_ORDER_RENAMED")),
            ("NET_OTHER", "NET_A"),
        )
        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                buses=(
                    m.Bus("BUS_ORDER_RENAMED", ("NET_OTHER", "NET_A")),
                    authored.logical.buses[1],
                ),
            ),
        )
        self.assertEqual(read_buses(changed), expected.logical.buses)
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(first), native_guard)
        self.assertEqual(content_digest(source.parent), source_guard)

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "first-independent", "retired-first-observation"),
            (root / "edited-independent", "retired-edited-observation"),
            (root / "initial-extracted", "retired-initial-extracted"),
            (root / "membership-edit", "retired-membership-edit"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)
        second_observation = observe(second, root / "second-independent", runtime)
        self.assertEqual(
            member_names(second_observation, native_bus(second_observation, "BUS_ORDER_RENAMED")),
            ("NET_OTHER", "NET_A"),
        )
        self.assertEqual(
            member_names(second_observation, native_bus(second_observation, "DATA[3:0]")),
            ("DATA[3]", "DATA[2]", "DATA[1]", "DATA[0]"),
        )


if __name__ == "__main__":
    unittest.main()
