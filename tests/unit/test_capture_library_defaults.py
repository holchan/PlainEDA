"""Capture collection defaults use the shared typed slot inventory."""

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import capture_bindings
from plaineda.capture.defaults import effective
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.native.capture.symbols import read_defaults, write_defaults
from plaineda.native.capture.xml import element, write_font
from plaineda.symbol.engine import load_collection, semantic_state
from plaineda.symbol.model import Font, Library, font_data

BINDINGS = capture_bindings()


class CaptureLibraryDefaultsTests(unittest.TestCase):
    def test_source_loader_rejects_invalid_default_slots_before_build(self):
        fixtures = (
            ROOT / "tests/fixtures/capture-defaults-duplicate-font-index.toml",
            ROOT / "tests/fixtures/capture-defaults-out-of-profile-mapping.toml",
        )
        for fixture in fixtures:
            with self.subTest(fixture=fixture.name), self.assertRaises(PlainEDAError) as caught:
                load_collection(fixture)
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_DEFAULT_OVERRIDE")

    def test_native_default_slots_roundtrip_as_sparse_typed_overrides(self):
        authored = Table(
            (
                ("field_mappings", (Table((("index", 2), ("value", "Part Reference"))),)),
                (
                    "fonts",
                    (Table((("index", 5), ("style", font_data(Font("Arial", -13, 0, 600))))),),
                ),
                ("page", Table((("PinToPin", 125),))),
                ("placed_primitive", True),
            )
        )
        root = ET.Element("Lib")

        write_defaults(root, authored, "symbol")

        node = root.find("DefaultValues")
        if node is None:
            self.fail("The library writer omitted DefaultValues.")
        observed = read_defaults(node, "symbol")
        self.assertEqual(effective(observed, "symbol"), effective(authored, "symbol"))
        self.assertEqual(len(observed.get("fonts", ())), 1)
        self.assertEqual(len(observed.get("field_mappings", ())), 1)

    def test_native_default_reader_rejects_duplicate_or_out_of_profile_slots(self):
        cases = (
            ("duplicate font index", (5, 5), ()),
            ("font index outside 0 through 23", (24,), ()),
            ("duplicate field mapping index", (), (2, 2)),
            ("field mapping index outside 1 through 8", (), (0,)),
        )
        for label, font_indexes, mapping_indexes in cases:
            with self.subTest(case=label):
                library = ET.Element("Lib")
                root = element(library, "DefaultValues")
                for index in font_indexes:
                    write_font(root, "DefaultFont", Font(), index=index)
                for index in mapping_indexes:
                    element(root, "DefaultPartFieldMapping", index=index, val="RefDes")

                with self.assertRaises(PlainEDAError) as caught:
                    read_defaults(root, "symbol")

                self.assertEqual(caught.exception.diagnostic.code, "INVALID_DEFAULT_OVERRIDE")

        invalid_source = Table(
            (
                (
                    "fonts",
                    (Table((("index", 24), ("style", font_data(Font(height=8))))),),
                ),
            )
        )
        output = ET.Element("Lib")
        with self.assertRaises(PlainEDAError) as caught:
            write_defaults(output, invalid_source, "symbol")
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_DEFAULT_OVERRIDE")
        self.assertEqual(list(output), [])

    def test_comparator_normalizes_factory_equal_defaults_but_detects_slot_changes(self):
        empty = Library(())
        explicit_factory_defaults = Library(
            (),
            Table(
                (
                    ("drawn_primitive", False),
                    ("field_mappings", (Table((("index", 1), ("value", ""))),)),
                    (
                        "fonts",
                        (Table((("index", 0), ("style", font_data(Font(height=8))))),),
                    ),
                    ("placed_primitive", False),
                )
            ),
        )
        changed_mapping = Library(
            (), Table((("field_mappings", (Table((("index", 1), ("value", "Reference"))),)),))
        )

        self.assertEqual(
            semantic_state(empty, projection=BINDINGS.symbol_projection),
            semantic_state(explicit_factory_defaults, projection=BINDINGS.symbol_projection),
        )
        self.assertNotEqual(
            semantic_state(empty, projection=BINDINGS.symbol_projection),
            semantic_state(changed_mapping, projection=BINDINGS.symbol_projection),
        )


if __name__ == "__main__":
    unittest.main()
