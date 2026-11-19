"""Named NetGroups retain unordered direct-net membership in isolated rebuilds."""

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
from plaineda.native.allegro.board.connections import read_net_groups
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import Foreign, NativeObject
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_connections import routed_component_board
from tests.native.test_board import retire


def member_names(observed, group: NativeObject) -> tuple[str, ...]:
    raw = group.attributes.get("groupMembers")
    if not isinstance(raw, tuple) or any(not isinstance(item, Foreign) for item in raw):
        raise AssertionError("NetGroup members were not independently acquired.")
    names = tuple(
        observed.object(item.representation).attributes.get("name") for item in raw
    )
    if any(not isinstance(name, str) for name in names):
        raise AssertionError("A NetGroup member is not a named native net.")
    return tuple(sorted(names, key=str.casefold))


def native_net_group(observed, name: str) -> NativeObject:
    root = observed.object(observed.root)
    groups = root.attributes.get("netGroup")
    if not isinstance(groups, tuple):
        raise AssertionError("The design-owned NetGroup relation was not acquired.")
    matches = [
        observed.object(item.representation)
        for item in groups
        if isinstance(item, Foreign)
        and observed.object(item.representation).attributes.get("name") == name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one design NetGroup named {name}.")
    return matches[0]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardNetGroupTests(unittest.TestCase):
    def test_named_group_edit_extract_and_source_only_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board NetGroup evidence: {root}", flush=True)
        base = routed_component_board(root)
        authored = replace(
            base,
            logical=replace(
                base.logical,
                nets=(*base.logical.nets, m.Net("NET_OTHER")),
                net_groups=(m.NetGroup("NG_SIGNAL", ("NET_A", "NET_B")),),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        initial = observe(first, root / "first-independent", runtime)
        initial_group = native_net_group(initial, "NG_SIGNAL")
        self.assertEqual(initial_group.attributes.get("objType"), "group")
        self.assertEqual(initial_group.attributes.get("type"), "NET_GROUP")
        self.assertEqual(member_names(initial, initial_group), ("NET_A", "NET_B"))
        self.assertFalse(initial_group.properties)
        self.assertEqual(
            read_net_groups(initial), (m.NetGroup("NG_SIGNAL", ("NET_A", "NET_B")),)
        )
        self.assertEqual(
            compare(
                authored,
                load(engine.extract(first, root / "initial-extracted", root / "state", port)).value,
            ),
            (),
        )
        native_guard = content_digest(first)

        runtime.run(
            root / "membership-edit",
            "\n".join(
                (
                    "(setq targetGroup nil)",
                    "(setq removeNet nil)",
                    "(setq addNet nil)",
                    "(foreach group (axlDBGetDesign)->groups "
                    '(when (equal group->name "NG_SIGNAL") (setq targetGroup group)))',
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq removeNet net)) '
                    '(when (equal net->name "NET_OTHER") (setq addNet net)))',
                    '(unless (and targetGroup removeNet addNet) (error "NETGROUP_OWNER_MISSING"))',
                    '(unless (axlDBGroupRename targetGroup "NG_SIGNAL_RENAMED") '
                    '(error "NETGROUP_RENAME_FAILED"))',
                    '(unless (axlDBRemoveGroupObjects targetGroup (list removeNet)) '
                    '(error "NETGROUP_REMOVE_FAILED"))',
                    '(unless (axlDBAddGroupObjects targetGroup (list addNet)) '
                    '(error "NETGROUP_ADD_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "NETGROUP_SAVE_FAILED"))',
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
        changed_group = native_net_group(changed, "NG_SIGNAL_RENAMED")
        self.assertEqual(member_names(changed, changed_group), ("NET_B", "NET_OTHER"))
        self.assertEqual(
            read_net_groups(changed),
            (m.NetGroup("NG_SIGNAL_RENAMED", ("NET_B", "NET_OTHER")),),
        )
        self.assertEqual(content_digest(first), native_guard)
        expected = replace(
            authored,
            logical=replace(
                authored.logical,
                net_groups=(m.NetGroup("NG_SIGNAL_RENAMED", ("NET_B", "NET_OTHER")),),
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
        final_group = native_net_group(second_observation, "NG_SIGNAL_RENAMED")
        self.assertEqual(member_names(second_observation, final_group), ("NET_B", "NET_OTHER"))


if __name__ == "__main__":
    unittest.main()
