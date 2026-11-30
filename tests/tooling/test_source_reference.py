"""Generated references describe loadable examples at their declared source owners."""

import shutil
import sys
import tempfile
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

from generate_reference import rendered_outputs, schema_reference

from plaineda.application import Registry, SourceType, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.source_reference import ReferenceRequest
from plaineda.footprint.package import read
from plaineda.footprint.schema import validate
from plaineda.symbol.contracts import CONTRACTS, SYMBOL


class SourceReferenceGenerationTests(unittest.TestCase):
    def test_unknown_public_schema_fails_reference_generation(self):
        fake = replace(registry().descriptors[0], sources=(SourceType("test/no-structure/1"),))
        with (
            patch("plaineda.application.registry", return_value=Registry((fake,))),
            self.assertRaisesRegex(ValueError, "Missing machine source structure"),
        ):
            schema_reference()

    def test_blank_fields_missing_from_contract_fail_generation(self):
        broken = replace(
            SYMBOL, fields=tuple(field for field in SYMBOL.fields if field.name != "name")
        )
        contracts = tuple(broken if contract is SYMBOL else contract for contract in CONTRACTS)
        with (
            patch("plaineda.symbol.contracts.CONTRACTS", contracts),
            self.assertRaises(PlainEDAError) as error,
        ):
            schema_reference()
        self.assertEqual(error.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")


class FootprintFieldExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = rendered_outputs()
        cls.expanded = cls.pages["full-footprint.adoc"]

    def package_copy(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "r0402"
        shutil.copytree(ROOT / "tests/fixtures/board-real-footprints/r0402", root)
        return root

    def example_section(self, field):
        return self.expanded.split(f"== {field}\n", 1)[1].split("\n== ", 1)[0]

    def assignment(self, field):
        snippet = self.example_section(field).split("----\n", 1)[1].split("\n----", 1)[0]
        return tomllib.loads(snippet)

    def apply_examples(self, path, fields):
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        for field in fields:
            document.update(self.assignment(field))
        path.write_text(dumps(table(freeze(document))), encoding="utf-8")

    def assert_schema_failure(self, root, field):
        with self.assertRaises(PlainEDAError) as raised:
            read(root)
        diagnostic = raised.exception.diagnostic
        self.assertEqual(diagnostic.code, "SCHEMA_VIOLATION")
        self.assertIn(field, diagnostic.location)

    def test_generated_pages_match_the_catalog(self):
        for name in ("fields.adoc", "full-footprint.adoc"):
            with self.subTest(page=name):
                path = ROOT / "docs/modules/ROOT/pages/reference" / name
                self.assertEqual(path.read_text(encoding="utf-8"), self.pages[name])

    def test_manifest_and_design_assignments_load_at_their_declared_owners(self):
        root = self.package_copy()
        manifest = root / "footprint.toml"
        design = root / "footprint.sources/design.toml"
        self.apply_examples(
            manifest, ("artifact.id", "artifact.name", "artifact.schema", "artifact.requires")
        )
        self.apply_examples(
            design, ("design.units", "design.accuracy", "design.extents", "design.design_type")
        )
        package = read(root)
        self.assertEqual(package.id.value, "example:package")
        self.assertEqual(package.name, "Package")
        self.assertEqual(package.manifest.require("schema"), "plaineda/footprint/1")
        self.assertEqual(
            table(package.manifest.require("requires")).require("allegro_profile"), "25.1-2025-s010"
        )
        settings = package.section("design")
        self.assertEqual(settings.require("units"), "mm")
        self.assertEqual(settings.require("accuracy"), 4)
        self.assertEqual(settings.require("design_type"), "PACKAGE")
        self.assertEqual(
            table(settings.require("extents")),
            table(freeze({"min_x": -10, "min_y": -9, "max_x": 10, "max_y": 12})),
        )
        source = design.read_text(encoding="utf-8")
        self.assertEqual(source.count("units ="), 1)
        self.assertNotIn("\nunit =", source)
        self.assertEqual(manifest.read_text(encoding="utf-8").count("[requires]"), 1)
        self.assertNotIn("== design.unit\n", self.expanded)
        self.assertIn("legacy unit", self.example_section("design.units"))

    def test_scalar_requires_and_array_extents_are_refused_at_the_field(self):
        for filename, key, invalid in (
            ("footprint.toml", "requires", "25.1-2025-s010"),
            ("footprint.sources/design.toml", "extents", [-10, -9, 10, 12]),
        ):
            with self.subTest(field=key):
                root = self.package_copy()
                path = root / filename
                document = tomllib.loads(path.read_text(encoding="utf-8"))
                document[key] = invalid
                path.write_text(dumps(table(freeze(document))), encoding="utf-8")
                self.assert_schema_failure(root, key)

    def test_legacy_only_design_unit_still_loads(self):
        root = self.package_copy()
        path = root / "footprint.sources/design.toml"
        source = path.read_text(encoding="utf-8").replace('units = "mm"', 'unit = "mm"')
        path.write_text(source, encoding="utf-8")
        self.assertEqual(read(root).section("design").require("units"), "mm")
        path.write_text(
            source.replace('unit = "mm"', 'unit = "mm"\nunits = "mm"'), encoding="utf-8"
        )
        with self.assertRaises(PlainEDAError) as raised:
            read(root)
        self.assertEqual(raised.exception.diagnostic.code, "DUPLICATE_DESIGN_UNITS")

    def test_displayed_design_types_match_the_public_schema(self):
        snippet = (
            self.example_section("design.design_type").split("----\n", 1)[1].split("\n----", 1)[0]
        )
        displayed = [
            tomllib.loads(line.removeprefix("# "))["design_type"] for line in snippet.splitlines()
        ]
        schema = registry().reference("footprint", ReferenceRequest(schema="design"))
        choices = table(table(schema.require("properties")).require("design_type")).require("enum")
        self.assertEqual(tuple(displayed), choices)
        self.assertEqual(set(displayed), {"PACKAGE", "SHAPE", "FLASH", "MECHANICAL", "FORMAT"})
        self.assertIn("selected runtime profile", self.example_section("design.design_type"))

    def test_artwork_row_examples_resolve_a_named_shape_master(self):
        root = self.package_copy()
        leaf = root / "footprint.sources/artwork/layers/package_geometry/place_bound_top.toml"
        master = root / "footprint.sources/artwork/master.toml"
        master.write_text(
            leaf.read_text(encoding="utf-8").replace(
                "PACKAGE GEOMETRY/PLACE_BOUND_TOP", "ETCH/TOP"
            ),
            encoding="utf-8",
        )
        path = root / "footprint.sources/artwork.toml"
        row = {
            "file": "artwork/master.toml",
            **self.assignment("artwork.role"),
            **self.assignment("artwork.name"),
        }
        path.write_text(
            dumps(table(freeze({"schema": "plaineda/footprint-artwork/1", "documents": [row]}))),
            encoding="utf-8",
        )
        package = read(root)
        self.assertEqual(len(package.masters), 1)
        selected = package.masters[0]
        self.assertEqual((selected.kind, selected.name), ("SHAPE", "PAD_OUTLINE"))
        self.assertEqual(selected.source_key, "padmasters[name=PAD_OUTLINE,role=SHAPE]")
        self.assertEqual(selected.artwork.entities[0].layer, "ETCH/TOP")
        for name in ("fields.adoc", "full-footprint.adoc"):
            self.assertIn("footprint.sources/artwork.toml documents row", self.pages[name])
            self.assertIn("plaineda/footprint-artwork/1", self.pages[name])
            self.assertNotIn("artwork.master_name", self.pages[name])
            self.assertNotIn("identity remains the document ID", self.pages[name])
        row["master_name"] = row.pop("name")
        invalid = table(freeze({"schema": "plaineda/footprint-artwork/1", "documents": [row]}))
        path.write_text(dumps(invalid), encoding="utf-8")
        with self.assertRaises(PlainEDAError) as raised:
            validate(invalid, str(path))
        self.assertEqual(raised.exception.diagnostic.code, "SCHEMA_VIOLATION")
        self.assertIn("documents[0].master_name", raised.exception.diagnostic.location)
        with self.assertRaises(PlainEDAError) as raised:
            read(root)
        self.assertEqual(raised.exception.diagnostic.code, "MISSING_FIELD")

    def test_artwork_relationship_keys_are_refused_on_the_manifest(self):
        root = self.package_copy()
        self.apply_examples(root / "footprint.toml", ("artwork.role", "artwork.name"))
        self.assert_schema_failure(root, "role")
