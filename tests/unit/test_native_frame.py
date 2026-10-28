"""Large inventories remain complete, bounded data across arbitrary read splits."""

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.skill import parse, parse_frame


class SplitStream(io.StringIO):
    def __init__(self, text, size):
        super().__init__(text)
        self.size = size

    def read(self, size=-1):
        return super().read(min(size, self.size))


class NativeFrameTests(unittest.TestCase):
    def test_each_token_and_escape_survives_every_read_boundary(self):
        expression = r"""("header" ("object" "quoted \" ( ) \\ path" nil)
 ("number" -17 1.25e-4 t) "two
lines" dbid:00AB ("empty" ()) )"""
        expected = parse(expression)
        for size in (1, 2, 3, 7, 31, 65_536):
            with self.subTest(size=size):
                self.assertEqual(tuple(parse_frame(SplitStream(expression, size))), expected)

    def test_many_small_records_can_exceed_one_record_limit(self):
        records = tuple(f'("object" "item-{index}")' for index in range(200))
        expression = '("header" ' + "\n".join(records) + ")"
        self.assertGreater(len(expression), 64)
        self.assertEqual(
            tuple(parse_frame(io.StringIO(expression), record_limit=64, frame_limit=10_000)),
            parse(expression),
        )

    def test_record_and_total_limits_apply_independently(self):
        for expression, limit, total, code in (
            ('("' + "a" * 70 + '")', 64, 10_000, "NATIVE_RECORD_TOO_LARGE"),
            ('("small" ' + '("x") ' * 40 + ")", 64, 100, "NATIVE_FRAME_TOO_LARGE"),
        ):
            with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                tuple(
                    parse_frame(
                        SplitStream(expression, 7),
                        record_limit=limit,
                        frame_limit=total,
                    )
                )
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_truncation_trailing_data_and_invalid_strings_fail(self):
        for expression in (
            "",
            '"header"',
            '("header"',
            '("header" ("row")',
            '("header" "unterminated)',
            '("header") ("late")',
            '("header" "bad\\q")',
        ):
            with self.subTest(expression=expression), self.assertRaises(PlainEDAError):
                tuple(parse_frame(SplitStream(expression, 1)))

    def test_deep_records_fail_without_unbounded_recursion(self):
        with self.assertRaises(PlainEDAError) as caught:
            tuple(parse_frame(io.StringIO('("header" ' + "(" * 131 + "nil" + ")" * 132)))
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_NESTING_LIMIT")

    def test_existing_native_fixtures_preserve_literal_parsing(self):
        for path in sorted((ROOT / "tests/fixtures/native").glob("*.sexp")):
            with self.subTest(path=path.name), path.open(encoding="utf-8") as stream:
                self.assertEqual(
                    tuple(parse_frame(stream)),
                    parse(path.read_text(encoding="utf-8")),
                )


if __name__ == "__main__":
    unittest.main()
