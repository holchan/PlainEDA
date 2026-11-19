"""Grouped Symbol labels remain typed, local and explicit through XML planning."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, loads
from plaineda.core.geometry import DrawingPolyline, Point
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_view, write_library, write_view
from plaineda.symbol.model import (
    Font,
    Graphic,
    GraphicGroup,
    Label,
    Library,
    Symbol,
    Unit,
    View,
    group_data,
    group_from_data,
)


class CaptureGroupTextTests(unittest.TestCase):
    def setUp(self):
        member = Graphic(DrawingPolyline((Point(0, 0), Point(4, 8), Point(8, 0))))
        self.group = GraphicGroup("Hysteresis", Point(18, 16), (member,))
        self.view = View("normal", groups=(self.group,))

    @staticmethod
    def _state(view):
        return symbol_state(Symbol("s", "S", (Unit("main", (view,)),)))

    def test_grouped_text_is_typed_local_source_and_uses_existing_label_codec(self):
        label = Label(
            "Local label",
            Point(2, 3),
            90,
            2,
            Font("Arial", -10, 8, 700, True),
            bounds=(Point(1, 2), Point(8, 4)),
        )
        group = replace(self.group, labels=(label, label))
        view = replace(self.view, groups=(group,))

        restored_source = group_from_data(loads(dumps(group_data(group))))
        self.assertEqual(restored_source, group)
        serialized = group_data(group)
        self.assertIsNone(serialized.get("id"))
        self.assertTrue(all(item.get("id") is None for item in serialized.require("labels")))

        root = ET.Element("LibPart")
        write_view(root, view)
        native_view = root.find("NormalView")
        native_group = native_view.find("SymbolVector")
        nested_labels = native_group.findall("CommentText")
        self.assertEqual(len(nested_labels), 2)
        label_definition = nested_labels[0].find("Defn")
        self.assertEqual(label_definition.get("name"), "Local label")
        self.assertEqual(label_definition.get("locX"), "2")
        self.assertEqual(label_definition.get("locY"), "3")

        restored_view = read_view(native_view, "normal")
        self.assertEqual(restored_view.groups[0].labels, (label, label))
        self.assertEqual(restored_view.labels, ())
        self.assertEqual(self._state(restored_view), self._state(view))

        changed = replace(label, at=Point(2, 4))
        changed_view = replace(view, groups=(replace(group, labels=(changed, label)),))
        self.assertNotEqual(self._state(view), self._state(changed_view))

    def test_grouped_text_preserves_scope_and_refuses_unverified_color(self):
        label = Label("Inside", Point(3, 5))
        view = replace(self.view, groups=(replace(self.group, labels=(label,)),))
        root = ET.Element("LibPart")
        write_view(root, view)
        native_view = root.find("NormalView")
        native_group = native_view.find("SymbolVector")
        self.assertIsNotNone(native_group.find("CommentText"))
        self.assertIsNone(native_view.find("CommentText"))

        colored = replace(label, color=20)
        colored_view = replace(self.view, groups=(replace(self.group, labels=(colored,)),))
        root = ET.Element("LibPart")
        with self.assertRaises(PlainEDAError) as caught:
            write_view(root, colored_view)
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_GROUP_TEXT_COLOR_UNSUPPORTED"
        )

    def test_native_library_writer_and_projection_route_grouped_text_to_dbo(self):
        label = Label("Inside", Point(3, 5))
        group = replace(self.group, labels=(label,))
        symbol = Symbol(
            "grouped",
            "Grouped",
            (Unit("main", (replace(self.view, groups=(group,)),)),),
        )

        destination = ROOT / ".plaineda/tests" / str(uuid4()) / "grouped.xml"
        projected = destination.with_name("projected.xml")
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            write_library(Library((symbol,)), destination)
            from plaineda.native.capture.materialize import _artwork, symbol_projection

            symbol_projection(destination, projected)
            projected_root = ET.parse(projected).getroot()
            self.assertIsNone(projected_root.find(".//SymbolVector/CommentText"))
            script = "\n".join(_artwork(symbol.units[0].views[0], destination.parent))
            self.assertIn("$::IterDefs_SYMBOL_VECTORS", script)
            self.assertIn("$sv NewCommentText", script)
        finally:
            if destination.parent.exists():
                import shutil

                shutil.rmtree(destination.parent, ignore_errors=True)

    def test_group_semantics_normalizes_only_generated_unbounded_text_extents(self):
        label = Label("Unbounded", Point(3, 5))
        view = replace(self.view, groups=(replace(self.group, labels=(label,)),))
        expected = Symbol("s", "S", (Unit("main", (view,)),))
        root = ET.Element("LibPart")
        write_view(root, view)
        native_view = root.find("NormalView")
        observed_view = read_view(native_view, "normal")
        observed = Symbol("s", "S", (Unit("main", (observed_view,)),))

        self.assertEqual(symbol_state(observed, expected=expected), symbol_state(expected))

        changed_label = replace(label, at=Point(3, 6))
        changed_view = read_view(native_view, "normal")
        changed_group = replace(changed_view.groups[0], labels=(changed_label,))
        changed = Symbol(
            "s", "S", (Unit("main", (replace(changed_view, groups=(changed_group,)),)),)
        )
        self.assertNotEqual(symbol_state(changed, expected=expected), symbol_state(expected))

    def test_group_reader_accepts_comment_and_ordinary_text_nodes(self):
        label = Label("Inside", Point(3, 5))
        view = replace(self.view, groups=(replace(self.group, labels=(label,)),))
        root = ET.Element("LibPart")
        write_view(root, view)
        native_view = root.find("NormalView")
        native_group = native_view.find("SymbolVector")
        comment = native_group.find("CommentText")
        comment.tag = "Text"
        definition = comment.find("Defn")
        definition.attrib["text"] = definition.attrib.pop("name")
        font = comment.find("TextFont")
        font.tag = "Font"

        restored = read_view(native_view, "normal")

        self.assertEqual(restored.groups[0].labels[0].content, label.content)
        self.assertEqual(restored.groups[0].labels[0].at, label.at)

    def test_uncharacterized_group_children_remain_rejected(self):
        root = ET.Element("LibPart")
        write_view(root, self.view)
        native_view = root.find("NormalView")
        native_group = native_view.find("SymbolVector")
        ET.SubElement(native_group, "Bitmap")

        with self.assertRaises(PlainEDAError):
            read_view(native_view, "normal")


if __name__ == "__main__":
    unittest.main()
