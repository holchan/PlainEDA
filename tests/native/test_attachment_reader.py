"""Attachment materializations are retained and independently hashed after session exit."""

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.attachment_reader import capture
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import string


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeAttachmentReaderTests(unittest.TestCase):
    def test_binary_creation_enforces_exact_runtime_input_limit(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Attachment limit evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        root.mkdir(parents=True)
        exact_payload = bytes(range(256)) * 2_000
        oversized_payload = exact_payload + b"X"
        exact_file = root / "exact-limit.bin"
        oversized_file = root / "over-limit.bin"
        exact_file.write_bytes(exact_payload)
        oversized_file.write_bytes(oversized_payload)
        exact_path = string(exact_file.as_posix())
        oversized_path = string(oversized_file.as_posix())
        code = f"""
(unless (equal (axlDBControl 'maxAttachmentSize) 512000)
 (error "NATIVE_BINARY_LIMIT_CHANGED"))
(unless (axlCreateAttachment "PLAINEDA_TEST_BINARY_EXACT_LIMIT" nil 9 'binary {exact_path})
 (error "EXACT_LIMIT_ATTACHMENT_FAILED"))
(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t)
 (error "SAVE_FAILED"))
"""
        runtime.run(
            root / "native",
            code,
            new_name="plaineda_attachment_limit",
            required=("axlCreateAttachment", "axlDBControl", "axlSaveDesign"),
        )
        native = root / "native/result.dra"
        attachments = {
            item.name: item for item in capture(native, root / "independent", runtime)
        }
        self.assertIn("PLAINEDA_TEST_BINARY_EXACT_LIMIT", attachments)
        self.assertNotIn("PLAINEDA_TEST_BINARY_OVER_LIMIT", attachments)
        materialization = attachments["PLAINEDA_TEST_BINARY_EXACT_LIMIT"].file.read_bytes()
        self.assertEqual(materialization, exact_payload + b"\0")
        self.assertEqual(
            attachments["PLAINEDA_TEST_BINARY_EXACT_LIMIT"].materialized_sha256,
            hashlib.sha256(materialization).hexdigest(),
        )
        self.assertEqual(
            attachments["PLAINEDA_TEST_BINARY_EXACT_LIMIT"].materialized_size,
            512001,
        )
        over_limit = root / "over-limit"
        with self.assertRaises(PlainEDAError) as raised:
            runtime.run(
                over_limit,
                f"""
(unless (axlCreateAttachment "PLAINEDA_TEST_BINARY_OVER_LIMIT" nil 10 'binary {oversized_path})
 (error "OVER_LIMIT_ATTACHMENT_REFUSED"))
""",
                new_name="plaineda_attachment_over_limit",
                required=("axlCreateAttachment",),
            )
        self.assertEqual(raised.exception.diagnostic.code, "NATIVE_EXECUTION_FAILED")
        native_diagnostic = (over_limit / "stdout.log").read_text(encoding="utf-8")
        self.assertIn("SPMHDB-231", native_diagnostic)
        self.assertIn("Attachment data exceeds maximum allowable size", native_diagnostic)

    def test_string_and_binary_with_authored_trailing_nuls_after_independent_reopen(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Attachment reader evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        root.mkdir(parents=True)
        payload = Path(tempfile.gettempdir()) / ("plaineda-attachment-" + uuid4().hex + ".bin")
        payload.write_bytes(b"X\0\0")
        self.addCleanup(payload.unlink)
        code = f"""
(unless (axlCreateAttachment "PLAINEDA_TEST_BINARY" nil 3 'binary {string(payload.as_posix())})
 (error "BINARY_ATTACHMENT_FAILED"))
(unless (axlCreateAttachment "PLAINEDA_TEST_TEXT" "test-password" 7 'string "readable text")
 (error "STRING_ATTACHMENT_FAILED"))
(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
"""
        runtime.run(
            root / "native",
            code,
            new_name="plaineda_attachment_reader",
            required=("axlCreateAttachment", "axlSaveDesign"),
        )
        original = root / "native/result.dra"
        fingerprint = content_digest(original)
        attachments = {item.name: item for item in capture(original, root / "independent", runtime)}
        self.assertEqual(content_digest(original), fingerprint)
        self.assertEqual(payload.read_bytes(), b"X\0\0")
        binary = attachments["PLAINEDA_TEST_BINARY"]
        materialization = binary.file.read_bytes()
        self.assertEqual(materialization, b"X\0\0\0")
        self.assertEqual(binary.materialized_sha256, hashlib.sha256(materialization).hexdigest())
        self.assertEqual(binary.revision, 3)
        text = attachments["PLAINEDA_TEST_TEXT"]
        self.assertTrue(text.protected)
        self.assertEqual(text.revision, 7)
        self.assertEqual(text.file.read_bytes(), b"readable text")
        self.assertEqual(text.document().get("classification"), "unclassified")
