"""Fixed component source state must use its declared Boolean type."""

import unittest
from dataclasses import replace

from plaineda.board import model as m
from plaineda.board import source
from plaineda.core.diagnostics import PlainEDAError
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory


class BoardComponentFixedSourceTests(unittest.TestCase):
    def test_fixed_rejects_string_instead_of_boolean(self):
        with temporary_directory() as root:
            authored = component_board(root, 2)
            first, second = authored.placement.components
            authored = replace(
                authored,
                placement=m.BoardPlacement((replace(first, fixed=True), second)),
            )
            manifest = source.write_source(authored, root / "authored/board.toml")
            placement = manifest.parent / f"{manifest.stem}.sources" / "placement.toml"
            text = placement.read_text(encoding="utf-8")
            self.assertIn("fixed = true", text)
            placement.write_text(
                text.replace("fixed = true", 'fixed = "true"', 1), encoding="utf-8"
            )

            with self.assertRaises(PlainEDAError):
                source.load(manifest)
