"""Component recipe aliases retain explicit bindings through source publication."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, sequence, table
from plaineda.core.document import load as read_document
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId
from plaineda.native.allegro.board import components
from tests.fixtures.board_component import component_board, component_sources
from tests.support import temporary_directory


def authored_board(root, selection="legacy:local-pin"):
    base = component_board(root, 2)
    recipe = replace(
        component_sources().padstacks[0], id=EntityId("legacy:local-pin"), name="LOCAL_PIN"
    )
    first, second = base.placement.components
    first = replace(
        first,
        rotation=D("137.123"),
        side=m.Side.BOTTOM,
        pin_overrides=(
            m.PinOverride(
                "2",
                padstack=selection,
                no_connect=False,
                properties=(m.Property("PIN_NOTE", "legacy:local-pin"),),
            ),
            m.PinOverride("1", no_connect=True),
        ),
    )
    return replace(
        base,
        padstacks=(recipe,),
        placement=m.BoardPlacement((first, second)),
        properties=m.BoardProperties(
            definitions=(m.PropertyDefinition("PIN_NOTE", "STRING", ("pins",)),)
        ),
    )


class BoardComponentRecipeTests(unittest.TestCase):
    def test_shared_recipe_alias_publishes_native_name_without_mutating_other_pin_facts(self):
        with temporary_directory() as root:
            authored = authored_board(root)
            canonical = authored_board(root / "canonical", "LOCAL_PIN")
            self.assertEqual(compare(authored, canonical), ())
            source = write_source(authored, root / "first/board.toml")
            first = load(source)
            component, sibling = first.value.placement.components
            overrides = {override.pin: override for override in component.pin_overrides}
            self.assertEqual(overrides["2"].padstack, "LOCAL_PIN")
            self.assertIs(overrides["2"].no_connect, False)
            self.assertEqual(
                overrides["2"].properties, (m.Property("PIN_NOTE", "legacy:local-pin"),)
            )
            self.assertEqual(overrides["1"], m.PinOverride("1", no_connect=True))
            self.assertEqual(sibling.pin_overrides, ())
            self.assertEqual((component.rotation, component.side), (D("137.123"), m.Side.BOTTOM))
            self.assertEqual(
                authored.placement.components[0].pin_overrides[0].padstack, "legacy:local-pin"
            )
            second = load(write_source(first.value, root / "second/board.toml"))
            self.assertEqual(first.document, second.document)
            code = "\n".join(components.pin_padstack_plan(second.value))
            self.assertEqual(code.count("(axlReplacePadstack"), 1)
            self.assertIn('(pedaBoardPin "R1" "2")', code)
            self.assertIn('(axlReplacePadstack pedaLocalPin "LOCAL_PIN")', code)
            components.validate(second.value)

    def test_hand_authored_alias_loads_and_name_rename_updates_only_the_binding(self):
        with temporary_directory() as root:
            source = write_source(authored_board(root, "LOCAL_PIN"), root / "board.toml")
            document = read_document(source)
            recipe_path = source.parent / table(sequence(document.require("padstacks"))[0]).require(
                "file"
            )
            recipe = read_document(recipe_path).with_field("id", "legacy:local-pin")
            recipe_path.write_text(dumps(recipe), encoding="utf-8")
            placement_path = source.parent / table(document.require("placement")).require("file")
            placement_path.write_text(
                placement_path.read_text(encoding="utf-8").replace(
                    'padstack = "LOCAL_PIN"', 'padstack = "legacy:local-pin"'
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                next(
                    item
                    for item in load(source).value.placement.components[0].pin_overrides
                    if item.pin == "2"
                ).padstack,
                "LOCAL_PIN",
            )
            plan, validate = prepare(
                source, "padstack-id", "legacy:local-pin", "local-alias", EMPTY_RESOLVER
            )
            plan.apply(root / "state", validate)
            self.assertIn('padstack = "local-alias"', placement_path.read_text(encoding="utf-8"))
            rewritten = write_source(load(source).value, root / "canonical/board.toml")
            plan, validate = prepare(
                rewritten, "padstack", "LOCAL_PIN", "RENAMED_PIN", EMPTY_RESOLVER
            )
            plan.apply(root / "state", validate)
            changed = load(rewritten).value
            override = next(
                item for item in changed.placement.components[0].pin_overrides if item.pin == "2"
            )
            self.assertEqual(override.padstack, "RENAMED_PIN")
            self.assertEqual(override.properties[0].value, "legacy:local-pin")

    def test_package_recipe_and_absent_binding_survive_strict_load(self):
        with temporary_directory() as root:
            for selection in ("R0402_PAD", None):
                with self.subTest(selection=selection):
                    authored = authored_board(root / str(selection), selection)
                    actual = load(
                        write_source(authored, root / str(selection) / "board.toml")
                    ).value
                    override = next(
                        item
                        for item in actual.placement.components[0].pin_overrides
                        if item.pin == "2"
                    )
                    self.assertEqual(override.padstack, selection)
                    components.validate(actual)

    def test_missing_recipe_and_ambiguous_alias_keep_explicit_refusals(self):
        with temporary_directory() as root:
            with self.assertRaises(PlainEDAError) as missing:
                authored_board(root / "missing", "MISSING")
            self.assertEqual(missing.exception.diagnostic.code, "BOARD_DANGLING_PADSTACK_REFERENCE")
            authored = authored_board(root)
            conflict = replace(authored.padstacks[0], id=EntityId("other"), name="legacy:local-pin")
            with self.assertRaises(PlainEDAError) as ambiguous:
                replace(authored, padstacks=(*authored.padstacks, conflict))
            self.assertEqual(ambiguous.exception.diagnostic.code, "PADSTACK_REFERENCE_CONFLICT")

    def test_shared_placement_retains_ref_and_change_guard_after_alias_normalization(self):
        with temporary_directory() as root:
            source = write_source(authored_board(root), root / "owned/board.toml")
            document = read_document(source)
            placement_path = source.parent / table(document.require("placement")).require("file")
            shared = document.with_field("placement", Table((("ref", str(placement_path)),)))
            source.write_text(dumps(shared), encoding="utf-8")
            original = placement_path.read_bytes()
            resolved = load(source).value
            rewritten = write_source(resolved, root / "relocated/board.toml")
            self.assertEqual(placement_path.read_bytes(), original)
            self.assertEqual(
                table(read_document(rewritten).require("placement")).require("ref"),
                str(placement_path),
            )
            self.assertEqual(compare(resolved, load(rewritten).value), ())
            first, second = resolved.placement.components
            changed = replace(
                resolved,
                placement=m.BoardPlacement(
                    (
                        replace(
                            first,
                            pin_overrides=tuple(
                                replace(override, padstack="R0402_PAD")
                                if override.pin == "2"
                                else override
                                for override in first.pin_overrides
                            ),
                        ),
                        second,
                    )
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                write_source(changed, root / "changed/board.toml")
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED")

    def test_shared_alias_cannot_rebind_a_package_recipe_name(self):
        with temporary_directory() as root:
            base = authored_board(root, "R0402_PAD")
            authored = replace(
                base, padstacks=(replace(base.padstacks[0], id=EntityId("R0402_PAD")),)
            )
            with self.assertRaises(PlainEDAError) as caught:
                write_source(authored, root / "conflict/board.toml")
            self.assertEqual(caught.exception.diagnostic.code, "PADSTACK_REFERENCE_CONFLICT")
