"""Template ownership remains explicit across Board property source relationships."""

import shutil
import unittest
from pathlib import Path

from plaineda.application import Context, CreateRequest, registry
from plaineda.board import model, source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, load, sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.symbol import authoring
from plaineda.symbol.engine import load as load_symbol
from tests.support import temporary_directory


def write(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8")


class ProjectTemplateWorkflowTests(unittest.TestCase):
    def test_board_property_composition_keeps_its_explicit_shared_source(self):
        with temporary_directory() as root:
            properties = model.BoardProperties(
                definitions=(model.PropertyDefinition("BOARD_NOTE", "STRING", ("symbols",)),)
            )
            original = root / "template/board.toml"
            shared = original.parent / "properties.toml"
            write(shared, source.section_data("properties", properties))
            write(
                original,
                source.blank().with_field(
                    "properties", table(freeze({"compose": [{"source": "properties.toml"}]}))
                ),
            )
            destination = root / "copy/board.toml"
            registry().create(
                "board",
                CreateRequest("Copy", output=destination, template=original),
                Context(Resolver(())),
            )
            operations = sequence(table(load(destination).require("properties")).require("compose"))
            self.assertEqual(table(operations[0]).require("source"), "../template/properties.toml")
            self.assertEqual(
                source.load(destination, SourceGraph(portable=True)).value.properties, properties
            )
            self.assertFalse((destination.parent / "board.sources").exists())
            original.unlink()
            self.assertEqual(source.load(destination).value.properties, properties)
            shared.unlink()
            with self.assertRaises(PlainEDAError) as caught:
                source.load(destination)
            self.assertEqual(caught.exception.diagnostic.code, "SOURCE_NOT_FOUND")

    def test_board_property_file_and_ref_keep_distinct_ownership_after_relocation(self):
        context = Context(Resolver(()))
        for kind in ("file", "ref"):
            with self.subTest(kind=kind), temporary_directory() as root:
                original = root / "template/board.toml"
                properties = model.BoardProperties(
                    definitions=(model.PropertyDefinition("BOARD_NOTE", "STRING", ("symbols",)),)
                )
                shared = original.parent / "nearby.toml"
                external = root / "external/properties.toml"
                write(external, source.section_data("properties", properties))
                write(shared, Table((("file", "../external/properties.toml"),)))
                write(
                    original,
                    source.blank().with_field("properties", Table(((kind, "nearby.toml"),))),
                )
                destination = root / "copy/design.toml"
                registry().create(
                    "board", CreateRequest("Copy", output=destination, template=original), context
                )
                graph = SourceGraph(portable=True)
                value = source.load(destination, graph).value
                self.assertEqual(value.properties, properties)
                owned = graph.snapshot().owned_sources(destination)
                self.assertEqual(shared in owned, False)
                self.assertEqual(external in owned, False)
                self.assertEqual(
                    table(load(destination).require("properties")).require(kind),
                    "design.sources/nearby.toml" if kind == "file" else "../template/nearby.toml",
                )
                self.assertEqual(len(owned), 3 if kind == "file" else 1)
                original.unlink()
                if kind == "file":
                    shared.unlink()
                    external.unlink()
                self.assertEqual(source.load(destination).value.properties, properties)
                relocated = root / "relocated"
                shutil.copytree(root / "copy", relocated / "copy")
                if kind == "ref":
                    shutil.copytree(root / "template", relocated / "template")
                    shutil.copytree(root / "external", relocated / "external")
                shutil.rmtree(root / "copy")
                if kind == "ref":
                    shutil.rmtree(root / "template")
                    shutil.rmtree(root / "external")
                moved = relocated / "copy/design.toml"
                value = source.load(moved, SourceGraph(portable=True)).value
                self.assertEqual(value.properties, properties)
                rewritten = source.write_source(value, relocated / "writer/board.toml")
                restored = source.load(rewritten, SourceGraph(portable=True)).value
                self.assertEqual(restored.properties, properties)
                fixed = source.write_source(restored, relocated / "writer-next/board.toml")
                self.assertEqual(source.data(source.load(fixed).value), source.data(restored))
                self.assertEqual(rewritten.read_bytes(), fixed.read_bytes())
                copy = relocated / "again/board.toml"
                registry().create(
                    "board", CreateRequest("Again", output=copy, template=moved), context
                )
                self.assertEqual(
                    source.load(copy, SourceGraph(portable=True)).value.properties, properties
                )
                before = copy.read_bytes()
                with self.assertRaises(PlainEDAError):
                    registry().create(
                        "board", CreateRequest("Conflict", output=copy, template=moved), context
                    )
                self.assertEqual(copy.read_bytes(), before)
                if kind == "ref":
                    (relocated / "external/properties.toml").unlink()
                    with self.assertRaises(PlainEDAError) as caught:
                        source.load(copy)
                    self.assertEqual(caught.exception.diagnostic.code, "SOURCE_NOT_FOUND")

    def test_symbol_literal_properties_remain_opaque(self):
        with temporary_directory() as root:
            properties = Table((("file", "missing-owned.toml"), ("ref", "missing-shared.toml")))
            original = root / "original/symbol.toml"
            write(original, authoring.blank().with_field("properties", properties))
            destination = root / "copy/symbol.toml"
            registry().create(
                "symbol",
                CreateRequest("Copy", output=destination, template=original),
                Context(Resolver(())),
            )
            self.assertEqual(load_symbol(destination).value.properties, properties)
            self.assertEqual(table(load(destination).require("properties")), properties)
