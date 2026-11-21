"""Permanent regression tests for Board audit, rectangle predicate, and shared Ref fixes."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.source_graph import SourceGraph
from plaineda.native.allegro.board.audit import NativeObject, Observation, differences
from plaineda.native.allegro.board.drawing import _rectangle_bounds
from tests.support import temporary_directory


class AuditBoardRegressionTests(unittest.TestCase):
    def test_audit_decimal_comparison_is_exact_and_context_independent(self):
        p1 = D("1.00000000000000000000000000001")
        p2 = D("1.00000000000000000000000000002")
        a = Observation(
            "mm",
            "BOARD",
            (NativeObject("design", "", Table((("objType", "design"), ("precise", p1)))),),
            Table(),
            Table(),
        )
        b = Observation(
            "mm",
            "BOARD",
            (NativeObject("design", "", Table((("objType", "design"), ("precise", p2)))),),
            Table(),
            Table(),
        )
        with localcontext() as ctx:
            ctx.prec = 10
            self.assertTrue(differences(a, b))

    def test_degenerate_rectangle_is_not_recognized_as_filled_rectangle(self):
        retracing = GeometryPath(
            (
                Line(Point(D(0), D(0)), Point(D(1), D(0))),
                Line(Point(D(1), D(0)), Point(D(0), D(0))),
                Line(Point(D(0), D(0)), Point(D(0), D(1))),
                Line(Point(D(0), D(1)), Point(D(0), D(0))),
            ),
            closed=True,
        )
        self.assertIsNone(_rectangle_bounds(retracing))

    def test_shared_ref_attachment_mutation_rejected_and_portable_refs_rebased(self):
        with temporary_directory() as root:
            assets = root / "assets"
            assets.mkdir()
            (assets / "ext.bin").write_bytes(b"ORIGINAL")
            (assets / "design.toml").write_text(
                'schema = "plaineda/board-design/1"\norigin = [1, 2]\n', encoding="utf-8"
            )
            src_dir = root / "src"
            src_dir.mkdir()
            board_toml = src_dir / "board.toml"
            board_toml.write_text(
                'schema = "plaineda/board/1"\n'
                'id = "b1"\nname = "B1"\nunits = "mm"\naccuracy = 4\n'
                'design = { ref = "../assets/design.toml", schema = "plaineda/board-design/1" }\n'
                "[[attachments]]\n"
                'name = "note"\nmedia_type = "application/octet-stream"\n'
                'ref = "../assets/ext.bin"\n',
                encoding="utf-8",
            )
            loaded = source.load(board_toml, SourceGraph(portable=True)).value
            out_path = root / "out" / "board.toml"
            source.write_source(loaded, out_path)
            reopened = source.load(out_path, SourceGraph(portable=True)).value
            self.assertEqual(reopened.attachments[0].payload, b"ORIGINAL")
            mutated = replace(
                loaded,
                attachments=(replace(loaded.attachments[0], payload=b"CHANGED"),),
            )
            with self.assertRaises(PlainEDAError) as caught:
                source.write_source(mutated, root / "out2" / "board.toml")
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED")


if __name__ == "__main__":
    unittest.main()
