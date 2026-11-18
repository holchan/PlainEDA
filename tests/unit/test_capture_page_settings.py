"""Capture Page settings use the documented typed source fields."""

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.native.capture.schematics import read_settings, write_settings
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.xml import Reader, element
from plaineda.schematic.model import Page, Schematic, page_data, page_from_data


class CapturePageSettingsTests(unittest.TestCase):
    def test_documented_grid_settings_roundtrip_and_mutations_compare(self):
        settings = Table((("horizontal_width", 10), ("vertical_width", 12)))
        page = Page("page", "Page", settings=settings)
        schematic = Schematic("schematic", "Schematic", (page,))
        self.assertEqual(page_from_data(page_data(page)), page)

        root = ET.Element("Root")
        page_node = element(root, "Page")
        write_settings(page_node, settings)
        observed = read_settings(Reader(page_node))
        self.assertEqual(observed, settings)

        changed = Page("page", "Page", settings=Table((("horizontal_width", 11),)))
        self.assertNotEqual(
            schematic_state(schematic),
            schematic_state(Schematic("schematic", "Schematic", (changed,))),
        )

    def test_source_and_writer_reject_unknown_fields_and_wrong_types(self):
        cases = (
            ("unknown field", Table((("grid_width", 10),)), "UNKNOWN_AUTHORED_FIELD"),
            ("integer encoded as text", Table((("horizontal_width", "10"),)), "EXPECTED_INTEGER"),
            ("paper size encoded as integer", Table((("paper_size", 4),)), "EXPECTED_TEXT"),
            (
                "margin contains boolean",
                Table((("outer_margin", (0, True)),)),
                "INVALID_NUMBER",
            ),
            (
                "font height contains boolean",
                Table((("font", Table((("height", True),))),)),
                "EXPECTED_INTEGER",
            ),
        )
        for label, settings, code in cases:
            with self.subTest(case=label):
                document = page_data(Page("page", "Page")).with_field("settings", settings)
                with self.assertRaises(PlainEDAError) as source_error:
                    page_from_data(document)
                self.assertEqual(source_error.exception.diagnostic.code, code)

                root = ET.Element("Page")
                element(root, "Page")
                with self.assertRaises(PlainEDAError) as writer_error:
                    write_settings(root, settings)
                self.assertEqual(writer_error.exception.diagnostic.code, code)
                self.assertEqual(len(root), 1)

        with self.assertRaises(PlainEDAError) as caught:
            Page("page", "Page", settings=cast(Table, "not a table"))
        self.assertEqual(caught.exception.diagnostic.code, "EXPECTED_TABLE")


if __name__ == "__main__":
    unittest.main()
