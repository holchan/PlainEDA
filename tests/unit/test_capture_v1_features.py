"""Unit tests for Capture V1 features: label color, grouped text/images, occurrence overrides."""

from __future__ import annotations

import shutil
import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import DrawingPolyline, Point
from plaineda.native.capture import materialize
from plaineda.native.capture.occurrences import read as read_occurrences
from plaineda.native.capture.occurrences import write as write_occurrences
from plaineda.native.capture.semantics import schematic_state, symbol_state
from plaineda.native.capture.symbols import read_symbol, read_view, write_library, write_symbol
from plaineda.native.capture.xml import element
from plaineda.schematic.hierarchy import resolve
from plaineda.schematic.model import (
    Instance,
    OccurrenceOverride,
    Page,
    Scene,
    Schematic,
    occurrence_data,
    occurrence_from_data,
)
from plaineda.schematic.model import data as schematic_data
from plaineda.schematic.model import from_data as schematic_from_data
from plaineda.symbol.model import Font, Graphic, GraphicGroup, Label, Library, Symbol, Unit, View


class CaptureSymbolLabelColorTests(unittest.TestCase):
    def test_non_default_symbol_label_color_roundtrips_xml_and_refuses_dbo_materialization(self):
        label = Label("Alert", Point(D(10), D(20)), color=16711680)
        symbol = Symbol("sym", "Sym", (Unit("main", (View("normal", labels=(label,)),)),))

        root = ET.Element("Lib")
        write_symbol(root, symbol)
        comment = root.find(".//NormalView/CommentText")
        self.assertIsNotNone(comment)
        self.assertEqual(comment.find("Defn").get("color"), "16711680")
        self.assertEqual(
            symbol_state(read_symbol(root.find("Package")), expected=symbol),
            symbol_state(symbol),
        )

        with self.assertRaises(PlainEDAError) as caught:
            materialize._artwork(symbol.units[0].views[0], Path("."))
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_SYMBOL_TEXT_PRESENTATION_UNSUPPORTED"
        )


class CaptureGroupedSymbolTextAndImagesTests(unittest.TestCase):
    def setUp(self):
        self.member = Graphic(DrawingPolyline((Point(0, 0), Point(4, 8), Point(8, 0))))
        self.label = Label(
            "Local label",
            Point(2, 3),
            0,
            2,
            Font("Arial", -10, 8, 700, True),
            bounds=(Point(1, 2), Point(8, 4)),
        )
        self.group = GraphicGroup("Hysteresis", Point(18, 16), (self.member,), (self.label,))
        self.symbol = Symbol(
            "grouped",
            "Grouped",
            (Unit("main", (View("normal", groups=(self.group,)),)),),
        )

    def test_grouped_text_projection_and_dbo_tcl_materialization(self):
        work = ROOT / ".plaineda/tests" / str(uuid4())
        source_xml = work / "source.xml"
        projected_xml = work / "projected.xml"
        try:
            work.mkdir(parents=True, exist_ok=True)
            write_library(Library((self.symbol,)), source_xml)
            materialize.symbol_projection(source_xml, projected_xml)
            projected_root = ET.parse(projected_xml).getroot()
            self.assertIsNone(projected_root.find(".//SymbolVector/CommentText"))

            script = "\n".join(
                materialize._artwork(self.symbol.units[0].views[0], work / "artwork")
            )
            self.assertIn("$::IterDefs_SYMBOL_VECTORS", script)
            self.assertIn('"Hysteresis|18|16"', script)
            self.assertIn("$sv NewCommentText", script)
            self.assertIn("$text SetLocation [DboTclHelper_sMakeCPoint 2 3]", script)
            self.assertIn("$text SetHorizontalTextJustification 2", script)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_finish_library_runs_for_normal_symbol_with_only_grouped_text(self):
        work = ROOT / ".plaineda/tests" / str(uuid4())
        runtime = Mock()
        try:
            materialize.finish_library(
                Library((self.symbol,)),
                work / "lib.olb",
                runtime,
                work / "field-writer",
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)

        runtime.run.assert_called_once()
        script = runtime.run.call_args.args[0]
        self.assertIn("$::IterDefs_SYMBOL_VECTORS", script)
        self.assertIn("$sv NewCommentText", script)

    def test_grouped_text_refuses_non_default_color_and_rotation_and_grouped_images(self):
        colored = replace(self.group, labels=(replace(self.label, color=12),))
        with self.assertRaises(PlainEDAError) as caught_color:
            materialize._artwork(View("normal", groups=(colored,)), Path("."))
        self.assertEqual(
            caught_color.exception.diagnostic.code, "CAPTURE_GROUP_TEXT_COLOR_UNSUPPORTED"
        )

        rotated = replace(self.group, labels=(replace(self.label, rotation=90),))
        with self.assertRaises(PlainEDAError) as caught_rot:
            materialize._artwork(View("normal", groups=(rotated,)), Path("."))
        self.assertEqual(
            caught_rot.exception.diagnostic.code, "CAPTURE_SYMBOL_TEXT_PRESENTATION_UNSUPPORTED"
        )

        root = ET.Element("LibPart")
        write_symbol(ET.Element("Lib"), self.symbol)
        view_node = ET.SubElement(root, "NormalView")
        ET.SubElement(view_node, "Defn", {"suffix": ".Normal"})
        vec = ET.SubElement(view_node, "SymbolVector")
        ET.SubElement(vec, "Defn", {"name": "Grp", "locX": "0", "locY": "0"})
        ET.SubElement(vec, "Bitmap")
        with self.assertRaises(PlainEDAError):
            read_view(view_node, "normal")


class CaptureOccurrenceReferenceAndValueOverridesTests(unittest.TestCase):
    def setUp(self):
        self.leaf = Symbol(
            "res",
            "Res",
            (Unit("main", (View("normal", value="10k", reference="R"),)),),
        )
        self.block = Symbol("blk", "Blk", (Unit("main", (View("normal"),)),))
        self.parent = Page(
            "parent",
            "Parent",
            (
                Instance("X1", "blk", "main", Point(100, 100), contents="child", primitive=False),
                Instance("X2", "blk", "main", Point(300, 100), contents="child", primitive=False),
            ),
        )
        self.child = Page(
            "child-page",
            "Child",
            (
                Instance(
                    "R1",
                    "res",
                    "main",
                    Point(50, 50),
                    properties=Table((("Value", "10k"),)),
                ),
            ),
        )
        self.schematic = Schematic(
            "s",
            "S",
            (self.parent, self.child),
            (self.leaf, self.block),
            scenes=(Scene("main", ("parent",)), Scene("child", ("child-page",))),
        )

    def test_occurrence_override_reference_and_value_source_roundtrip_and_validation(self):
        ov1 = OccurrenceOverride(
            ("parent", "X1", "child-page", "R1"),
            Table((("Tolerance", "1%"),)),
            reference="R101",
            value="4.7k",
        )
        ov2 = OccurrenceOverride(
            ("parent", "X2", "child-page", "R1"),
            reference="R201",
            value="22k",
        )
        self.assertEqual(occurrence_from_data(occurrence_data(ov1)), ov1)
        sch = replace(self.schematic, occurrence_overrides=(ov1, ov2))
        self.assertEqual(schematic_from_data(schematic_data(sch)), sch)

        for prop_name in ("Reference", "Part Reference", "Value"):
            with self.assertRaises(PlainEDAError) as caught:
                OccurrenceOverride(("parent", "X1"), Table(((prop_name, "X"),)))
            self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_PROPERTY")

        with self.assertRaises(PlainEDAError):
            OccurrenceOverride(("parent", "X1"), reference="")

        root_ov = OccurrenceOverride((), value="bad")
        with self.assertRaises(PlainEDAError) as caught_root:
            resolve(replace(self.schematic, occurrence_overrides=(root_ov,)), Mock())
        self.assertEqual(caught_root.exception.diagnostic.code, "REFERENCE_NOT_FOUND")

    def test_occurrence_override_xml_roundtrip_and_semantic_state(self):
        ov1 = OccurrenceOverride(
            ("parent", "X1", "child-page", "R1"),
            Table((("Tolerance", "1%"),)),
            reference="R101",
            value="4.7k",
        )
        ov2 = OccurrenceOverride(
            ("parent", "X2", "child-page", "R1"),
            reference="R201",
            value="22k",
        )
        sch = replace(self.schematic, occurrence_overrides=(ov1, ov2))
        locators = {
            ("parent", "X1"): 10,
            ("parent", "X2"): 20,
            ("child-page", "R1"): 30,
        }
        reverse_locators = {
            ("main", "10"): ("parent", "X1"),
            ("main", "20"): ("parent", "X2"),
            ("child", "30"): ("child-page", "R1"),
        }
        container = ET.Element("Design")
        write_occurrences(container, sch, locators)
        occ_root = container.find("Occurrences")
        self.assertIsNotNone(occ_root)

        restored = read_occurrences(occ_root, self.schematic, reverse_locators)
        self.assertEqual(restored, (ov1, ov2))
        self.assertEqual(
            schematic_state(replace(self.schematic, occurrence_overrides=restored)),
            schematic_state(sch),
        )

    def test_occurrence_override_part_reference_disagreement_is_refused(self):
        occ_root = ET.Element("Occurrences")
        ET.SubElement(occ_root, "Defn")
        top = element(occ_root, "InstOccurrence", refInstId=-1)
        parent = element(top, "InstOccurrence", refInstId=10)
        child = element(parent, "InstOccurrence", refInstId=30)
        element(child, "OccUserProp", name="Reference", val="R101", useredit=0)
        element(child, "OccUserProp", name="Part Reference", val="R999", useredit=0)
        reverse_locators = {
            ("main", "10"): ("parent", "X1"),
            ("child", "30"): ("child-page", "R1"),
        }
        with self.assertRaises(PlainEDAError) as caught:
            read_occurrences(occ_root, self.schematic, reverse_locators)
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_OCCURRENCE_OVERRIDE_UNCHARACTERIZED"
        )

    def test_occurrence_materialization_emits_set_reference_and_set_part_value(self):
        ov1 = OccurrenceOverride(
            ("parent", "X1", "child-page", "R1"),
            Table((("Tolerance", "1%"),)),
            reference="R101",
            value="4.7k",
        )
        sch = replace(self.schematic, occurrence_overrides=(ov1,))
        work = ROOT / ".plaineda/tests" / str(uuid4())
        runtime = Mock()
        try:
            materialize._occurrences(sch, work / "design.dsn", runtime, work / "occ")
        finally:
            shutil.rmtree(work, ignore_errors=True)

        runtime.run.assert_called_once()
        script = runtime.run.call_args.args[0]
        self.assertIn('$occurrence SetReference [DboTclHelper_sMakeCString "R101"]', script)
        self.assertIn('$occurrence SetPartValue [DboTclHelper_sMakeCString "4.7k"]', script)
        self.assertIn(
            '$occurrence NewUserProp [DboTclHelper_sMakeCString "Tolerance"] '
            '[DboTclHelper_sMakeCString "1%"] $status',
            script,
        )


if __name__ == "__main__":
    unittest.main()
