"""Schematic Pages only resolve root or locally owned Symbol definitions."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.schematic.model import Connection, ConnectionRole, Instance, Page, Schematic
from plaineda.symbol.model import Role, Symbol, Unit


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

    def test_connection_definition_role_must_match_its_special_connection_role(self):
        roles = (
            (ConnectionRole.GLOBAL, Role.GLOBAL),
            (ConnectionRole.OFFPAGE, Role.OFFPAGE),
            (ConnectionRole.PORT, Role.PORT),
            (ConnectionRole.ERC, Role.ERC),
            (ConnectionRole.BOOKMARK, Role.BOOKMARK),
            (ConnectionRole.TITLEBLOCK, Role.TITLEBLOCK),
        )
        symbols = tuple(
            Symbol(f"symbol-{index}", f"Symbol {index}", role=symbol_role)
            for index, (_, symbol_role) in enumerate(roles)
        )
        connections = tuple(
            Connection(connection_role, f"CONNECTION_{index}", symbol.id, Point(0, 0))
            for index, ((connection_role, _), symbol) in enumerate(zip(roles, symbols, strict=True))
        )

        Schematic(
            "design",
            "Design",
            (Page("page", "Page", connections=connections),),
            symbols=symbols,
        )

        for connection_role, _ in roles:
            with self.subTest(connection_role=connection_role):
                wrong = Symbol("wrong", "Wrong", role=Role.PIN_SHAPE)
                connection = Connection(connection_role, "CONNECTION", wrong.id, Point(0, 0))
                with self.assertRaises(PlainEDAError) as caught:
                    Schematic(
                        "design",
                        "Design",
                        (Page("page", "Page", connections=(connection,)),),
                        symbols=(wrong,),
                    )

                self.assertEqual(
                    caught.exception.diagnostic.code, "CONNECTION_SYMBOL_ROLE_MISMATCH"
                )
                self.assertEqual(caught.exception.diagnostic.location, "page/connections[0]")

    def test_source_roundtrip_keeps_page_private_symbol_private(self):
        from decimal import Decimal as D

        from plaineda.schematic.comparison import state as schematic_state
        from plaineda.schematic.engine import load, write_source
        from tests.support import temporary_directory

        private = Symbol("private", "Private", (Unit("main"),))
        owner = Page(
            "owner",
            "Owner",
            (Instance("U1", "private", "main", Point(D(0), D(0))),),
            symbols=(private,),
        )
        consumer = Page("consumer", "Consumer")
        original = Schematic("scoped", "Scoped", (owner, consumer))
        with temporary_directory() as root:
            restored = load(write_source(original, root / "schematic.toml")).value
        self.assertEqual(restored.symbols, ())
        self.assertEqual(restored.pages[0].symbols, original.pages[0].symbols)

        promoted = Schematic(
            "scoped",
            "Scoped",
            (
                Page("owner", "Owner", (Instance("U1", "private", "main", Point(D(0), D(0))),)),
                consumer,
            ),
            symbols=(private,),
        )
        self.assertNotEqual(schematic_state(original), schematic_state(promoted))


if __name__ == "__main__":
    unittest.main()
