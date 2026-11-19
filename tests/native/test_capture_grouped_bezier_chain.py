"""Source-isolated native grouped Bezier preservation through two generations."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Cubic, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.port import connect
from plaineda.symbol.engine import build, extract, load_collection, semantic_state, write_source
from plaineda.symbol.model import Graphic, GraphicGroup, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeGroupedBezierChainTests(unittest.TestCase):
    def test_two_cubic_grouped_bezier_chain_survives_reopen_and_source_only_generation_two(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(
                Path(__file__).resolve().parents[2] / ".plaineda/capture-tests"
            )
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture two-cubic Bezier chain evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        first = Cubic(Point(0, 0), Point(20, 40), Point(60, 40), Point(80, 0))
        second = Cubic(Point(80, 0), Point(100, -40), Point(140, -40), Point(160, 0))
        geometry = GeometryPath((first, second))
        member = Graphic(geometry)
        symbol = Symbol(
            "grouped-bezier-chain",
            "Grouped Bezier Chain",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            groups=(
                                GraphicGroup("ContinuousCurve", Point(200, 200), (member,)),
                            ),
                        ),
                    ),
                ),
            ),
        )
        write_source(symbol, source, directory / "assets")
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            extracted = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            observed = load_collection(extracted).value
            self.assertEqual(semantic_state(observed), expected)
            (observed_symbol,) = observed.symbols
            (unit,) = observed_symbol.units
            (view,) = unit.views
            (group,) = view.groups
            (observed_member,) = group.graphics
            self.assertEqual(group.name, "ContinuousCurve")
            self.assertEqual(group.at, Point(200, 200))
            self.assertEqual(observed_member.geometry, geometry)
            self.assertEqual(len(observed_member.geometry.segments), 2)
            native.rename(directory / f"unavailable-generation-{generation}.olb")
            source.parent.rename(directory / f"unavailable-source-{generation}")
            source = extracted
