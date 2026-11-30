"""Guard exact authoring data and ordered composition against silent changes."""

import sys
import tomllib
import unittest
from decimal import Decimal, localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.comparison import compare
from plaineda.core.composition import Composition, Edit, EditKind, Source, instructions, resolve
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    canonical_json,
    digest,
    dumps,
    equal,
    freeze,
    loads,
    read_json,
    table,
)
from plaineda.core.values import Units, decimal_text, number
from plaineda.native.allegro.skill import NativeHandle, Symbol, literal, one_handle, parse, string


def document(value):
    return table(freeze(value))


class ExactDataTests(unittest.TestCase):
    def test_schema_is_first_with_a_blank_line_in_authored_documents(self):
        authored = document({"name": "Example", "schema": "plaineda/example/1", "items": []})
        source = dumps(authored)
        self.assertTrue(source.startswith('schema = "plaineda/example/1"\n\n'))
        self.assertEqual(freeze(tomllib.loads(source)), authored)

    def test_legacy_nonfirst_schema_normalizes_without_changing_semantic_digest(self):
        legacy_source = (
            'name = "Legacy example"\n'
            'schema = "plaineda/example/1"\n'
            "revision = 4\n\n"
            "[settings]\naccuracy = 3\n"
        )
        self.assertLess(legacy_source.index("name ="), legacy_source.index("schema ="))
        legacy = loads(legacy_source)
        before_digest = digest(legacy)

        canonical_source = dumps(legacy)
        self.assertTrue(canonical_source.startswith('schema = "plaineda/example/1"\n\n'))
        reopened = loads(canonical_source)

        self.assertEqual(reopened, legacy)
        self.assertEqual(digest(reopened), before_digest)

    def test_schema_first_root_preserves_nested_arrays_of_tables(self):
        source = (
            'schema = "plaineda/example/1"\n\n'
            'name = "Nested example"\n\n'
            '[[items]]\nname = "parent"\n\n'
            '[[items.children]]\nname = "first child"\n\n'
            '[[items.children]]\nname = "second child"\n'
        )
        authored = loads(source)
        canonical_source = dumps(authored)
        reopened = loads(canonical_source)

        self.assertTrue(canonical_source.startswith('schema = "plaineda/example/1"\n\n'))
        self.assertEqual(reopened, authored)
        parsed = tomllib.loads(canonical_source)
        self.assertEqual(
            [child["name"] for child in parsed["items"][0]["children"]],
            ["first child", "second child"],
        )

    def test_numbers_do_not_depend_on_ambient_precision(self):
        with localcontext() as context:
            context.prec = 2
            value = number("1234567890.0000000123456789")
            self.assertEqual(decimal_text(value), "1234567890.0000000123456789")
            self.assertEqual(
                canonical_json(document({"x": value, "z": Decimal("-0.00")})),
                '{"x":1234567890.0000000123456789,"z":0}',
            )

    def test_nonexact_or_nonfinite_inputs_are_rejected(self):
        for value in (True, 0.1, float("inf"), "NaN", "Infinity", "1e101", "1e-101"):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                number(value)
        for accuracy in (True, 1.5, -1, 7):
            with self.subTest(accuracy=accuracy), self.assertRaises(PlainEDAError):
                Units("mm", accuracy)

    def test_toml_roundtrip_preserves_complex_keys_and_nested_entities(self):
        original = document(
            {
                "text": 'a "quote"\\path\n日本語',
                "empty": [],
                "rows": [
                    {
                        "id": "pin:a",
                        "display.value": Decimal("0.000000000000001"),
                        "format": {"mirrored": False, "layers": [{"name": "TOP"}]},
                    },
                    {"id": "pin:b", "zero": 0, "format": {"layers": []}},
                ],
                "nested": {"empty": {}, "array": [[1, 2], [3]]},
            }
        )
        decoded = freeze(tomllib.loads(dumps(original), parse_float=Decimal))
        self.assertTrue(equal(original, decoded))

    def test_json_rejects_duplicate_fields_nested_null_and_nonfinite(self):
        for source in ('{"a":1,"a":2}', '{"nested":{"a":1,"a":2}}', '{"a":null}', "[NaN]"):
            with self.subTest(source=source), self.assertRaises(PlainEDAError):
                read_json(source)
        value = read_json('{"a":0.1234567890123456789}')
        self.assertEqual(table(value).get("a"), Decimal("0.1234567890123456789"))

    def test_boolean_and_numeric_equality_remain_distinct_recursively(self):
        self.assertFalse(equal(document({"x": [True]}), document({"x": [1]})))
        self.assertTrue(equal(document({"x": [1]}), document({"x": [Decimal("1.0")]})))

    def test_skill_data_is_not_evaluated_and_return_shapes_are_explicit(self):
        text = 'quote " and \\ and\nnewline | separator'
        self.assertEqual(parse(string(text)), text)
        self.assertEqual(
            parse('(nil t "x" 0.1234567890123456789 dbid:AB12)'),
            (None, Symbol("t"), "x", Decimal("0.1234567890123456789"), NativeHandle("dbid:AB12")),
        )
        self.assertEqual(
            one_handle((NativeHandle("dbid:AB12"), None), pair=True), NativeHandle("dbid:AB12")
        )
        for value in (((NativeHandle("dbid:AB12"),), None), None, (None, None)):
            with self.assertRaises(PlainEDAError):
                one_handle(value, pair=True)
        with self.assertRaises(PlainEDAError):
            literal(NativeHandle("dbid:AB12"))
        for source in ('("unfinished)', "(1 2", "1 2", '(load "file") trailing'):
            with self.subTest(source=source), self.assertRaises(PlainEDAError):
                parse(source)


class ComparisonTests(unittest.TestCase):
    def test_literal_keys_are_distinct_from_table_fields_and_array_positions(self):
        before = document({"a.b": 1, "a": {"b": 2}, "pad[0]": 3, "pad": [4]})
        after = document({"a.b": 11, "a": {"b": 12}, "pad[0]": 13, "pad": [14]})
        changes = compare(before, after)
        self.assertEqual(
            [(change.path, change.before, change.after) for change in changes],
            [("a.b", 2, 12), ('"a.b"', 1, 11), ("pad[0]", 4, 14), ('"pad[0]"', 3, 13)],
        )
        self.assertEqual(len({change.path for change in changes}), 4)

    def test_literal_key_paths_use_canonical_writer_spelling(self):
        for key, spelling in (
            ("SIG", "SIG"),
            ("SIG.", '"SIG."'),
            (".SIG", '".SIG"'),
            ("", '""'),
            ('quote"key', '"quote\\"key"'),
            ("back\\slash", '"back\\\\slash"'),
        ):
            with self.subTest(key=key):
                before = document({key: 0})
                after = document({key: 1})
                self.assertEqual(dumps(before), f"{spelling} = 0\n")
                self.assertEqual(loads(dumps(before)), before)
                self.assertEqual(compare(before, after)[0].path, spelling)
                nested_before = document({"root": {key: {"value": 0}}})
                nested_after = document({"root": {key: {"value": 1}}})
                self.assertIn(f"[root.{spelling}]", dumps(nested_before))
                self.assertEqual(
                    compare(nested_before, nested_after)[0].path, f"root.{spelling}.value"
                )

    def test_nested_indices_prefix_equality_and_zero_deletion_are_preserved(self):
        before = document({"rows": [[{"x.y": 0}]], "same": Decimal("1.0")})
        after = document({"rows": [[{}]], "same": 1})
        for prefix in ("", "scope", ".scope."):
            with self.subTest(prefix=prefix):
                changes = compare(before, after, prefix)
                self.assertEqual(len(changes), 1)
                change = changes[0]
                self.assertEqual(change.path, (prefix + "." if prefix else "") + 'rows[0][0]."x.y"')
                self.assertEqual(
                    change.document(),
                    document(
                        {
                            "path": change.path,
                            "before": 0,
                            "before_present": True,
                            "after_present": False,
                        }
                    ),
                )
        self.assertEqual(compare((0,), (1,), ".scope.")[0].path, ".scope.[0]")
        self.assertEqual(compare(before, before, ".scope."), ())
        self.assertEqual(compare(True, 1)[0].path, "")


class CompositionTests(unittest.TestCase):
    def test_writer_keys_roundtrip_through_field_lookup(self):
        from plaineda.core.composition import field_path, lookup
        from plaineda.core.document import format_key

        keys = ("3V3", "-VEE", "-", "123", "", "VDD.3")
        authored = document({key: index for index, key in enumerate(keys)})
        for index, key in enumerate(keys):
            with self.subTest(key=key):
                self.assertEqual(lookup(authored, field_path(format_key(key))), index)

    def test_bare_keys_and_literal_dotted_keys_select_distinct_edit_targets(self):
        from plaineda.core.composition import field_path

        authored = document({"VDD.3": 1, "VDD": {"3": 2}, "3V3": 3, "-VEE": 4})
        for path, expected in (
            ("VDD.3", {"VDD.3": 1, "VDD": {"3": 9}, "3V3": 3, "-VEE": 4}),
            ('"VDD.3"', {"VDD.3": 9, "VDD": {"3": 2}, "3V3": 3, "-VEE": 4}),
        ):
            with self.subTest(path=path):
                result = resolve(
                    Composition((Edit(EditKind.SET, field_path(path), 9),)),
                    authored,
                    lambda _: authored,
                )
                self.assertEqual(result.document, document(expected))
        result = resolve(
            Composition((Source("rails", include=(field_path("3V3"), field_path("-VEE"))),)),
            document({}),
            lambda _: authored,
        )
        self.assertEqual(result.document, document({"3V3": 3, "-VEE": 4}))

    def test_numeric_fields_identity_selectors_and_structural_indices_are_distinct(self):
        from plaineda.core.composition import field_path, lookup

        authored = document(
            {"0": {"value": 10}, "rows": [{"id": "first", "value": 20}, {"id": "0", "value": 30}]}
        )
        for path, expected in (("0.value", 10), ("rows[0].value", 30), ("rows[index=0].value", 20)):
            with self.subTest(path=path):
                self.assertEqual(lookup(authored, field_path(path)), expected)
        for path, code in (
            ("", "INVALID_EDIT_PATH"),
            (".0", "INVALID_EDIT_PATH"),
            ("0.", "INVALID_EDIT_PATH"),
            ("0..value", "INVALID_EDIT_PATH"),
            ("rows[index=-1]", "INVALID_FIELD_SELECTOR"),
            ("rows[index=1.5]", "INVALID_FIELD_SELECTOR"),
            ("rows[index=zero]", "INVALID_FIELD_SELECTOR"),
        ):
            with self.subTest(path=path), self.assertRaises(PlainEDAError) as caught:
                field_path(path)
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_sources_and_edits_are_one_ordered_stream(self):
        zero = document({"display": {"color": 0}, "rows": []})
        source = document({"display": {"color": 4}, "rows": [{"id": "text:a", "width": 1}]})
        stream = Composition(
            (
                Source(""),
                Edit(EditKind.SET, ("display", "color"), 2),
                Source("company"),
                Edit(EditKind.SET, ("display", "color"), 7),
            )
        )
        result = resolve(stream, zero, lambda _: source)
        self.assertEqual(table(result.document.get("display")).get("color"), 7)
        self.assertEqual(result.document.get("rows"), source.get("rows"))
        self.assertEqual(result.origins[-1].source, "local")

    def test_blank_in_the_middle_resets_prior_content(self):
        zero = document({"value": 0})
        stream = Composition((Source("a"), Source(""), Edit(EditKind.SET, ("value",), False)))
        self.assertEqual(
            resolve(stream, zero, lambda _: document({"extra": 1})).document,
            document({"value": False}),
        )

    def test_entity_sources_merge_by_id_and_reject_duplicate_source_ids(self):
        zero = document({"pins": []})
        sources = {
            "a": document({"pins": [{"id": "pin:1", "x": 1, "y": 2}]}),
            "b": document({"pins": [{"id": "pin:1", "x": 0}, {"id": "pin:2", "x": 9}]}),
        }
        result = resolve(Composition((Source("a"), Source("b"))), zero, sources.__getitem__)
        self.assertEqual(
            result.document,
            document({"pins": [{"id": "pin:1", "x": 0, "y": 2}, {"id": "pin:2", "x": 9}]}),
        )
        duplicate = document({"pins": [{"id": "pin:1"}, {"id": "pin:1"}]})
        with self.assertRaises(PlainEDAError):
            resolve(Composition((Source("a"),)), zero, lambda _: duplicate)

    def test_filter_delete_default_and_false_do_not_conflate_absence(self):
        zero = document({"display": {"color": 0, "visible": True}})
        source = document({"display": {"color": 5, "visible": False}, "extra": 1})
        stream = Composition(
            (
                Source("a", include=(("display",),)),
                Edit(EditKind.DELETE, ("display", "color")),
                Edit(EditKind.DEFAULT, ("display", "color")),
            )
        )
        self.assertEqual(
            resolve(stream, zero, lambda _: source).document,
            document({"display": {"color": 0, "visible": False}}),
        )
        with self.assertRaises(PlainEDAError):
            Source("", include=(("display",),))

    def test_cycles_and_changing_dependencies_fail(self):
        with self.assertRaises(PlainEDAError):
            resolve(
                Composition((Source("a"),)), document({}), lambda _: Composition((Source("a"),))
            )
        counter = iter((1, 2))
        with self.assertRaises(PlainEDAError):
            resolve(
                Composition((Source("a"), Source("a"))),
                document({}),
                lambda _: document({"value": next(counter)}),
            )

    def test_composition_schema_preserves_interleaving(self):
        stream = instructions(
            document(
                {"compose": [{"source": ""}, {"set": {"x": 1}}, {"source": "a"}, {"set": {"x": 3}}]}
            )
        )
        self.assertEqual(
            resolve(stream, document({"x": 0}), lambda _: document({"x": 2})).document,
            document({"x": 3}),
        )

    def test_composition_natural_key_projection_and_exclude_preserve_identity(self):
        from plaineda.core.composition import field_path

        base = document(
            {"layers": [{"name": "TOP", "thickness": 1}, {"name": "BOTTOM", "thickness": 2}]}
        )
        change = document({"layers": [{"name": "TOP", "thickness": 3}]})
        updated = resolve(
            Composition(
                (
                    Source("base"),
                    Source("change", include=(field_path("layers[name=TOP].thickness"),)),
                )
            ),
            document({}),
            lambda key: base if key == "base" else change,
        ).document
        self.assertEqual(
            updated,
            document(
                {"layers": [{"name": "TOP", "thickness": 3}, {"name": "BOTTOM", "thickness": 2}]}
            ),
        )
        excluded = resolve(
            Composition((Source("base", exclude=(field_path("layers[name=TOP]"),)),)),
            document({}),
            lambda _: base,
        ).document
        self.assertEqual(excluded, document({"layers": [{"name": "BOTTOM", "thickness": 2}]}))

    def test_units_convert_handles_nonterminating_ratios_within_number_limit(self):
        mm = Units("mm", 4)
        mil = Units("mil", 4)
        in_ = Units("in", 6)
        um = Units("um", 3)
        for src in (mm, mil, in_, um):
            for dst in (mm, mil, in_, um):
                if src == dst:
                    continue
                for val in ("0.1", "1", "25.4"):
                    converted = src.convert(Decimal(val), dst)
                    self.assertIsInstance(converted, Decimal)


if __name__ == "__main__":
    unittest.main()
