"""The native grouped-label oracle rejects geometry, placement and extent loss."""

import copy
import unittest
import xml.etree.ElementTree as ET

from tests.native.test_capture_group_text import assert_grouped_text_facts

OBSERVATION = """<Lib><Package><LibPart><NormalView>
<SymbolVector><Defn name="Glyph" locX="100" locY="100"/>
<Bezier><Defn lineStyle="0" lineWidth="0"/>
<BezierPoint><Defn x="0" y="0"/></BezierPoint>
<BezierPoint><Defn x="20" y="40"/></BezierPoint>
<BezierPoint><Defn x="60" y="40"/></BezierPoint>
<BezierPoint><Defn x="80" y="0"/></BezierPoint></Bezier>
<CommentText><Defn name="Inside" locX="3" locY="5" textJustification="0"
x1="3" y1="5" x2="3" y2="5"/>
<TextFont><Defn orientation="0" escapement="0"/></TextFont></CommentText>
</SymbolVector></NormalView></LibPart></Package></Lib>"""


class CaptureGroupTextOracleTests(unittest.TestCase):
    def test_literal_oracle_accepts_the_characterized_facts(self) -> None:
        assert_grouped_text_facts(self, ET.fromstring(OBSERVATION))

    def test_literal_oracle_rejects_changed_facts(self) -> None:
        root = ET.fromstring(OBSERVATION)
        for selector, attribute, value in (
            (".//SymbolVector/Defn", "name", "Changed"),
            (".//SymbolVector/Defn", "locX", "101"),
            (".//SymbolVector/Defn", "locY", "101"),
            (".//CommentText/Defn", "name", "Changed"),
            (".//CommentText/Defn", "locX", "103"),
            (".//CommentText/Defn", "locY", "105"),
            (".//CommentText/Defn", "x1", "4"),
            (".//CommentText/Defn", "y1", "6"),
            (".//CommentText/Defn", "x2", "4"),
            (".//CommentText/Defn", "y2", "6"),
            (".//BezierPoint/Defn", "x", "1"),
            (".//BezierPoint/Defn", "y", "1"),
            (".//TextFont/Defn", "orientation", "900"),
            (".//TextFont/Defn", "escapement", "900"),
        ):
            with self.subTest(selector=selector, attribute=attribute):
                altered = copy.deepcopy(root)
                node = altered.find(selector)
                self.assertIsNotNone(node)
                if node is None:
                    self.fail(selector)
                node.set(attribute, value)
                with self.assertRaises(AssertionError):
                    assert_grouped_text_facts(self, altered)

    def test_literal_oracle_rejects_missing_or_extra_members_and_flattened_text(self) -> None:
        for tag in ("SymbolVector", "CommentText", "Bezier"):
            for duplicate in (False, True):
                with self.subTest(tag=tag, duplicate=duplicate):
                    root = ET.fromstring(OBSERVATION)
                    selector = ".//NormalView" if tag == "SymbolVector" else ".//SymbolVector"
                    parent = root.find(selector)
                    if parent is None:
                        self.fail(tag)
                    node = parent.find(tag)
                    if node is None:
                        self.fail(tag)
                    if duplicate:
                        parent.append(copy.deepcopy(node))
                    else:
                        parent.remove(node)
                    with self.assertRaises((AssertionError, ValueError)):
                        assert_grouped_text_facts(self, root)
        root = ET.fromstring(OBSERVATION)
        (group,) = root.findall(".//SymbolVector")
        (view,) = root.findall(".//NormalView")
        (label,) = group.findall("CommentText")
        group.remove(label)
        view.append(label)
        with self.assertRaises(AssertionError):
            assert_grouped_text_facts(self, root)
