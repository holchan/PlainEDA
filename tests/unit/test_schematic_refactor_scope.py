"""Semantic rename resolves inline Symbol declarations in their Page scope."""

import unittest

from plaineda.commands.refactor import prepare
from plaineda.core.document import dumps, freeze, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.schematic.engine import load
from tests.support import temporary_directory


class SchematicRefactorScopeTests(unittest.TestCase):
    def test_connection_definition_can_follow_its_string_reference(self):
        symbol = {
            "schema": "plaineda/symbol/1",
            "id": "bookmark",
            "name": "Bookmark",
            "role": "bookmark",
            "units": [{"schema": "plaineda/symbol-unit/1", "id": "A"}],
        }
        for inline_first in (False, True):
            with self.subTest(inline_first=inline_first), temporary_directory() as root:
                connections = [
                    {"role": "bookmark", "name": "one", "definition": "bookmark", "at": [0, 0]},
                    {"role": "bookmark", "name": "two", "definition": symbol, "at": [10, 0]},
                ]
                if inline_first:
                    connections.reverse()
                source = root / "page.toml"
                source.write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/schematic-page/1",
                                    "id": "page",
                                    "name": "Page",
                                    "connections": connections,
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                load(source)
                plan, validate = prepare(
                    source,
                    "symbol",
                    "bookmark",
                    "marker",
                    EMPTY_RESOLVER,
                    scope="page/page",
                )
                plan.apply(root / "state", validate)
                self.assertEqual(
                    {
                        connection.definition
                        for connection in load(source).value.pages[0].connections
                    },
                    {"marker"},
                )

    def test_forward_inline_definition_is_page_local_for_rename(self):
        symbol = {
            "schema": "plaineda/symbol/1",
            "id": "part",
            "name": "Local part",
            "units": [{"schema": "plaineda/symbol-unit/1", "id": "A"}],
        }
        for inline_first in (False, True):
            with self.subTest(inline_first=inline_first), temporary_directory() as root:
                instances = [
                    {"reference": "U1", "definition": "part", "unit": "A", "at": [0, 0]},
                    {"reference": "U2", "definition": symbol, "unit": "A", "at": [10, 0]},
                ]
                if inline_first:
                    instances.reverse()
                source = root / "schematic.toml"
                source.write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/schematic/1",
                                    "id": "design",
                                    "name": "Design",
                                    "symbols": [{**symbol, "id": "root-part", "name": "Root part"}],
                                    "pages": [
                                        {
                                            "schema": "plaineda/schematic-page/1",
                                            "id": "local",
                                            "name": "Local",
                                            "instances": instances,
                                        },
                                        {
                                            "schema": "plaineda/schematic-page/1",
                                            "id": "other",
                                            "name": "Other",
                                            "symbols": [{**symbol, "name": "Other part"}],
                                            "instances": [
                                                {
                                                    "reference": "U3",
                                                    "definition": "part",
                                                    "unit": "A",
                                                    "at": [0, 0],
                                                },
                                            ],
                                        },
                                    ],
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                original = load(source).value
                self.assertEqual(original.pages[0].symbols[0].name, "Local part")
                before = source.read_bytes()
                plan, validate = prepare(
                    source,
                    "symbol",
                    "part",
                    "local-part",
                    EMPTY_RESOLVER,
                    scope="design/local",
                )
                self.assertEqual(source.read_bytes(), before)
                plan.validate(validate, root / "state")
                plan.apply(root / "state", validate)
                changed = load(source).value
                self.assertEqual(changed.symbols, original.symbols)
                self.assertEqual(changed.pages[1], original.pages[1])
                self.assertEqual(changed.pages[0].symbols[0].id, "local-part")
                self.assertEqual(
                    {instance.definition for instance in changed.pages[0].instances},
                    {"local-part"},
                )


if __name__ == "__main__":
    unittest.main()
