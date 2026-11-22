"""Byte-preserving text transport never guesses a legacy character set."""

import io
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.textbytes import content, octets
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.text import Text
from plaineda.native.allegro.skill import ByteString, byte_string, parse, parse_frame


class TextEncodingTests(unittest.TestCase):
    def test_native_octal_escapes_are_bytes_even_beside_unicode(self):
        raw = b"Top\xad\xb1" + "中\U000f0aab".encode("utf-8") + b"\xa1B"
        self.assertEqual(parse('"Top\\255\\261中\U000f0aab\\241B"'), ByteString(raw))
        self.assertEqual(parse('"\\303\\251"'), "é")
        self.assertEqual(parse('"\\351"'), ByteString(b"\xe9"))
        self.assertEqual(
            tuple(parse_frame(io.StringIO('("\\351" "中")'))), (ByteString(b"\xe9"), "中")
        )

    def test_byte_literals_quote_data_and_roundtrip_without_evaluation(self):
        raw = b'quote ");(load "untrusted") \\ ' + bytes(range(128, 256))
        self.assertEqual(parse(byte_string(raw)), ByteString(raw))
        for source in ('"\\400"', '"\\8"', '"\\xAD"'):
            with self.subTest(source=source), self.assertRaises(PlainEDAError):
                parse(source)
        for raw in (b"\x00", b"\x01", b"\x7f"):
            with self.subTest(raw=raw), self.assertRaises(PlainEDAError):
                byte_string(raw)

    def test_explicit_source_remains_readable_and_preserves_every_octet(self):
        raw = b"Label\xad\xb1\\x41 " + "中".encode()
        value, encoding = content(raw)
        self.assertEqual(value, "Label\\xAD\\xB1\\\\x41 中")
        self.assertEqual(encoding, "escaped-bytes")
        self.assertEqual(octets(value, encoding), raw)
        source = Text(
            EntityId("text:legacy"),
            0,
            value,
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("text-block:labels"),
            encoding=encoding,
        )
        document = Table((("schema", "plaineda/footprint-text/1"), ("texts", (source.document(),))))
        self.assertEqual(Text.read_all(document), (source,))
        utf8 = replace(source, value="\\xC3\\xA9")
        normalized = Text.read_all(document.with_field("texts", (utf8.document(),)))[0]
        self.assertEqual((normalized.value, normalized.encoding), ("é", "utf-8"))

    def test_malformed_escapes_and_disguised_line_breaks_fail_source_validation(self):
        for value in ("\\x", "\\xGG", "\\n", "\\", "line\\x0Asecond", "\\x00"):
            row = Table(
                tuple(
                    sorted(
                        (
                            ("id", "text:bad"),
                            ("index", 0),
                            ("value", value),
                            ("encoding", "escaped-bytes"),
                            ("x", D(0)),
                            ("y", D(0)),
                            ("rotation", D(0)),
                            ("mirrored", False),
                            ("layer", "PACKAGE GEOMETRY/SILKSCREEN_TOP"),
                            ("text_block", "text-block:labels"),
                        )
                    )
                )
            )
            document = Table((("schema", "plaineda/footprint-text/1"), ("texts", (row,))))
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                Text.read_all(document)

    def test_document_del_character_and_surrogate_contracts(self):
        from plaineda.core.document import digest, dumps, equal, freeze, loads, table
        from plaineda.core.source_text import patch_strings

        # DEL character escaping in TOML serialization and patch_strings
        src = table(freeze({"name": "A\x7fB"}))
        dumped = dumps(src)
        self.assertIn("\\u007f", dumped)
        self.assertTrue(equal(src, loads(dumped)))

        raw = 'name="A"\n'
        before = loads(raw)
        after = before.with_field("name", "A\x7fB")
        patched = patch_strings(raw, before, after)
        self.assertTrue(equal(loads(patched), after))

        # Unpaired surrogates in digest
        surrogate_doc = table(freeze({"name": "prefix\ud800suffix"}))
        with self.assertRaises(PlainEDAError):
            digest(surrogate_doc)
