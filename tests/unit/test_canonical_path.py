"""Portable package paths preserve authored Unicode and reject host-only paths."""

import unittest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import CanonicalPath


class CanonicalPathTests(unittest.TestCase):
    def test_relative_paths_keep_unicode_and_authored_normalization(self):
        composed = CanonicalPath("parts/café/board.toml")
        decomposed = CanonicalPath("parts/cafe\u0301/board.toml")

        self.assertEqual(composed.value, "parts/café/board.toml")
        self.assertEqual(decomposed.value, "parts/cafe\u0301/board.toml")
        self.assertNotEqual(composed, decomposed)

    def test_rejects_absolute_volume_and_nonportable_separator_forms(self):
        for value in (
            "/design/board.toml",
            "C:/design/board.toml",
            "C:board.toml",
            "//server/share/board.toml",
            r"design\board.toml",
        ):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                CanonicalPath(value)

    def test_rejects_reserved_windows_device_names_with_or_without_extensions(self):
        for value in (
            "CON",
            "con.txt",
            "CON .txt",
            "CON  .txt",
            "NUL.csv",
            "NUL .csv",
            "CONIN$",
            "conin$.txt",
            "conin$ .txt",
            "CONOUT$",
            "conout$.brd",
            "com1.dra",
            "com1 .dra",
            "LPT9.log",
            "lpt9 .log",
            "COM¹",
            "com².toml",
            "COM³.step",
            "LPT¹.txt",
            "lpt²",
            "LPT³.bin",
        ):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                CanonicalPath(value)

    def test_names_outside_windows_reserved_forms_remain_valid(self):
        self.assertEqual(CanonicalPath("COM10.txt").value, "COM10.txt")
        self.assertEqual(CanonicalPath("COM⁴.txt").value, "COM⁴.txt")
        self.assertEqual(CanonicalPath("LPT0.txt").value, "LPT0.txt")

    def test_component_limit_uses_utf8_bytes_without_rewriting_unicode(self):
        self.assertEqual(CanonicalPath("a" * 255).value, "a" * 255)
        self.assertEqual(CanonicalPath("界" * 85).value, "界" * 85)

        for value in ("a" * 256, "界" * 86):
            with self.subTest(length=len(value)), self.assertRaises(PlainEDAError):
                CanonicalPath(value)


if __name__ == "__main__":
    unittest.main()
