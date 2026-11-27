"""Quoted path fields retain literal ownership through edits and source relocation."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout

from plaineda.cli import main
from plaineda.core.composition import (
    Composition,
    Edit,
    EditKind,
    Source,
    apply,
    field_path,
    instructions,
    lookup,
    resolve,
)
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, loads, table
from plaineda.core.provenance import composed, explain
from plaineda.core.source_clone import clone
from plaineda.core.source_graph import SourceGraph, source
from plaineda.symbol.authoring import blank, blank_unit
from plaineda.symbol.engine import load, write_source
from tests.support import temporary_directory


def document(value):
    return table(freeze(value))


def invoke(*arguments):
    with redirect_stdout(io.StringIO()) as output:
        status = main([*arguments, "--json"])
    return status, json.loads(output.getvalue())


class QuotedFieldPathsTests(unittest.TestCase):
    def test_literal_fields_and_nested_fields_have_independent_oracles(self):
        source = document(
            {
                "properties": {
                    "Vendor.Name": "literal",
                    "Vendor": {"Name": "nested"},
                    "Part Number": "P1",
                    "Value[1]": "bracketed",
                    "Value": [{"id": "1", "value": "selected"}],
                }
            }
        )
        for path, expected in (
            ('properties."Vendor.Name"', "literal"),
            ("properties.Vendor.Name", "nested"),
            ('properties."Part Number"', "P1"),
            ('properties."Value[1]"', "bracketed"),
            ("properties.Value[1].value", "selected"),
        ):
            with self.subTest(path=path):
                parsed = field_path(path)
                self.assertEqual(lookup(source, parsed), expected)
                self.assertEqual(lookup(source, field_path(".".join(parsed))), expected)
        self.assertEqual(lookup(source, ("properties", '"Value[1]"')), "bracketed")
        self.assertEqual(lookup(source, ("properties", "Vendor", "Name")), "nested")

    def test_toml_basic_string_escapes_are_decoded_once(self):
        for encoded, literal in (
            (r'"quote\"and\\slash"', 'quote"and\\slash'),
            (r'"Vendor\u002eName"', "Vendor.Name"),
            (r'"\U0001F680"', "\U0001f680"),
            (r'"\b\t\n\f\r"', "\b\t\n\f\r"),
            (r'"Value\u005b1\u005d"', "Value[1]"),
            ('""', ""),
        ):
            with self.subTest(encoded=encoded):
                source = document({"properties": {literal: "literal value"}})
                path = field_path("properties." + encoded)
                self.assertEqual(lookup(source, path), "literal value")
                changed = apply(source, Edit(EditKind.SET, path, "changed"), Table())
                self.assertEqual(changed, document({"properties": {literal: "changed"}}))

    def test_identity_and_native_key_selectors_decode_quoted_punctuation(self):
        identity = 'a.b[c]="d"\\e'
        source = document({"rows": [{"id": identity, "name": identity, "value": 7}]})
        for path in (
            r'rows["a.b[c]=\"d\"\\e"].value',
            r'rows[id="a.b[c]=\"d\"\\e"].value',
            r'rows[name="a.b[c]=\"d\"\\e"].value',
            "rows[index=0].value",
        ):
            with self.subTest(path=path):
                self.assertEqual(lookup(source, field_path(path)), 7)
                if "index=" not in path:
                    changed = apply(source, Edit(EditKind.SET, field_path(path), 8), Table())
                    self.assertEqual(
                        changed,
                        document({"rows": [{"id": identity, "name": identity, "value": 8}]}),
                    )
        created = apply(
            document({"rows": []}),
            Edit(
                EditKind.SET,
                field_path(r'rows["a.b[c]=\"d\"\\e"]'),
                table(source.require("rows")[0]),
            ),
            Table(),
        )
        self.assertEqual(created, source)
        stream = Composition((Edit(EditKind.SET, field_path(r'rows["a.b[c]=\"d\"\\e"].value'), 8),))
        resolved = resolve(stream, source, lambda _: Table())
        with temporary_directory() as root:
            origins = composed(
                resolved.origins,
                field_path(r'rows[id="a.b[c]=\"d\"\\e"].value'),
                root / "source.toml",
                stream,
            )
            self.assertEqual(origins[-1].category, "compose-edit")

    def test_malformed_paths_are_diagnosed_at_input(self):
        for path in (
            "",
            ".x",
            "x.",
            "x..y",
            'x."unterminated',
            r'x."bad\q"',
            r'x."bad\uD800"',
            r'x."bad\U00110000"',
            'x."a"suffix',
            'x."a""b"',
            'x."a\nb"',
            "x[",
            "x]",
            "x[]",
            "x[a][b]",
            "x[a[b]]",
            'x[name="a"junk]',
            'x[name="a]',
            "x[=a]",
            "x[name=]",
            r'x[name="bad\q"]',
            "x[index=-1]",
            "x[index=one]",
            'x["a"]junk',
        ):
            with self.subTest(path=path), self.assertRaises(PlainEDAError) as caught:
                field_path(path)
            self.assertIn(
                caught.exception.diagnostic.code, {"INVALID_EDIT_PATH", "INVALID_FIELD_SELECTOR"}
            )
            self.assertTrue(caught.exception.diagnostic.location or not path)

    def test_default_delete_set_and_missing_targets_keep_their_contracts(self):
        source = document({"properties": {"Value[1]": 5, "Value": [{"id": "1", "value": 9}]}})
        path = field_path('properties."Value[1]"')
        blank_value = document({"properties": {"Value[1]": 0}})
        self.assertEqual(lookup(apply(source, Edit(EditKind.DEFAULT, path), blank_value), path), 0)
        deleted = apply(source, Edit(EditKind.DELETE, path), Table())
        self.assertEqual(deleted, document({"properties": {"Value": [{"id": "1", "value": 9}]}}))
        with self.assertRaises(PlainEDAError) as caught:
            apply(deleted, Edit(EditKind.DELETE, path), Table())
        self.assertEqual(caught.exception.diagnostic.code, "EDIT_TARGET_NOT_FOUND")
        self.assertEqual(apply(deleted, Edit(EditKind.SET, path, 5), Table()), source)
        for kind in EditKind:
            with self.subTest(kind=kind), self.assertRaises(PlainEDAError):
                apply(
                    source,
                    Edit(
                        kind,
                        field_path('properties.Value[name="missing.[1]"].value'),
                        3 if kind is EditKind.SET else None,
                    ),
                    Table(),
                )
        self.assertIsNone(lookup(source, field_path('properties."missing.[1]"')))

    def test_composition_filters_and_reemission_preserve_literal_keys(self):
        base = document(
            {
                "properties": {
                    "Vendor.Name": "literal",
                    "Vendor": {"Name": "nested"},
                    "Value[1]": "bracketed",
                }
            }
        )
        authored = document(
            {
                "compose": [
                    {
                        "source": "base",
                        "include": ['properties."Vendor.Name"', 'properties."Value[1]"'],
                    },
                    {"set": {'properties."Value[1]"': "edited"}},
                ]
            }
        )
        for stream in (authored, loads(dumps(authored))):
            resolved = resolve(instructions(stream), Table(), lambda _: base)
            self.assertEqual(
                resolved.document,
                document({"properties": {"Vendor.Name": "literal", "Value[1]": "edited"}}),
            )
            self.assertEqual(resolved.origins[-1].path, ("properties", '"Value[1]"'))
        excluded = resolve(
            Composition((Source("base", exclude=(field_path('properties."Vendor.Name"'),)),)),
            Table(),
            lambda _: base,
        )
        self.assertEqual(
            excluded.document,
            document({"properties": {"Vendor": {"Name": "nested"}, "Value[1]": "bracketed"}}),
        )
        with self.assertRaises(PlainEDAError) as caught:
            resolve(
                Composition((Source("base", include=(field_path('properties."missing"'),)),)),
                Table(),
                lambda _: base,
            )
        self.assertEqual(caught.exception.diagnostic.code, "FILTER_TARGET_NOT_FOUND")

    def test_public_unit_composition_edit_why_and_relocated_clone_fixed_point(self):
        with temporary_directory() as root:
            original = root / "original"
            original.mkdir()
            properties = document(
                {"Part Number": "P1", "Vendor.Name": "before", "Value[1]": "literal"}
            )
            unit = blank_unit().with_field(
                "views", (document({"name": "normal", "properties": properties}),)
            )
            composition = document(
                {
                    "blank": unit,
                    "compose": [
                        {
                            "set": {
                                'views[name="normal"].properties."Vendor.Name"': "after",
                                'views[name=normal].properties."Value[1]"': "edited",
                            }
                        }
                    ],
                }
            )
            (original / "unit.toml").write_text(dumps(composition), encoding="utf-8")
            selected = original / "symbol.toml"
            selected.write_text(
                dumps(blank().with_field("units", (document({"file": "unit.toml"}),))),
                encoding="utf-8",
            )
            status, result = invoke("validate", str(selected))
            self.assertEqual(status, 0, result)
            path = 'units[main].views[name=normal].properties."Vendor.Name"'
            status, result = invoke("why", str(selected), path)
            self.assertEqual(status, 0, result)
            self.assertEqual(result["value"], "after")
            self.assertTrue(any(row["category"] == "compose-edit" for row in result["origins"]))
            status, result = invoke(
                "why", str(selected), 'units[main].views[name=normal].properties."missing"'
            )
            self.assertEqual(status, 1)
            self.assertEqual(result["error"], "FIELD_NOT_FOUND")
            graph = SourceGraph()
            before = load(selected, graph).value
            destination = root / "relocated/deep/copy.toml"
            clone(graph, selected, destination, identity="copy", name="Copy").write(
                destination.parent
            )
            shutil.rmtree(original)
            after = load(destination).value
            self.assertEqual(after.units, before.units)
            self.assertEqual(
                after.units[0].views[0].properties,
                document({"Part Number": "P1", "Vendor.Name": "after", "Value[1]": "edited"}),
            )
            status, result = invoke("why", str(destination), path)
            self.assertEqual(status, 0, result)
            self.assertEqual(result["value"], "after")
            first, second = root / "one/symbol.toml", root / "two/symbol.toml"
            write_source(after, first)
            write_source(load(first).value, second)
            self.assertEqual(load(second).value, after)
            trees = [
                {
                    p.relative_to(folder).as_posix(): p.read_bytes()
                    for p in folder.rglob("*")
                    if p.is_file()
                }
                for folder in (first.parent, second.parent)
            ]
            self.assertEqual(*trees)

    def test_provenance_compares_decoded_fields_and_never_splits_literal_brackets(self):
        with temporary_directory() as root:
            selected = root / "composed.toml"
            selected.write_text(
                dumps(
                    document(
                        {
                            "blank": {"properties": {"Value[1]": "base"}},
                            "compose": [{"set": {r'properties."Value\u005b1\u005d"': "edited"}}],
                        }
                    )
                ),
                encoding="utf-8",
            )
            graph = SourceGraph()
            graph.resolve_table(selected)
            origins = explain(
                graph, graph.document(selected), field_path('properties."Value[1]"'), selected
            )
            self.assertEqual(origins[-1].category, "compose-edit")
            self.assertEqual(
                origins[-1].document().get("field"), r'properties."Value\u005b1\u005d"'
            )

    def test_projected_quoted_identity_retains_source_and_default_field_owner(self):
        with temporary_directory() as root:
            provider = root / "provider.toml"
            provider.write_text(
                dumps(document({"rows": [{"id": 'a.[1]"\\', "Value[1]": "source"}]})),
                encoding="utf-8",
            )
            selected = root / "selected.toml"
            selected.write_text(
                dumps(
                    document(
                        {
                            "compose": [
                                {
                                    "source": "provider.toml",
                                    "include": [r'rows["a.[1]\"\\"]."Value[1]"'],
                                }
                            ]
                        }
                    )
                ),
                encoding="utf-8",
            )
            graph = SourceGraph()
            resolved = graph.resolve_table(selected)
            row = table(resolved.require("rows")[0])
            self.assertEqual(row, document({"id": 'a.[1]"\\', "Value[1]": "source"}))
            self.assertEqual(graph.field_owner(row, "Value[1]", selected), provider)
            defaults = root / "defaults.toml"
            defaults.write_text(
                dumps(document({"properties": {"Value[1]": "default"}})), encoding="utf-8"
            )
            blank_value = graph.resolve_table(defaults)
            composed = graph.compose(
                Composition(
                    (
                        Edit(EditKind.SET, field_path('properties."Value[1]"'), "override"),
                        Edit(EditKind.DEFAULT, field_path('properties."Value[1]"')),
                    )
                ),
                blank_value,
                lambda _: Table(),
                owner=selected,
            )
            properties = table(composed.document.require("properties"))
            self.assertEqual(properties, document({"Value[1]": "default"}))
            self.assertEqual(graph.field_owner(properties, "Value[1]", selected), defaults)

    def test_clone_does_not_reclassify_a_quoted_literal_field_payload(self):
        with temporary_directory() as root:
            selected = root / "original.toml"
            literal = document({"ref": "literal.[1]", "file": "not-a-source.toml"})
            child = document(
                {
                    "blank": {"properties": {}},
                    "compose": [{"set": {'"properties"."Value[1]"': literal}}],
                }
            )
            selected.write_text(
                dumps(
                    document(
                        {
                            "schema": "test/artifact/1",
                            "id": "original",
                            "name": "Original",
                            "child": child,
                        }
                    )
                ),
                encoding="utf-8",
            )
            graph = SourceGraph()
            graph.resolve_table(selected)
            resolved = graph.resolve_table(source(child), owner=selected)
            self.assertEqual(lookup(resolved, field_path('properties."Value[1]"')), literal)
            destination = root / "copy/renamed.toml"
            clone(graph, selected, destination, identity="copy", name="Copy").write(
                destination.parent
            )
            self.assertEqual(table(loads(destination.read_text()).require("child")), child)
