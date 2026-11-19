"""Explicit Normal/Convert sources preserve numeric Units through native generations."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import load
from plaineda.core.geometry import Point
from plaineda.native.capture.port import connect
from plaineda.symbol.engine import build, extract, load_collection, semantic_state, write_source
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeSymbolSourceUXTests(unittest.TestCase):
    def test_numeric_units_and_explicit_convert_files_two_source_isolated_generations(self):
        root = Path.home() / "Documents/Codex/capture-tests" / str(uuid4())[:8]
        print(f"Unit source UX native evidence: {root}", flush=True)
        names = tuple(str(n) for n in range(1, 38))
        units = tuple(
            Unit(
                name,
                (
                    View("normal", (Pin("input", "IN", 0, Point(10, 0), Point(0, 0)),)),
                    View("convert", (Pin("input", "ALT", 0, Point(0, 10), Point(0, 0)),)),
                ),
            )
            for name in names
        )
        symbol = Symbol(
            "package",
            "Source UX",
            units,
            homogeneous=False,
            numbering=0,
            mappings=tuple(PhysicalMapping(name, ((0, "DF" + name),), name) for name in names),
        )
        source = root / "authored/symbol.toml"
        write_source(symbol, source)
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            declaration = load(source)
            if declaration.get("domain") == "symbol":
                declaration = load(
                    source.parent / declaration.require("symbols")[0].require("file")
                )
            self.assertEqual(
                tuple(row.require("id") for row in declaration.require("units")), names
            )
            self.assertTrue(all(row.get("convert_file") for row in declaration.require("units")))
            native = build(
                source, root / f"generation-{generation}.olb", root / f"state-{generation}", runtime
            )
            source = extract(
                native,
                root / f"extracted-{generation}",
                root / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(semantic_state(load_collection(source).value), expected)
            native.rename(root / f"retired-{generation}.olb")
