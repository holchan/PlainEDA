"""An explicit empty text object retains identity and presentation."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.text import Text


class EmptyTextTests(unittest.TestCase):
    def test_empty_and_whitespace_text_are_distinct_from_absence(self):
        source = Text(
            EntityId("text:empty"),
            0,
            "",
            Point(D(1), D(2)),
            D(90),
            True,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("text-block:labels"),
        )
        document = Table((("schema", "plaineda/footprint-text/1"), ("texts", (source.document(),))))
        self.assertEqual(Text.read_all(document), (source,))
        whitespace = replace(source, value="  ")
        self.assertEqual(
            Text.read_all(document.with_field("texts", (whitespace.document(),))), (whitespace,)
        )
        self.assertEqual(Text.read_all(document.with_field("texts", ())), ())

    def test_line_breaks_and_nul_cannot_create_extra_native_objects(self):
        source = Text(
            EntityId("text:line"),
            0,
            "",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("text-block:labels"),
        )
        for value in ("first\nsecond", "\r", "\x00"):
            document = Table(
                (
                    ("schema", "plaineda/footprint-text/1"),
                    ("texts", (replace(source, value=value).document(),)),
                )
            )
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                Text.read_all(document)
