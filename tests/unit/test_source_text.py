"""Clone edits preserve comments, layout and spelling across valid TOML string forms."""

import contextlib
import io
import unittest

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import loads
from plaineda.core.source_text import patch_strings
from tests.support import temporary_directory


class SourceTextTests(unittest.TestCase):
    def test_shared_locators_that_still_resolve_correctly_retain_their_spelling(self):
        import json

        with temporary_directory() as root:
            shared = root / "shared.toml"
            shared.write_text(
                'schema="plaineda/symbol-unit/1"\nid="main"\nviews=[{name="normal"}]\n',
                encoding="utf-8",
            )
            source = root / "symbol.toml"
            for index, locator in enumerate(("./shared.toml", shared.as_posix())):
                original = (
                    'schema="plaineda/symbol/1"\nid="old"\nname="Original"\n'
                    "units=[{ref=" + json.dumps(locator) + "}] # keep locator spelling\n"
                )
                source.write_bytes(original.encode("utf-8"))
                destination = root / f"copy-{index}.toml"
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    status = main(
                        [
                            "symbol",
                            "new",
                            "Copy",
                            "--id",
                            "copy",
                            "--template",
                            str(source),
                            "--output",
                            str(destination),
                        ]
                    )
                self.assertEqual(status, 0, output.getvalue())
                expected = original.replace('id="old"', 'id="copy"').replace(
                    'name="Original"', 'name="Copy"'
                )
                self.assertEqual(destination.read_bytes(), expected.encode("utf-8"))

    def test_changed_unicode_multiline_literal_and_missing_final_newline(self):
        original = 'name = """Ol\u00e1\nworld""" # keep\nid = \'old\''
        before = loads(original)
        after = before.with_field("name", "M\u00e1ximo").with_field("id", "new")
        self.assertEqual(
            patch_strings(original, before, after), 'name = "M\u00e1ximo" # keep\nid = "new"'
        )

    def test_clone_preserves_all_unedited_characters_including_crlf(self):
        original = "# header\r\nname   = 'Original' # name\r\nid = \"source\"\r\nx=3.000\r\n"
        before = loads(original)
        after = before.with_field("name", 'New "name"').with_field("id", "copy")
        result = patch_strings(original, before, after)
        self.assertEqual(
            result, original.replace("'Original'", '"New \\"name\\""').replace('"source"', '"copy"')
        )

    def test_quoted_and_dotted_keys_are_not_string_values(self):
        original = '"ref".value = "same"\n"name" = "same" # same\n["other"]\n"ref"="same"\n'
        before = loads(original)
        after = before.with_field("name", "Changed")
        self.assertEqual(
            patch_strings(original, before, after),
            original.replace('"name" = "same"', '"name" = "Changed"'),
        )

    def test_inline_tables_and_duplicate_values_have_distinct_positions(self):
        original = 'rows = [{ref="same", id="same"}, {ref="same"}] # untouched\n'
        before = loads(original)
        first, second = before.require("rows")
        after = before.with_field("rows", (first.with_field("ref", "../shared.toml"), second))
        self.assertEqual(
            patch_strings(original, before, after),
            original.replace('ref="same"', 'ref="../shared.toml"', 1),
        )

    def test_multiline_strings_comments_and_table_arrays_are_preserved(self):
        original = (
            '''# heading
name = """a \\"quoted\\" name
with # and [brackets]"""
notes = '''
            + "'''literal\n# with \"quotes\" and '''''"
            + """
[[units]]
file = 'old.toml' # keep
[[units]]
file = "stay.toml"
[units.properties]
name = "unrelated"
"""
        )
        before = loads(original)
        first, second = before.require("units")
        after = before.with_field("units", (first.with_field("file", "new.toml"), second))
        self.assertEqual(
            patch_strings(original, before, after), original.replace("'old.toml'", '"new.toml"')
        )

    def test_out_of_order_table_headers_stay_in_their_authored_positions(self):
        original = 'name="Old"\n[[a]]\nx=1\n[z]\nv="unchanged"\n[a.child]\ntext="keep"\n'
        before = loads(original)
        self.assertEqual(
            patch_strings(original, before, before.with_field("name", "New")),
            original.replace('"Old"', '"New"'),
        )

    def test_structural_and_non_string_mutations_refuse(self):
        original = 'id="source"\nflag=false\n'
        before = loads(original)
        for after in (
            before.with_field("extra", "field"),
            before.without("id"),
            before.with_field("flag", 0),
        ):
            with self.subTest(after=after), self.assertRaises(PlainEDAError) as error:
                patch_strings(original, before, after)
            self.assertEqual(error.exception.diagnostic.code, "CLONE_STRUCTURE_CHANGED")

    def test_actual_template_clone_preserves_authored_source_and_owned_child_bytes(self):
        with temporary_directory() as root:
            source = root / "original/symbol.toml"
            source.parent.mkdir()
            original = (
                '# Keep my note\r\nschema = "plaineda/symbol/1"\r\nid = "old"\r\n'
                'name   = "Old" # label\r\nunits=[{file="unit.toml"}]\r\n'
            )
            child = (
                '# Unit note\r\nschema="plaineda/symbol-unit/1"\r\n'
                'id="main"\r\nviews=[{name="normal"}]\r\n'
            )
            source.write_bytes(original.encode("utf-8"))
            (source.parent / "unit.toml").write_bytes(child.encode("utf-8"))
            target = root / "new.toml"
            with contextlib.redirect_stdout(io.StringIO()) as stream:
                status = main(
                    [
                        "symbol",
                        "new",
                        "New",
                        "--id",
                        "new",
                        "--template",
                        str(source),
                        "--output",
                        str(target),
                    ]
                )
            self.assertEqual(status, 0, stream.getvalue())
            expected = (
                original.replace('id = "old"', 'id = "new"')
                .replace('name   = "Old"', 'name   = "New"')
                .replace('"unit.toml"', '"new.sources/unit.toml"')
            )
            self.assertEqual(target.read_bytes(), expected.encode("utf-8"))
            self.assertEqual((root / "new.sources/unit.toml").read_bytes(), child.encode("utf-8"))
            self.assertEqual(source.read_bytes(), original.encode("utf-8"))
