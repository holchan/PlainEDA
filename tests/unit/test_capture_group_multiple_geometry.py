"""A grouped chain and second curve retain local semantics and reject losses."""

import copy
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D

from plaineda.core.document import dumps, loads
from plaineda.core.geometry import Point
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_symbol, write_symbol
from plaineda.symbol.model import Graphic, GraphicGroup, Label, Symbol, Unit, View, data, from_data
from tests.native.test_capture_group_multiple_geometry import (
    assert_multiple_geometry_facts,
    grouped_curves,
)


class CaptureMultipleGroupedGeometryTests(unittest.TestCase):
    def symbol(self) -> Symbol:
        group = GraphicGroup(
            "Glyph",
            Point(D(100), D(100)),
            tuple(Graphic(curve) for curve in grouped_curves()),
            (Label("Inside", Point(D(3), D(5))),),
        )
        return Symbol("multi", "Multi", (Unit("main", (View("normal", groups=(group,)),)),))

    def observation(self) -> ET.Element:
        root = ET.Element("Library")
        write_symbol(root, self.symbol())
        # Construct an offline native-shaped fixture; this is not a native observation.
        (label,) = root.findall(".//CommentText/Defn")
        self.assertEqual(label.attrib.pop("rotation"), "0")
        return root

    def test_source_and_xml_roundtrip_preserve_both_curves_and_text(self) -> None:
        symbol = self.symbol()
        self.assertEqual(from_data(loads(dumps(data(symbol)))), symbol)
        root = self.observation()
        assert_multiple_geometry_facts(self, root)
        (package,) = root.findall("Package")
        self.assertEqual(symbol_state(read_symbol(package), expected=symbol), symbol_state(symbol))

    def test_literal_oracle_rejects_curve_and_control_loss(self) -> None:
        for mutation in (
            "missing",
            "duplicate",
            "reorder",
            "chain",
            "second",
            "flatten",
            "loose",
            "stroke",
        ):
            with self.subTest(mutation=mutation):
                root = copy.deepcopy(self.observation())
                (view,) = root.findall(".//NormalView")
                (group,) = view.findall("SymbolVector")
                first, second = group.findall("Bezier")
                if mutation == "missing":
                    group.remove(second)
                elif mutation == "duplicate":
                    group.insert(2, copy.deepcopy(second))
                elif mutation == "reorder":
                    group.remove(second)
                    group.insert(1, second)
                elif mutation == "flatten":
                    group.remove(second)
                    view.append(second)
                elif mutation == "loose":
                    view.append(copy.deepcopy(second))
                elif mutation == "stroke":
                    (definition,) = second.findall("Defn")
                    definition.set("lineWidth", "1")
                else:
                    curve = first if mutation == "chain" else second
                    points = curve.findall("BezierPoint/Defn")
                    points[-1].set("x", "999")
                with self.assertRaises((AssertionError, ValueError)):
                    assert_multiple_geometry_facts(self, root)
