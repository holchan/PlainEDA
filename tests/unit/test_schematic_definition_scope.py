"""Schematic Pages only resolve root or locally owned Symbol definitions."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import Symbol, Unit


class SchematicDefinitionScopeTests(unittest.TestCase):
    def test_page_local_definition_is_available_to_its_own_instances(self):
        local = Symbol("local", "Local", (Unit("main"),))
        owner = Page(
            "owner",
            "Owner",
            (Instance("U1", "local", "main", Point(0, 0)),),
            symbols=(local,),
        )

        value = Schematic("design", "Design", (owner,))

        self.assertEqual(value.pages[0].symbols, (local,))

    def test_root_definition_is_available_to_instances_on_each_page(self):
        shared = Symbol("shared", "Shared", (Unit("main"),))
        pages = tuple(
            Page(
                key,
                name,
                (Instance(f"U{index}", "shared", "main", Point(0, 0)),),
            )
            for index, (key, name) in enumerate((("one", "One"), ("two", "Two")), start=1)
        )

        value = Schematic("design", "Design", pages, symbols=(shared,))

        self.assertEqual(value.definitions, (shared,))

    def test_page_cannot_resolve_a_sibling_pages_private_definition(self):
        private = Symbol("private", "Private", (Unit("main"),))
        owner = Page("owner", "Owner", symbols=(private,))
        consumer = Page(
            "consumer",
            "Consumer",
            (Instance("U1", "private", "main", Point(0, 0)),),
        )

        with self.assertRaises(PlainEDAError) as caught:
            Schematic("design", "Design", (owner, consumer))

        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        self.assertEqual(caught.exception.diagnostic.location, "U1")


if __name__ == "__main__":
    unittest.main()
