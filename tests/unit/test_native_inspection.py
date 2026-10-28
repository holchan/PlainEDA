"""Object and attachment consultations share one guarded source generation."""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.native.allegro.attachment_reader import Attachment
from plaineda.native.allegro.observation import Fields, NativeObject, Observation
from tests.support import temporary_directory


class NativeInspectionTests(unittest.TestCase):
    def test_optional_attachment_report_stays_inventory_and_does_not_claim_classification(self):
        with temporary_directory() as root:
            source = root / "input.dra"
            source.write_bytes(b"native test input")
            attachment = Attachment("AUTHORED", 7, True, 2, 10, "a" * 64, root / "payload.bin")
            observation = Observation(
                "root",
                ("SYMBOL", "PACKAGE"),
                (NativeObject("root", Fields((("objType", "design"),)), None),),
                (),
                (),
            )
            output = io.StringIO()
            with (
                patch("plaineda.native.allegro.runtime.Runtime.discover") as discover,
                patch("plaineda.native.allegro.observation.observe", return_value=observation),
                patch(
                    "plaineda.native.allegro.attachment_reader.capture", return_value=(attachment,)
                ) as capture,
                contextlib.redirect_stdout(output),
            ):
                self.assertEqual(
                    main(["footprint", "inspect", str(source), "--attachments", "--json"]), 0
                )
            result = json.loads(output.getvalue())
            self.assertFalse(result["canonical_extraction"])
            self.assertFalse(result["attachment_classification_complete"])
            self.assertEqual(result["attachments"][0]["materialized_size"], 10)
            self.assertEqual(result["attachments"][0]["native_size"], 2)
            self.assertEqual(result["attachments"][0]["classification"], "unclassified")
            self.assertIs(capture.call_args.args[2], discover.return_value)

    def test_change_between_consultations_prevents_successful_report(self):
        with temporary_directory() as root:
            source = root / "input.dra"
            source.write_bytes(b"before")
            output, errors = io.StringIO(), io.StringIO()

            def changed(*args):
                source.write_bytes(b"after")
                return ()

            with (
                patch("plaineda.native.allegro.runtime.Runtime.discover"),
                patch("plaineda.native.allegro.observation.observe"),
                patch("plaineda.native.allegro.attachment_reader.capture", side_effect=changed),
                contextlib.redirect_stdout(output),
                contextlib.redirect_stderr(errors),
            ):
                result = main(["footprint", "inspect", str(source), "--attachments", "--json"])
            self.assertNotEqual(result, 0)
            report = json.loads(output.getvalue())
            self.assertFalse(report["ok"])
            self.assertEqual(report["error"], "INPUT_CHANGED")
            self.assertNotIn("attachments", report)

    def test_attachment_option_requires_native_input_before_resolving_canonical_content(self):
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            result = main(["footprint", "inspect", "footprint@local:sample", "--attachments"])
        self.assertNotEqual(result, 0)
        self.assertIn("--attachments requires a native .dra input", errors.getvalue())
