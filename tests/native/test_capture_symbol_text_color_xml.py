"""Characterize direct XMATIC OLB XML color transport without the Product build path."""

import os
import sys
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Point
from plaineda.native.capture.runtime import Runtime
from plaineda.native.capture.symbols import read_library, write_library
from plaineda.symbol.model import Label, Library, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureSymbolTextColorXmlTests(unittest.TestCase):
    def test_comment_text_defn_color_survives_direct_olb_xml_roundtrip(self):
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
            )
        )
        evidence = base / f"symbol-text-color-xml-{uuid4().hex[:8]}"
        source_root = evidence / "source"
        materialize_root = evidence / "materialize"
        reopen_root = evidence / "reopen"
        source_root.mkdir(parents=True)
        materialize_root.mkdir()
        reopen_root.mkdir()

        point = Point(D(10), D(10))
        symbols = tuple(
            Symbol(
                package,
                package,
                (
                    Unit(
                        "main",
                        (
                            View(
                                "normal",
                                labels=(Label("Color", point, color=color, bounds=(point, point)),),
                            ),
                        ),
                    ),
                ),
            )
            for package, color in (("zero-color", 0), ("rgb-color", 16711680))
        )
        library = Library(symbols)
        source_xml = source_root / "minimal.xml"
        write_library(library, source_xml)
        native = materialize_root / "text-color-probe.olb"
        reopened_xml = reopen_root / "reopened.xml"
        runtime = Runtime.discover()

        print(f"Capture direct Symbol text-color XML evidence: {evidence}", flush=True)
        runtime.materialize(source_xml, native, materialize_root / "runtime")
        runtime.export(native, reopened_xml, reopen_root / "runtime")

        root = ET.parse(reopened_xml).getroot()
        facts = set()
        for package in root.findall("Package"):
            package_name = package.find("Defn").get("name")
            labels = package.findall(".//CommentText")
            self.assertEqual(len(labels), 1)
            definition = labels[0].find("Defn")
            self.assertIsNotNone(definition)
            facts.add((package_name, int(definition.get("color", "48"))))
        self.assertEqual(facts, {("zero-color", 0), ("rgb-color", 16711680)})

        observed = read_library(reopened_xml)
        self.assertEqual(len(observed.symbols), 2)
        self.assertEqual(
            {
                (symbol.name, label.content, label.color)
                for symbol in observed.symbols
                for label in symbol.units[0].views[0].labels
            },
            {("zero-color", "Color", 0), ("rgb-color", "Color", 16711680)},
        )
