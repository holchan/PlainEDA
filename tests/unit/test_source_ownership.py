"""Owned decomposition and intentional sharing are independent of folder layout."""

import shutil
import unittest

from plaineda.core.composition import relationship
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.source_documents import resolve_document
from plaineda.core.source_graph import File, Ref, SourceGraph, source
from plaineda.schematic.authoring import blank as blank_schematic
from plaineda.schematic.authoring import blank_page
from plaineda.schematic.engine import load as load_schematic
from plaineda.symbol.authoring import blank as blank_symbol
from plaineda.symbol.authoring import blank_unit
from plaineda.symbol.engine import load as load_symbol
from tests.support import temporary_directory


class SourceOwnershipTests(unittest.TestCase):
    def test_file_is_typed_and_never_inferred_from_ref_location(self):
        with temporary_directory() as root:
            child = root / "child.toml"
            child.write_text('schema="test/child/1"\nid="main"\nvalue=7\n', encoding="utf-8")
            graph = SourceGraph()
            for kind in ("file", "ref"):
                raw = table(freeze({kind: "child.toml", "id": "main", "schema": "test/child/1"}))
                self.assertTrue(relationship(raw))
                self.assertIsInstance(source(raw), File if kind == "file" else Ref)
                graph.resolve_table(source(raw), owner=root / "root.toml")
            edges = graph.snapshot().edges
            self.assertEqual({edge.relationship for edge in edges}, {"file", "ref"})
            self.assertEqual({edge.target for edge in edges}, {str(child)})
            self.assertEqual(len(graph.snapshot().inputs), 1)
            child.write_text("value=8\n", encoding="utf-8")
            with self.assertRaises(PlainEDAError) as caught:
                graph.snapshot()
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_owned_file_requires_portable_path_and_exclusive_tag(self):
        for value in (
            "",
            "/tmp/a.toml",
            "C:/a.toml",
            "C:a.toml",
            "\\a.toml",
            "a\\b.toml",
            "id:main",
            "symbol@parts:a",
            "../CON.toml",
            "a//b.toml",
        ):
            with self.subTest(value=value), self.assertRaises(PlainEDAError) as caught:
                File(value)
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_OWNED_FILE")
        self.assertEqual(File("../separate/owned.toml").locator, "../separate/owned.toml")
        with self.assertRaises(PlainEDAError):
            source(table(freeze({"file": "child.toml", "ref": "child.toml"})))

    def test_owned_file_expected_schema_identity_section_and_cycle(self):
        with temporary_directory() as root:
            child = root / "child.toml"
            child.write_text('schema="test/1"\nid="main"\n[settings]\nvalue=7\n', encoding="utf-8")
            self.assertEqual(
                SourceGraph()
                .resolve_table(
                    File("child.toml", "main", "test/1", ("settings",)), owner=root / "root.toml"
                )
                .require("value"),
                7,
            )
            for selected, code in (
                (File("child.toml", "wrong"), "REFERENCE_ID_MISMATCH"),
                (File("child.toml", schema="wrong"), "SOURCE_DOMAIN_MISMATCH"),
            ):
                with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                    SourceGraph().resolve_table(selected, owner=root / "root.toml")
                self.assertEqual(caught.exception.diagnostic.code, code)
            child.write_text('file="root.toml"\n', encoding="utf-8")
            (root / "root.toml").write_text('file="child.toml"\n', encoding="utf-8")
            with self.assertRaises(PlainEDAError) as caught:
                SourceGraph().resolve_table(root / "root.toml")
            self.assertEqual(caught.exception.diagnostic.code, "DEPENDENCY_CYCLE")

    def test_nested_file_and_composed_relationship_keep_declaration_location(self):
        with temporary_directory() as root:
            owned = root / "owned"
            owned.mkdir()
            (owned / "unit.toml").write_text("value=4\n", encoding="utf-8")
            (owned / "parent.toml").write_text('child={file="unit.toml"}\n', encoding="utf-8")
            selected = root / "root.toml"
            selected.write_text('[[compose]]\nsource="owned/parent.toml"\n', encoding="utf-8")
            graph = SourceGraph()
            child = table(graph.resolve_table(selected).require("child"))
            self.assertEqual(graph.owner(child, selected), owned / "parent.toml")
            value = graph.resolve_table(source(child), owner=graph.owner(child, selected))
            self.assertEqual(value.require("value"), 4)
            self.assertEqual(
                {edge.relationship for edge in graph.snapshot().edges}, {"root", "compose", "file"}
            )
            blank = Table((("schema", "test/1"),))
            (owned / "document.toml").write_text('schema="test/1"\nvalue=4\n', encoding="utf-8")
            resolve_document(graph, File("owned/document.toml"), blank, owner=selected)
            self.assertTrue(
                any(
                    edge.relationship == "file" and edge.target.endswith("document.toml")
                    for edge in graph.snapshot().edges
                )
            )

    def test_symbol_units_and_schematic_pages_can_be_owned_or_shared(self):
        with temporary_directory() as root:
            original = root / "original"
            original.mkdir()
            (original / "unit.toml").write_text(dumps(blank_unit()), encoding="utf-8")
            (original / "page.toml").write_text(dumps(blank_page()), encoding="utf-8")
            for kind in ("file", "ref"):
                symbol = blank_symbol().with_field("units", (Table(((kind, "unit.toml"),)),))
                schematic = blank_schematic().with_field("pages", (Table(((kind, "page.toml"),)),))
                (original / "symbol.toml").write_text(dumps(symbol), encoding="utf-8")
                (original / "schematic.toml").write_text(dumps(schematic), encoding="utf-8")
                relocated = root / kind
                shutil.copytree(original, relocated)
                for filename, loader in (
                    ("symbol.toml", load_symbol),
                    ("schematic.toml", load_schematic),
                ):
                    before, after = loader(original / filename), loader(relocated / filename)
                    self.assertEqual(before.value, after.value)
                    edges = [edge for edge in after.snapshot.edges if edge.relationship != "root"]
                    self.assertEqual([edge.relationship for edge in edges], [kind])


if __name__ == "__main__":
    unittest.main()
