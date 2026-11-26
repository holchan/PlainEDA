"""Multiple grouped curves and local text require fresh native qualification."""

import os
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from plaineda.core.geometry import Cubic, Point
from plaineda.core.geometry import Path as GeometryPath
from tests.native import test_capture_group_text as grouped_text


def grouped_curves() -> tuple[GeometryPath, ...]:
    """Return a continuous two-cubic chain and a distinct nearby cubic."""
    return (
        GeometryPath(
            (
                Cubic(
                    Point(D(0), D(0)), Point(D(20), D(40)), Point(D(60), D(40)), Point(D(80), D(0))
                ),
                Cubic(
                    Point(D(80), D(0)),
                    Point(D(100), D(-40)),
                    Point(D(140), D(-40)),
                    Point(D(160), D(0)),
                ),
            )
        ),
        GeometryPath(
            (
                Cubic(
                    Point(D(0), D(20)),
                    Point(D(20), D(60)),
                    Point(D(60), D(60)),
                    Point(D(80), D(20)),
                ),
            )
        ),
    )


def assert_multiple_geometry_facts(test: unittest.TestCase, root: ET.Element) -> None:
    """Check literal controls, multiplicity, local scope and label facts."""
    test.assertEqual(root.findall(".//NormalView/Bezier"), [])
    for definition in root.findall(".//SymbolVector/Bezier/Defn"):
        test.assertEqual(definition.attrib, {"lineStyle": "0", "lineWidth": "0"})
    grouped_text.assert_grouped_text_facts(
        test,
        root,
        (
            ((0, 0), (20, 40), (60, 40), (80, 0), (100, -40), (140, -40), (160, 0)),
            ((0, 20), (20, 60), (60, 60), (80, 20)),
        ),
    )


class NativeCaptureMultipleGroupedGeometryTests(grouped_text.NativeCaptureGroupedTextTests):
    def test_cubic_shell_local_label_survives_relocated_source_only_generation_two(self) -> None:
        base = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        if not base:
            self.skipTest("Set PLAINEDA_NATIVE_TEST_ROOT to an external evidence directory.")
        directory = Path(base) / uuid4().hex[:10]
        print(f"Capture multiple grouped geometry evidence: {directory}", flush=True)
        self.check_grouped_text(grouped_curves(), assert_multiple_geometry_facts, directory)
