"""Source and XML validation for grouped Bezier symbol geometry."""

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, loads
from plaineda.core.geometry import Cubic, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_symbol, write_symbol
from plaineda.symbol.model import Graphic, GraphicGroup, Symbol, Unit, View, data, from_data


class GroupedBezierChainTests(unittest.TestCase):
    def test_two_cubic_grouped_bezier_chain_roundtrips_source_and_olb_xml(self):
        first = Cubic(Point(0, 0), Point(20, 40), Point(60, 40), Point(80, 0))
        second = Cubic(Point(80, 0), Point(100, -40), Point(140, -40), Point(160, 0))
        geometry = GeometryPath((first, second))
        symbol = Symbol(
            "two-cubic-chain",
            "Two Cubic Chain",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            groups=(
                                GraphicGroup(
                                    "ContinuousCurve",
                                    Point(200, 200),
                                    (Graphic(geometry),),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )

        source_text = dumps(data(symbol))
        self.assertEqual(from_data(loads(source_text)), symbol)
        root = ET.Element("Library")
        write_symbol(root, symbol)
        bezier = root.find(".//SymbolVector/Bezier")
        if bezier is None:
            self.fail("The OLB writer omitted the grouped Bezier chain.")
        self.assertEqual(len(bezier.findall("BezierPoint")), 7)

        package = root.find("Package")
        if package is None:
            self.fail("The OLB writer omitted the Symbol package.")
        observed = read_symbol(package)
        self.assertEqual(symbol_state(observed), symbol_state(symbol))
        observed_geometry = observed.units[0].views[0].groups[0].graphics[0].geometry
        self.assertEqual(observed_geometry, geometry)

        from plaineda.native.capture.xml import element

        element(bezier, "BezierPoint", x=180, y=0)
        with self.assertRaises(PlainEDAError) as invalid_chain:
            read_symbol(package)
        self.assertEqual(invalid_chain.exception.diagnostic.code, "INVALID_NATIVE_BEZIER")
