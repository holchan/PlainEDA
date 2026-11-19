"""Characterize direct XMATIC OLB XML omission of Symbol labels, outside Product build."""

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
from plaineda.native.capture.symbols import write_library
from plaineda.symbol.model import Label, Library, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureSymbolTextColorXmlTests(unittest.TestCase):
    def test_direct_xmatic_import_omits_symbol_text_after_color_input(self):
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(
                Path(__file__).resolve().parents[2] / ".plaineda/capture-tests"
            )
            )
        )
        evidence = base / f"symbol-text-color-xml-{uuid4().hex[:8]}"
        source_root = evidence / "source"
        materialize_root = evidence / "materialize"
        reopen_root = evidence / "reopen"
        source_root.mkdir(parents=True)
        materialize_root.mkdir()
        reopen_root.mkdir()

        zero_point = Point(D(10), D(10))
        rgb_point = Point(D(20), D(20))
        symbol = Symbol(
            "text-color-probe",
            "Text color probe",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            labels=(
                                Label("Zero", zero_point, color=0, bounds=(zero_point, zero_point)),
                                Label(
                                    "Rgb",
                                    rgb_point,
                                    color=16711680,
                                    bounds=(rgb_point, rgb_point),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )
        library = Library((symbol,))
        source_xml = source_root / "minimal.xml"
        write_library(library, source_xml)
        source = ET.parse(source_xml).getroot()
        source_packages = source.findall("Package")
        self.assertEqual(len(source_packages), 1)
        source_views = source_packages[0].findall(".//NormalView")
        self.assertEqual(len(source_views), 1)
        source_labels = source_views[0].findall("CommentText")
        self.assertEqual(len(source_labels), 2)
        source_facts = {
            (definition.get("name"), int(definition.get("color", "48")))
            for label in source_labels
            if (definition := label.find("Defn")) is not None
        }
        self.assertEqual(source_facts, {("Zero", 0), ("Rgb", 16711680)})

        native = materialize_root / "text-color-probe.olb"
        reopened_xml = reopen_root / "reopened.xml"
        runtime = Runtime.discover()

        print(f"Capture direct Symbol text-color XML evidence: {evidence}", flush=True)
        runtime.materialize(source_xml, native, materialize_root / "runtime")
        runtime.export(native, reopened_xml, reopen_root / "runtime")

        root = ET.parse(reopened_xml).getroot()
        packages = root.findall("Package")
        self.assertEqual(len(packages), 1)
        package_definition = packages[0].find("Defn")
        self.assertIsNotNone(package_definition)
        self.assertEqual(package_definition.get("name"), "Text color probe")
        self.assertEqual(packages[0].findall(".//NormalView"), [])
        self.assertEqual(packages[0].findall(".//CommentText"), [])
