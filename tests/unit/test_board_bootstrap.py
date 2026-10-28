"""The Board model owns sparse bootstrap conductors and the PRIMARY relation."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board.routing import plan
from tests.fixtures.board_native import connected_board
from tests.support import temporary_directory


class BoardBootstrapTests(unittest.TestCase):
    def test_routes_and_copper_need_no_technology_document_and_relocate(self):
        board = replace(connected_board(), technology=m.BoardTechnology())
        self.assertTrue(plan(board))
        with temporary_directory() as root:
            source = write_source(board, root / "first/board.toml")
            self.assertNotIn("technology", source.read_text())
            self.assertFalse((source.parent / "board.sources/technology.toml").exists())
            self.assertEqual(compare(board, load(source).value), ())
            shutil.move(source.parent, root / "moved")
            repeated = write_source(
                load(root / "moved/board.toml").value, root / "second/board.toml"
            )
            self.assertEqual(compare(board, load(repeated).value), ())
            self.assertEqual(repeated.read_bytes(), (root / "moved/board.toml").read_bytes())

    def test_explicit_default_declarations_canonicalize_but_override_false_and_zero_survive(self):
        board = connected_board()
        tech = m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")),),
        )
        self.assertEqual(
            compare(
                replace(board, technology=tech), replace(board, technology=m.BoardTechnology())
            ),
            (),
        )
        overrides = m.BoardTechnology(layers=(m.Layer("TOP", width=D(0), si_ignore=False),))
        with temporary_directory() as root:
            source = write_source(replace(board, technology=overrides), root / "board.toml")
            value = load(source).value
            self.assertEqual(value.technology.layers, overrides.layers)
            self.assertIn("si_ignore = false", (root / "board.sources/technology.toml").read_text())
            self.assertEqual({x.name for x in value.technology.effective_layers}, {"TOP", "BOTTOM"})

    def test_additional_layers_and_primary_overrides_remain_authored_and_dangling_layers_refuse(
        self,
    ):
        tech = m.BoardTechnology(
            layers=(m.Layer("L3"),), stackups=(m.Stackup("PRIMARY", ("TOP", "L3", "BOTTOM")),)
        )
        with temporary_directory() as root:
            source = write_source(replace(connected_board(), technology=tech), root / "board.toml")
            value = load(source).value
            self.assertEqual(value.technology, tech)
        with self.assertRaises(PlainEDAError):
            m.BoardTechnology(stackups=(m.Stackup("PRIMARY", ("TOP", "MISSING")),))
