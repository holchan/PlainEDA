"""Named drawing groups preserve membership, local frames and strict source boundaries."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, loads
from plaineda.core.geometry import Cubic, DrawingPolyline, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.mapping import render_state
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_view, write_view
from plaineda.symbol.model import (
    Graphic,
    GraphicGroup,
    Stroke,
    Symbol,
    Unit,
    View,
    group_data,
    group_from_data,
    view_data,
    view_from_data,
)


class CaptureGroupTests(unittest.TestCase):
    def setUp(self):
        self.member = Graphic(DrawingPolyline((Point(0, 0), Point(4, 8), Point(8, 0))))
        self.group = GraphicGroup("Hysteresis", Point(18, 16), (self.member,))
        self.view = View("normal", groups=(self.group,))

    def test_source_and_native_plan_retain_named_local_group(self):
        restored = view_from_data(loads(dumps(view_data(self.view))))
        self.assertEqual(restored, self.view)
        root = ET.Element("LibPart")
        write_view(root, self.view)
        restored = read_view(root[0], "normal")
        self.assertEqual(restored.groups[0].name, "Hysteresis")
        self.assertEqual(restored.groups[0].at, Point(18, 16))
        self.assertEqual(restored.groups[0].graphics[0].geometry, self.member.geometry)
        self.assertEqual(self.state(restored), self.state(self.view))

    def test_grouped_bezier_uses_the_symbol_graphic_reader_and_writer(self):
        member = Graphic(
            GeometryPath((Cubic(Point(0, 0), Point(2, 4), Point(6, 4), Point(8, 0)),))
        )
        group = replace(self.group, graphics=(member,))
        view = replace(self.view, groups=(group,))
        root = ET.Element("LibPart")

        write_view(root, view)
        restored = read_view(root[0], "normal")

        self.assertEqual(restored.groups[0].graphics, (member,))
        self.assertEqual(self.state(restored), self.state(view))
        changed = replace(
            member,
            geometry=GeometryPath((Cubic(Point(0, 0), Point(2, 4), Point(7, 4), Point(8, 0)),)),
        )
        changed_view = replace(view, groups=(replace(group, graphics=(changed,)),))
        self.assertNotEqual(self.state(view), self.state(changed_view))

    def state(self, view):
        return symbol_state(Symbol("s", "S", (Unit("main", (view,)),)))

    def test_grouped_bezier_fill_is_refused_by_native_source_writer(self):
        member = Graphic(
            GeometryPath((Cubic(Point(0, 0), Point(2, 4), Point(6, 4), Point(8, 0)),)),
            Stroke(fill="solid"),
        )
        group = replace(self.group, graphics=(member,))
        view = replace(self.view, groups=(group,))
        root = ET.Element("LibPart")

        with self.assertRaises(PlainEDAError) as caught:
            write_view(root, view)

        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_BEZIER_FILL_UNSUPPORTED"
        )

    def test_native_semantics_ignore_selectors_but_protect_name_frame_and_contents(self):
        renamed = group_from_data(group_data(self.group).with_field("id", "legacy-selector"))
        self.assertEqual(self.state(self.view), self.state(replace(self.view, groups=(renamed,))))
        self.assertEqual(
            render_state(Unit("one", (self.view,))),
            render_state(Unit("two", (replace(self.view, groups=(renamed,)),))),
        )
        for changed in (
            replace(self.group, name="Different"),
            replace(self.group, at=Point(19, 16)),
            replace(self.group, graphics=()),
            replace(self.group, graphics=(replace(self.member, stroke=Stroke("dash")),)),
            replace(
                self.group,
                graphics=(
                    replace(
                        self.member,
                        geometry=DrawingPolyline((Point(0, 0), Point(5, 8), Point(8, 0))),
                    ),
                ),
            ),
        ):
            self.assertNotEqual(
                self.state(self.view), self.state(replace(self.view, groups=(changed,)))
            )

    def test_unknown_group_payload_and_unsupported_native_payload_are_rejected(self):
        with self.assertRaises(PlainEDAError):
            group_from_data(group_data(self.group).with_field("xml", "<hidden/>"))
        for attributes, child in (({"rotation": "1"}, None), ({}, "Unknown")):
            root = ET.Element("LibPart")
            write_view(root, self.view)
            node = root[0].find("SymbolVector")
            node.find("Defn").attrib.update(attributes)
            if child:
                ET.SubElement(node, child)
            with self.assertRaises(PlainEDAError):
                read_view(root[0], "normal")
