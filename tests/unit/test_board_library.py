"""Native namespace conflicts are resolved from source semantics before execution."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board import components, library
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_definitions import definition_board, package_sources
from tests.fixtures.board_scale import scale_board
from tests.support import temporary_directory


class BoardLibraryTests(unittest.TestCase):
    def test_scale_uses_semantic_definition_keys_and_recipe_equivalence(self):
        with temporary_directory() as root:
            board = scale_board(root)
            code = "\n".join(components.plan(board))
            self.assertEqual(code.count("axlDBCreateComponent"), 12)
            self.assertEqual(code.count("axlDBCreateSymbol"), 12)
            self.assertEqual(code.count("(outfile"), 4)
            library.validate(board)
            self.assertEqual(len(board.footprints), 4)

    def test_unexpected_compiled_resource_cannot_enter_the_board_session(self):
        with temporary_directory() as root:
            board = definition_board(root)

            def build(footprint, output, *args, **kwargs):
                output.mkdir(parents=True)
                (output / "SMD_SHARED.pad").write_bytes(b"declared recipe")
                (output / (kwargs["native_name"] + ".psm")).write_bytes(b"owned package")
                (output / "UNDECLARED.pad").write_bytes(b"unclassified output")

            with (
                patch.object(library, "build_footprint", side_effect=build),
                self.assertRaises(PlainEDAError) as caught,
            ):
                components.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_RESOURCE_COLLISION")

    def test_shared_pad_recipe_uses_one_resource_even_when_compiled_bytes_differ(self):
        with temporary_directory() as root:
            board = definition_board(root)

            def build(footprint, output, *args, **kwargs):
                output.mkdir(parents=True)
                (output / "SMD_SHARED.pad").write_bytes(footprint.id.value.encode())
                (output / (kwargs["native_name"] + ".psm")).write_bytes(b"owned package")

            with patch.object(library, "build_footprint", side_effect=build):
                resources = components.resources(
                    board, root / "native", Runtime(root, "Allegro_Test")
                )
            self.assertEqual(
                sorted(item.name.value for item in resources),
                ["C0402.psm", "R0402.psm", "SMD_SHARED.pad"],
            )
            self.assertNotEqual(
                (root / "native/R0402/library/SMD_SHARED.pad").read_bytes(),
                (root / "native/C0402/library/SMD_SHARED.pad").read_bytes(),
            )

    def test_same_name_different_recipe_and_textblock_conflicts_refuse_before_native_work(self):
        with temporary_directory() as root:
            board = definition_board(root)
            base = package_sources("C0402")
            changed_pad = replace(
                base.padstacks[0],
                pads=tuple(replace(pad, width=D(".8")) for pad in base.padstacks[0].pads),
            )
            for index, source in enumerate(
                (
                    replace(base, padstacks=(changed_pad,)),
                    replace(base, text_blocks=(replace(base.text_blocks[0], height=D(".8")),)),
                )
            ):
                footprint = source.write(root / ("conflict-" + str(index)), root / "state")
                authored = replace(
                    board,
                    footprints=(
                        board.footprints[0],
                        m.FootprintDefinition(footprint.id, footprint),
                    ),
                )
                with (
                    self.subTest(index=index),
                    patch.object(Runtime, "run") as run,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    components.resources(
                        authored, root / "not-created", Runtime(root, "Allegro_Test")
                    )
                run.assert_not_called()
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                )
                self.assertIn(
                    "padstack" if index == 0 else "TextBlock", caught.exception.diagnostic.message
                )
            self.assertFalse((root / "not-created").exists())

    def test_duplicate_package_key_cannot_hide_different_content(self):
        with temporary_directory() as root:
            board = definition_board(root)
            source = replace(
                package_sources(),
                pins=tuple(
                    replace(pin, position=replace(pin.position, x=pin.position.x + 1))
                    for pin in package_sources().pins
                ),
            )
            footprint = source.write(root / "different-r0402", root / "state")
            with self.assertRaises(PlainEDAError) as caught:
                replace(
                    board,
                    footprints=(*board.footprints, m.FootprintDefinition(footprint.id, footprint)),
                )
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")

    def test_definition_reuse_is_per_key_and_plan_uses_all_four_occurrences(self):
        with temporary_directory() as root:
            board = definition_board(root)
            code = "\n".join(components.plan(board))
            self.assertEqual(code.count("axlDBCreateComponent"), 4)
            self.assertEqual(code.count("axlDBCreateSymbol"), 4)
            self.assertEqual(code.count("(outfile"), 2)
            for refdes, definition in (
                ("R1", "R0402"),
                ("R2", "R0402"),
                ("C1", "C0402"),
                ("C2", "C0402"),
            ):
                self.assertIn(
                    f'axlDBCreateComponent "{refdes}" "{definition}_DEVICE" "{definition}"', code
                )
            with self.assertRaises(PlainEDAError):
                components.plan(
                    replace(
                        board,
                        placement=m.BoardPlacement(board.placement.components[:2]),
                        logical=m.BoardLogical(),
                        routing=m.BoardRouting(),
                    )
                )
