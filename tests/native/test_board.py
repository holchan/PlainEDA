"""Small real Board bootstrap and adversarial unknown-state publication gates."""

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
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.port import AllegroBoardPort, connect
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_native import connected_board
from tests.fixtures.board_rigid_flex import rigid_flex_board


def retire(root, path, name):
    """Move only explicitly owned native-test inputs within this test's directory."""
    owned = root.resolve()
    source, destination = path.resolve(), (root / name).resolve()
    if not source.is_relative_to(owned) or not destination.is_relative_to(owned):
        raise ValueError("Native test retirement paths must remain inside the owned test root.")
    source.rename(destination)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardTests(unittest.TestCase):
    def test_named_stackup_zone_and_live_native_edits_survive_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board named stackup Zone evidence: {root}", flush=True)
        root.mkdir(parents=True)
        authored = rigid_flex_board()
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard = content_digest(first)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        # Change two actual native fields while preserving the same source and
        # semantic declarations. A generated-looking name is still authored.
        runtime.run(
            root / "native-edit",
            '(unless (axlZoneSet "FLEX_TAIL" \'name "PLAINEDA_ZONE_0007") '
            '(error "ZONE_RENAME_FAILED"))\n'
            '(unless (axlZoneSet "PLAINEDA_ZONE_0007" \'stackup "PRIMARY") '
            '(error "ZONE_STACKUP_EDIT_FAILED"))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
            source=first,
            required=(*BASE_FUNCTIONS, "axlZoneSet"),
        )
        edited = root / "native-edit/result.brd"
        expected = replace(
            authored,
            technology=replace(
                authored.technology,
                zones=(
                    replace(
                        authored.technology.zones[0], name="PLAINEDA_ZONE_0007", stackup="PRIMARY"
                    ),
                ),
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(first), first_guard)
        self.assertEqual(content_digest(source.parent), source_guard)
        retire(root, first, "retired-first.brd")
        retire(root, edited, "retired-edited.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        # A further persistent Zone attribute has no authored route in this
        # bounded profile. Complete replay must refuse it, preserving both input
        # and the already published source instead of silently losing the room.
        runtime.run(
            root / "native-room",
            '(unless (axlZoneSet "PLAINEDA_ZONE_0007" \'room "AUTHOR_ROOM") '
            '(error "ZONE_ROOM_EDIT_FAILED"))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
            source=second,
            required=(*BASE_FUNCTIONS, "axlZoneSet"),
        )
        room = root / "native-room/result.brd"
        room_guard, repeated_guard = content_digest(room), content_digest(repeated.parent)
        with self.assertRaises(PlainEDAError) as caught:
            engine.extract(room, repeated.parent, root / "state", port, replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNKNOWN_PERSISTENT_STATE")
        self.assertEqual(content_digest(room), room_guard)
        self.assertEqual(content_digest(repeated.parent), repeated_guard)

    def test_layer_overrides_read_live_values_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board layer override evidence: {root}", flush=True)
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank()),
            technology=m.BoardTechnology(
                layers=(
                    m.Layer("TOP", thickness=D(".04"), width=D(".18"), si_ignore=True),
                    m.Layer("BOTTOM", thickness=D(".07")),
                )
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard = content_digest(first)
        # A real native edit changes an independently acquired value.
        # Acquisition must report the live value, never cached input.
        runtime.run(
            root / "native-edit",
            "(setq editedLayer nil)\n"
            "(foreach candidate (axlXSectionGet nil 'all)\n"
            ' (when (equal candidate->name "TOP") (setq editedLayer candidate)))\n'
            '(unless editedLayer (error "LAYER_MISSING"))\n'
            "(unless (axlXSectionSet editedLayer (axlXSectionModify ?thickness 0.08)) "
            '(error "LAYER_EDIT_FAILED"))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
            source=first,
            required=(*BASE_FUNCTIONS, "axlXSectionGet", "axlXSectionSet", "axlXSectionModify"),
        )
        edited = root / "native-edit/result.brd"
        expected = replace(
            authored,
            technology=m.BoardTechnology(
                layers=(
                    replace(authored.technology.layers[0], thickness=D(".08")),
                    authored.technology.layers[1],
                )
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(first), first_guard)
        retire(root, first, "retired-first.brd")
        retire(root, edited, "retired-edited.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())

    def test_named_nets_static_copper_and_mixed_width_routes_survive_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board connected route evidence: {root}", flush=True)
        root.mkdir(parents=True)
        authored = connected_board()
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        port = connect(timeout=120)
        first = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), native_guard)
        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(content_digest(root / "retired-first.brd"), native_guard)

    def test_blank_extract_and_source_isolated_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board blank bootstrap evidence: {root}", flush=True)
        root.mkdir(parents=True)
        board = from_data(blank("Authored board", "authored-board"))
        source = write_source(board, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        port = connect(timeout=120)
        first = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(board, load(extracted).value), ())
        self.assertEqual(content_digest(first), native_guard)
        self.assertEqual(content_digest(source.parent), source_guard)
        # Rebuild from acquired canonical source after retiring both originals.
        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        self.assertTrue(second.is_file())
        self.assertEqual(content_digest(root / "retired-first.brd"), native_guard)

    def test_unconsumed_persistent_property_refuses_extraction_and_preserves_destination(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board unknown property evidence: {root}", flush=True)
        root.mkdir(parents=True)
        source = write_source(from_data(blank()), root / "source/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        original = engine.build(source, root / "original.brd", root / "state", port)
        runtime.run(
            root / "authored-property",
            '(unless (axlDBCreatePropDictEntry "BOARD_AUTHOR_TAG" "STRING" '
            '(list "designs" "layouts") nil "" nil) (error "PROPERTY_DEFINITION_FAILED"))\n'
            '(axlDBAddProp (list nil) (list (list "BOARD_AUTHOR_TAG" "must preserve")))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
            source=original,
            required=(*BASE_FUNCTIONS, "axlDBCreatePropDictEntry", "axlDBAddProp"),
        )
        native = root / "authored-property/result.brd"
        native_guard = content_digest(native)
        existing = root / "existing"
        existing.mkdir()
        (existing / "author-work.txt").write_text("preserve", encoding="utf-8")
        before = content_digest(existing)
        with self.assertRaises(PlainEDAError) as caught:
            engine.extract(native, existing, root / "state", port, replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNKNOWN_PERSISTENT_PROPERTY")
        self.assertEqual(caught.exception.diagnostic.location, "BOARD_AUTHOR_TAG")
        self.assertEqual(content_digest(existing), before)
        self.assertEqual(content_digest(native), native_guard)
