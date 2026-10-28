"""Attachment evidence keeps exact materialization bytes and rejects ambiguous frames."""

import hashlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.attachment_reader import read
from tests.support import temporary_directory

HEADER = '("plaineda/attachment-observation/2"\n'
ROW = """("FOREIGN" "attachment-0000.bin"
 (("objType" "attachment") ("id" "FOREIGN") ("password" t)
  ("timeStamp" 100) ("revision" 3) ("dataFormat" nil) ("data" nil) ("size" 2)))
"""
END = '("complete" t))'


class AttachmentReaderTests(unittest.TestCase):
    def setUp(self):
        context = temporary_directory()
        self.root = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.frame = self.root / "attachments.sexp"
        self.payload = self.root / "attachment-0000.bin"

    def test_materialized_hash_does_not_strip_trailing_nuls_or_trust_native_size(self):
        self.frame.write_text(HEADER + ROW + END, encoding="utf-8")
        for payload in (b"", b"x", b"x\0", b"x\0\0", b"expanded materialization"):
            with self.subTest(payload=payload):
                self.payload.write_bytes(payload)
                result = read(self.root)[0]
                self.assertEqual(result.materialized_size, len(payload))
                self.assertEqual(result.materialized_sha256, hashlib.sha256(payload).hexdigest())
                self.assertEqual(result.native_size, 2)
                self.assertTrue(result.protected)
                self.assertEqual(result.document().get("classification"), "unclassified")

    def test_incomplete_duplicate_trailing_and_unknown_metadata_are_refused(self):
        self.payload.write_bytes(b"content")
        invalid = (
            HEADER + ROW + ")",
            HEADER + ROW + ROW + END,
            HEADER + ROW + '("complete" t)' + ROW + ")",
            HEADER + ROW.replace('("revision" 3)', '("revision" 3) ("other" 0)') + END,
            HEADER + ROW.replace('("revision" 3)', '("revision" nil)') + END,
            HEADER + ROW.replace('("id" "FOREIGN")', '("id" "DIFFERENT")') + END,
            HEADER + ROW.replace('("data" nil)', '("data" "ephemeral path")') + END,
            HEADER + ROW + END + '("extra")',
        )
        for frame in invalid:
            with self.subTest(frame=frame), self.assertRaises(PlainEDAError):
                self.frame.write_text(frame, encoding="utf-8")
                read(self.root)
        self.frame.write_text(HEADER + END, encoding="utf-8")
        self.assertEqual(read(self.root), ())

    def test_unavailable_public_materialization_is_explicit_and_unclassified(self):
        self.frame.write_text(
            HEADER + ROW.replace('"attachment-0000.bin"', "nil") + END,
            encoding="utf-8",
        )
        result = read(self.root)[0]
        self.assertIsNone(result.file)
        self.assertIsNone(result.materialized_size)
        self.assertIsNone(result.materialized_sha256)
        self.assertEqual(result.native_size, 2)
        self.assertEqual(result.document().get("materialization"), "unavailable")
        self.assertEqual(result.document().get("classification"), "unclassified")
        # A promised file disappearing is different from a public nil result.
        self.frame.write_text(HEADER + ROW + END, encoding="utf-8")
        with self.assertRaises(FileNotFoundError):
            read(self.root)

    def test_routes_and_actual_expanded_file_budget_are_enforced(self):
        self.payload.write_bytes(b"abcd")
        for route in ("../attachment-0000.bin", "C:/outside.bin", "folder/attachment-0000.bin"):
            with self.subTest(route=route), self.assertRaises(PlainEDAError):
                self.frame.write_text(
                    HEADER + ROW.replace("attachment-0000.bin", route) + END, encoding="utf-8"
                )
                read(self.root)
        self.frame.write_text(HEADER + ROW + END, encoding="utf-8")
        with (
            patch("plaineda.native.allegro.attachment_reader.MATERIALIZED_LIMIT", 3),
            self.assertRaises(PlainEDAError) as caught,
        ):
            read(self.root)
        self.assertEqual(caught.exception.diagnostic.code, "ATTACHMENT_TOO_LARGE")
