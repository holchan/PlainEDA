"""Public authoring examples must survive the adapter's static construction plan."""

import unittest
from pathlib import Path

from plaineda.native.capture.schematics import read_design, write_design
from plaineda.native.capture.semantics import schematic_state, symbol_state
from plaineda.native.capture.symbols import read_library, write_library
from plaineda.schematic.engine import load
from plaineda.symbol.engine import load_collection
from tests.support import temporary_directory

EXAMPLES = Path(__file__).resolve().parents[2] / "docs/examples"


class AuthoringExampleTests(unittest.TestCase):
    def test_multipart_symbol_preserves_pin_mappings_and_views_in_the_native_plan(self):
        value = load_collection(EXAMPLES / "symbol/dual-amplifier/symbol.toml").value
        with temporary_directory() as root:
            path = root / "library.xml"
            write_library(value, path)
            observed = read_library(path)
            self.assertEqual(
                tuple(symbol_state(symbol) for symbol in value.symbols),
                tuple(symbol_state(symbol) for symbol in observed.symbols),
            )

    def test_repeated_hierarchy_preserves_interfaces_and_values_in_the_native_plan(self):
        value = load(EXAMPLES / "schematic/two-channels/schematic.toml").value
        with temporary_directory() as root:
            path = root / "design.xml"
            write_design(value, path)
            self.assertEqual(schematic_state(value), schematic_state(read_design(path)))
