"""Grouped local text and cubic geometry survive relocated source-only rebuilding."""

import hashlib
import os
import shutil
import sys
import unittest
import xml.etree.ElementTree as ET
from collections.abc import Callable
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Cubic, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.runtime import Runtime
from plaineda.symbol.engine import build, extract, load_collection, semantic_state, write_source
from plaineda.symbol.model import Graphic, GraphicGroup, Label, Symbol, Unit, View


def assert_grouped_text_facts(
    test: unittest.TestCase,
    root: ET.Element,
    curve_points: tuple[tuple[tuple[int, int], ...], ...] = (
        ((0, 0), (20, 40), (60, 40), (80, 0)),
    ),
) -> None:
    """Check literal exported facts independently of semantic normalization."""
    test.assertEqual(len(root.findall("Package")), 1)
    test.assertEqual(len(root.findall(".//LibPart")), 1)
    test.assertEqual(len(root.findall(".//NormalView")), 1)
    test.assertEqual(len(root.findall(".//SymbolVector")), 1)
    (view,) = root.findall(".//NormalView")
    test.assertEqual(view.findall("CommentText"), [])
    (group,) = view.findall("SymbolVector")
    test.assertEqual(
        [child.tag for child in group], ["Defn", *["Bezier"] * len(curve_points), "CommentText"]
    )
    (definition,) = group.findall("Defn")
    test.assertEqual(definition.attrib, {"name": "Glyph", "locX": "100", "locY": "100"})
    for curve, points in zip(group.findall("Bezier"), curve_points, strict=True):
        test.assertEqual(
            [point.attrib for point in curve.findall("BezierPoint/Defn")],
            [{"x": str(x), "y": str(y)} for x, y in points],
        )
    (label,) = group.findall("CommentText/Defn")
    test.assertEqual(
        label.attrib,
        {
            "name": "Inside",
            "locX": "3",
            "locY": "5",
            "textJustification": "0",
            "x1": "3",
            "y1": "5",
            "x2": "3",
            "y2": "5",
        },
    )
    (font,) = group.findall("CommentText/TextFont/Defn")
    test.assertEqual(font.get("orientation"), "0")
    test.assertEqual(font.get("escapement"), "0")


def source_hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureGroupedTextTests(unittest.TestCase):
    def test_cubic_shell_local_label_survives_relocated_source_only_generation_two(self) -> None:
        base = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        if not base:
            self.skipTest("Set PLAINEDA_NATIVE_TEST_ROOT to an external evidence directory.")
        directory = Path(base) / uuid4().hex[:10]
        print(f"Capture grouped local text evidence: {directory}", flush=True)
        geometry = GeometryPath(
            (
                Cubic(
                    Point(D(0), D(0)), Point(D(20), D(40)), Point(D(60), D(40)), Point(D(80), D(0))
                ),
            )
        )
        self.check_grouped_text((geometry,), assert_grouped_text_facts, directory)

    def check_grouped_text(
        self,
        geometries: tuple[GeometryPath, ...],
        assert_facts: Callable[[unittest.TestCase, ET.Element], None],
        directory: Path,
    ) -> None:
        """Exercise grouped artwork through the same isolated two-generation proof."""
        source = directory / "g1/authored/symbol.toml"
        symbol = Symbol(
            "grouped-text-shell",
            "GroupedTextShell",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            groups=(
                                GraphicGroup(
                                    "Glyph",
                                    Point(D(100), D(100)),
                                    tuple(Graphic(geometry) for geometry in geometries),
                                    (Label("Inside", Point(D(3), D(5))),),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )
        write_source(symbol, source)
        authored = load_collection(source).value
        expected = semantic_state(authored)
        authored_hashes = source_hashes(source.parent)
        runtime = Runtime.discover(timeout=60)
        capture = NativeCapture(runtime)
        relocated = directory / "relocated/nested/source"
        relocated_hashes: dict[str, str] = {}
        for generation in (1, 2):
            work = directory / f"g{generation}"
            native = work / "candidate.olb"
            build(source, native, work / "build-state", capture)
            xml = work / "independent.xml"
            runtime.export(native, xml, work / "independent-runtime")
            assert_facts(self, ET.parse(xml).getroot())
            extracted = extract(native, work / "extracted", work / "extract-state", capture)
            observed = load_collection(extracted).value
            # Always retain the authored oracle: extracted labels have generated bounds.
            self.assertEqual(semantic_state(observed, expected=authored), expected)
            (observed_symbol,) = observed.symbols
            (unit,) = observed_symbol.units
            (view,) = unit.views
            (group,) = view.groups
            self.assertEqual(group.name, "Glyph")
            self.assertEqual(group.at, Point(D(100), D(100)))
            self.assertEqual(tuple(member.geometry for member in group.graphics), geometries)
            (label,) = group.labels
            self.assertEqual(label.content, "Inside")
            self.assertEqual(label.at, Point(D(3), D(5)))
            self.assertEqual(label.bounds, (Point(D(3), D(5)), Point(D(3), D(5))))
            self.assertEqual(label.rotation, 0)
            self.assertEqual(label.color, 48)
            if generation == 1:
                self.assertEqual(source_hashes(source.parent), authored_hashes)
                shutil.copytree(extracted.parent, relocated)
                relocated_hashes = source_hashes(relocated)
                self.assertEqual(relocated_hashes, source_hashes(extracted.parent))
                self.assertTrue(relocated_hashes)
                self.assertTrue(all(Path(name).suffix == ".toml" for name in relocated_hashes))
                work.rename(directory / "retired-g1")
                self.assertFalse(work.exists())
                source = relocated / extracted.name
                self.assertTrue(source.is_file())
        self.assertEqual(source_hashes(relocated), relocated_hashes)
        self.assertEqual(source_hashes(directory / "retired-g1/authored"), authored_hashes)
