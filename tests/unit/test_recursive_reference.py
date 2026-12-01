"""The exported reference is closed, deterministic, and usable without Python models."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import patch

from plaineda.application import Context, Registry, SourceType, registry
from plaineda.commands import reference as command
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, freeze, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_reference import Field, ReferenceRequest, source_tag
from plaineda.core.type_reference import TypeGraph, reference

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Recursive:
    children: tuple[Recursive, ...] = ()


class RecursiveReferenceTests(unittest.TestCase):
    def description(self, domain, section):
        return json.loads(
            canonical_json(registry().reference(domain, ReferenceRequest(schema=section)))
        )

    def test_every_public_descriptor_provides_reference_and_dispatch_has_no_domain_switch(self):
        for descriptor in registry().descriptors:
            self.assertIsNotNone(descriptor.reference, descriptor.id)
            for source in descriptor.sources:
                value = descriptor.reference(ReferenceRequest(schema=source.schema))
                self.assertEqual(source_tag(value), source.schema)
        fake = replace(
            registry().descriptors[0],
            id="new-domain",
            domain="new-domain",
            sources=(SourceType("test/new-domain/1"),),
            reference=lambda request: table(
                freeze({"schema": request.schema, "from_new_provider": True})
            ),
        )
        with patch.object(command, "registry", return_value=Registry((fake,))):
            import argparse

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(
                    command.run(
                        argparse.Namespace(domain="new-domain", schema="x", blank=None, json=True)
                    ),
                    0,
                )
        self.assertEqual(json.loads(output.getvalue()), {"schema": "x", "from_new_provider": True})
        import inspect

        body = inspect.getsource(command)
        for forbidden in ("footprint", "symbol", "schematic"):
            self.assertNotIn(forbidden, body)

    def test_all_named_records_resolve_and_export_is_deterministic(self):
        for domain, sections in (
            ("symbol", ("symbol", "unit", "collection")),
            ("schematic", ("schematic", "page")),
        ):
            for section in sections:
                exported = self.description(domain, section)
                self.assertEqual(exported["type_graph_format"], "plaineda/type-reference/1")
                types = exported["types"]

                def visit(value, types=types):
                    if isinstance(value, dict):
                        if "ref" in value and set(value) <= {"ref", "relationships"}:
                            self.assertIn(value["ref"], types)
                        for key, child in value.items():
                            if key != "default":
                                visit(child)
                    elif isinstance(value, list):
                        for child in value:
                            visit(child)

                visit(types)
                self.assertEqual(exported, self.description(domain, section))
                for name in (
                    "Graphic",
                    "GraphicGroup",
                    "Label",
                    "Image",
                    "Wire",
                    "Connection",
                    "BusEntry",
                ):
                    if name in types:
                        self.assertNotIn("id", {f["name"] for f in types[name]["fields"]})
                        self.assertEqual(types[name]["compatibility_ignored_fields"], ["id"])

    def test_defaults_keep_their_symbol_and_schematic_context(self):
        types = self.description("schematic", "schematic")["types"]

        def default(name):
            return next(
                field["default"]
                for field in types[name]["fields"]
                if field["name"] == "placed_primitive"
            )

        self.assertIs(default("SymbolDefaults"), False)
        self.assertIs(default("SchematicDefaults"), True)
        for section, expected in (
            ("artwork", "plaineda/footprint-artwork/1"),
            ("drawing", "plaineda/artwork/1"),
        ):
            value = registry().reference("footprint", ReferenceRequest(schema=section))
            self.assertEqual(source_tag(value), expected)

    def test_cycles_are_finite_and_missing_types_are_rejected(self):
        graph = TypeGraph((), {})
        graph.model(Recursive)
        graph.check()
        self.assertEqual(len(graph.records), 1)
        graph.record("Broken", (Field("missing", "table", True, structure=reference("Missing")),))
        with self.assertRaises(PlainEDAError) as raised:
            graph.check()
        self.assertEqual(raised.exception.diagnostic.code, "REFERENCE_TYPE_MISSING")

    def test_nested_source_projection_and_relationship_forms_are_explicit(self):
        exported = self.description("schematic", "schematic")
        types = exported["types"]

        def fields(name):
            return {row["name"]: row for row in types[name]["fields"]}

        self.assertEqual(
            fields("PhysicalMapping")["numbers"]["type"]["items"], {"ref": "PinNumber"}
        )
        self.assertEqual(fields("Instance")["pins"]["type"]["items"], {"ref": "PinOverride"})
        self.assertIn(
            "path",
            {types[name]["fields"][0]["type"].get("const") for name in ("Path", "LegacyPath")},
        )
        self.assertNotIn("content", fields("Asset"))
        self.assertEqual(fields("Asset")["media_type"]["type"]["const"], "image/bmp")
        page = fields("plaineda/schematic/1")["pages"]
        self.assertEqual(page["relationships"], ["inline", "file", "ref", "compose"])
        symbol = fields("plaineda/schematic/1")["symbols"]
        self.assertEqual(symbol["relationships"], ["inline", "file", "ref"])

    def test_analysis_family_reference_projects_each_branch_and_transitive_types(self):
        exported = self.description("analysis", "plaineda/analysis/1")
        self.assertEqual(exported["format"], "plaineda/source-reference/1")
        self.assertEqual(exported["schema"], "plaineda/analysis/1")
        self.assertEqual({field["name"] for field in exported["fields"]}, {"schema", "kind"})
        family = exported["types"]["plaineda/analysis/1"]
        self.assertEqual(
            [variant["ref"] for variant in family["variants"]],
            [
                "board-dc-drop",
                "board-network",
                "circuit-transient",
                "em-lumped-ports",
                "thermal-power-map",
            ],
        )
        types = exported["types"]
        for variant in family["variants"]:
            self.assertIn(variant["ref"], types)
            fields = {field["name"]: field for field in types[variant["ref"]]["fields"]}
            self.assertEqual(fields["kind"]["type"]["const"], variant["ref"])
        for definition in types.values():
            if definition.get("kind") == "record":
                self.assertTrue(all("type" in field for field in definition["fields"]))
        self.assertIn("PinCurrent", types)
        self.assertIn("PortSurface", types)
        self.assertEqual(types["CurrentSink"]["fields"][2]["type"]["kind"], "union")

        def visit(value):
            if isinstance(value, dict):
                if set(value) <= {"ref", "relationships"} and "ref" in value:
                    self.assertIn(value["ref"], types)
                for key, child in value.items():
                    if key != "default":
                        visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)

        visit(types)

    def test_em_geometry_relationship_preserves_its_structural_reference(self):
        direct = self.description("analysis", "em-lumped-ports")
        family = self.description("analysis", "plaineda/analysis/1")
        for fields in (
            direct["fields"],
            direct["types"]["em-lumped-ports"]["fields"],
            family["types"]["em-lumped-ports"]["fields"],
        ):
            with self.subTest(fields=fields):
                geometry = next(field for field in fields if field["name"] == "geometry")
                self.assertEqual(geometry["relationships"], ["ref"])
                self.assertTrue(geometry["required"])
                self.assertEqual(geometry["type"], {"ref": "PortGeometryRef"})
        for exported in (direct, family):
            locator = exported["types"]["PortGeometryRef"]
            self.assertEqual(locator["kind"], "record")
            self.assertEqual(len(locator["fields"]), 1)
            ref = locator["fields"][0]
            self.assertEqual(ref["name"], "ref")
            self.assertTrue(ref["required"])
            self.assertEqual(ref["relationships"], ["ref"])
            self.assertEqual(ref["type"], {"kind": "string"})

    def test_dc_design_locator_and_conditional_scalar_contacts_are_at_their_owners(self):
        for section in ("plaineda/analysis/1", "board-dc-drop"):
            exported = self.description("analysis", section)
            types = exported["types"]
            self.assertIn(
                "exactly one design locator, board or project", types["board-dc-drop"]["validation"]
            )
            fields = {field["name"]: field for field in types["board-dc-drop"]["fields"]}
            self.assertFalse(fields["board"]["required"])
            self.assertFalse(fields["project"]["required"])
            for field in types["CurrentSink"]["fields"]:
                if field["name"] not in {"positive", "negative"}:
                    continue
                scalars = [v for v in field["type"]["variants"] if v.get("kind") == "string"]
                self.assertEqual(
                    [v["format"] for v in scalars], ["component.physical-pin", "Symbol-pin-id"]
                )
                self.assertIn("Without sink.occurrence", scalars[0]["validation"])
                self.assertIn("With sink.occurrence", scalars[1]["validation"])
            for field in types["VoltageSource"]["fields"][:2]:
                self.assertEqual(field["type"]["format"], "component.physical-pin")
        self.assertIn("exactly one design locator, board or project", exported["reference"])

    def test_analysis_family_examples_match_one_branch_and_nearby_edits_match_none(self):
        from plaineda.core.document import load

        examples = (
            ROOT / "docs/examples/analysis/rc/transient.toml",
            ROOT / "docs/examples/analysis/specified-pin-current/study.toml",
            ROOT / "docs/examples/analysis/thermal-power-map/study.toml",
            ROOT / "tests/fixtures/analysis/board/studies/channel.toml",
            ROOT / "tests/fixtures/analysis/em-ports/study.toml",
        )
        exported = self.description("analysis", "plaineda/analysis/1")
        types = exported["types"]
        branches = tuple(
            types[name]
            for name in (
                "board-dc-drop",
                "board-network",
                "circuit-transient",
                "em-lumped-ports",
                "thermal-power-map",
            )
        )

        def matching(document):
            value = json.loads(canonical_json(document))
            result = []
            for branch in branches:
                fields = {field["name"]: field for field in branch["fields"]}
                if not set(value) <= set(fields):
                    continue
                if not {field["name"] for field in fields.values() if field["required"]} <= set(
                    value
                ):
                    continue
                kind = fields["kind"]["type"].get("const")
                if value.get("kind") != kind:
                    continue
                result.append(kind)
            return result

        for path in examples:
            with self.subTest(source=path.relative_to(ROOT)):
                loaded = registry().load(path, Context(EMPTY_RESOLVER), portable=True)
                self.assertEqual(matching(loaded.document), [str(loaded.document.require("kind"))])

        network = load(examples[3])
        self.assertEqual(matching(network), ["board-network"])
        self.assertEqual(matching(network.without("sweep")), [])
        self.assertEqual(matching(network.with_field("kind", "circuit-transient")), [])

        direct = self.description("analysis", "board-network")
        family_branch = types["board-network"]
        self.assertEqual(
            {field["name"] for field in direct["fields"]},
            {field["name"] for field in family_branch["fields"]},
        )
        self.assertEqual(
            {field["name"] for field in direct["fields"] if field["required"]},
            {field["name"] for field in family_branch["fields"] if field["required"]},
        )

    def test_blanks_and_resolved_official_examples_conform_to_the_exported_structure(self):
        application = registry()
        for domain, section in (
            ("symbol", "symbol"),
            ("symbol", "unit"),
            ("schematic", "schematic"),
            ("schematic", "page"),
        ):
            exported = self.description(domain, section)
            value = application.reference(domain, ReferenceRequest(blank=section))
            self.conforms(
                json.loads(canonical_json(value)), {"ref": exported["schema"]}, exported["types"]
            )
        checked_domains = set()
        from plaineda.core.document import load

        for path in sorted((ROOT / "docs/examples").rglob("*.toml")):
            if any(part.endswith(".sources") for part in path.parts):
                continue  # Already checked in its containing source closure.
            document = load(path)
            schema = document.get("schema")
            domain = (
                "symbol"
                if schema
                in {"plaineda/symbol/1", "plaineda/symbol-unit/1", "plaineda/collection/1"}
                else "schematic"
                if schema in {"plaineda/schematic/1", "plaineda/schematic-page/1"}
                else ""
            )
            if not domain:
                continue
            with self.subTest(source=path.relative_to(ROOT)):
                exported = self.description(domain, domain)
                resolved = application.load(path, Context(EMPTY_RESOLVER))
                self.conforms(
                    json.loads(canonical_json(resolved.document)),
                    {"ref": schema},
                    exported["types"],
                )
                checked_domains.add(domain)
        self.assertEqual(checked_domains, {"symbol", "schematic"})

    def conforms(self, value, shape, types):
        if "ref" in shape:
            return self.conforms(value, types[shape["ref"]], types)
        kind = shape["kind"]
        if kind == "union":
            for variant in shape["variants"]:
                try:
                    self.conforms(value, variant, types)
                    return
                except AssertionError:
                    pass
            self.fail(f"No structural variant accepts {value!r}")
        if kind == "record":
            self.assertIsInstance(value, dict)
            fields = {field["name"]: field for field in shape["fields"]}
            if shape.get("additional_keys"):
                for child in value.values():
                    self.conforms(child, shape["values"], types)
                return
            self.assertLessEqual(set(value), set(fields), shape.get("name"))
            self.assertLessEqual(
                {f["name"] for f in fields.values() if f["required"]}, set(value), shape.get("name")
            )
            for name, child in value.items():
                self.conforms(child, fields[name]["type"], types)
        elif kind == "map":
            self.assertIsInstance(value, dict)
            for child in value.values():
                self.conforms(child, shape["values"], types)
        elif kind in {"array", "point", "tuple"}:
            self.assertIsInstance(value, list)
            if "length" in shape:
                self.assertEqual(len(value), shape["length"])
            if "lengths" in shape:
                self.assertIn(len(value), shape["lengths"])
            if kind == "tuple":
                self.assertEqual(len(value), len(shape["items"]))
                for child, selected in zip(value, shape["items"], strict=True):
                    self.conforms(child, selected, types)
            else:
                for child in value:
                    self.conforms(child, shape.get("items", {"kind": "decimal"}), types)
        elif kind == "string":
            self.assertIsInstance(value, str)
        elif kind == "boolean":
            self.assertIs(type(value), bool)
        elif kind == "integer":
            self.assertIs(type(value), int)
        elif kind == "decimal":
            self.assertIn(type(value), (int, float))
        else:
            self.fail(f"Unknown structural kind: {kind}")
        if "const" in shape:
            self.assertEqual(value, shape["const"])
        if "choices" in shape:
            self.assertIn(value, shape["choices"])
