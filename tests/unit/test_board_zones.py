"""Zone names are optional semantic labels, independent of native object locators."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.source import blank, data, from_data
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Path, Point


def rectangle():
    a, b, c, d = (Point(D(x), D(y)) for x, y in ((10, 10), (40, 10), (40, 30), (10, 30)))
    return Path((Line(a, b), Line(b, c), Line(c, d), Line(d, a)), True)


class BoardZoneNameTests(unittest.TestCase):
    def test_name_is_optional_but_an_explicit_empty_name_is_invalid(self):
        self.assertIsNone(m.Zone("FLEX", rectangle()).name)
        for name in ("", "  ", "invalid\nname"):
            with self.subTest(name=name), self.assertRaises(PlainEDAError):
                m.Zone("FLEX", rectangle(), name=name)

    def test_explicit_name_survives_source_without_an_additional_identity(self):
        technology = m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")), m.Stackup("FLEX", ("TOP",))),
            zones=(m.Zone("FLEX", rectangle(), name="FLEX_TAIL"),),
        )
        authored = replace(from_data(blank()), technology=technology)
        document = data(authored)
        restored = from_data(document)
        self.assertEqual(restored.technology.zones[0].name, "FLEX_TAIL")
        self.assertEqual(data(restored), document)

    def test_duplicate_explicit_names_are_rejected(self):
        technology = m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")),),
            zones=(m.Zone("PRIMARY", rectangle(), name="REGION"),) * 2,
        )
        with self.assertRaises(PlainEDAError) as caught:
            replace(from_data(blank()), technology=technology)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")
