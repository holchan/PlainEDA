"""Discard only the known Windows cache alias, preserving every target byte."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture import runtime as capture_runtime
from plaineda.native.capture.runtime import Runtime, _remove_cache_alias
from tests.support import directory_junction, temporary_directory


class CaptureRuntimeProcessTests(unittest.TestCase):
    def test_nonzero_exit_with_empty_streams_is_recorded_in_log_and_diagnostic(self):
        process = subprocess.CompletedProcess(
            args=["tclsh"], returncode=0xC0000005, stdout="", stderr=""
        )
        with (
            temporary_directory() as root,
            patch.object(Runtime, "validate"),
            patch.object(capture_runtime, "_remove_cache_alias"),
            patch.object(capture_runtime.subprocess, "run", return_value=process),
        ):
            with self.assertRaises(PlainEDAError) as caught:
                Runtime(root).run("puts PLAINEDA_COMPLETE", root)

            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PROCESS_FAILURE")
            self.assertIn("exit code 3221225477", caught.exception.diagnostic.message)
            self.assertEqual(
                Path(caught.exception.diagnostic.location).read_text(encoding="utf-8"),
                "process_returncode=3221225477\n",
            )

    def test_success_keeps_stdout_and_records_zero_exit_code(self):
        process = subprocess.CompletedProcess(
            args=["tclsh"], returncode=0, stdout="PLAINEDA_COMPLETE\n", stderr=""
        )
        captured = {}

        def run(*args, **kwargs):
            captured.update(kwargs["env"])
            self.assertTrue(Path(captured["TMP"]).is_dir())
            return process

        with (
            temporary_directory() as root,
            patch.object(Runtime, "validate"),
            patch.object(capture_runtime, "_remove_cache_alias"),
            patch.object(capture_runtime.subprocess, "run", side_effect=run),
        ):
            self.assertEqual(Runtime(root).run("puts PLAINEDA_COMPLETE", root), process.stdout)
            self.assertEqual(
                (root / "native.log").read_text(encoding="utf-8"),
                "process_returncode=0\nPLAINEDA_COMPLETE\n",
            )
            self.assertEqual(captured["TEMP"], str(root / "temporary"))
            self.assertNotEqual(captured["TMP"], captured["TEMP"])
            self.assertEqual(
                Path(captured["TMP"]).parent.resolve(), Path(tempfile.gettempdir()).resolve()
            )
            self.assertFalse(Path(captured["TMP"]).exists())

    def test_timeout_remains_a_distinct_timeout_diagnostic(self):
        timeout = subprocess.TimeoutExpired(
            cmd=["tclsh"], timeout=1, output="partial", stderr="partial error"
        )
        with (
            temporary_directory() as root,
            patch.object(Runtime, "validate"),
            patch.object(capture_runtime, "_remove_cache_alias"),
            patch.object(capture_runtime.subprocess, "run", side_effect=timeout),
        ):
            with self.assertRaises(PlainEDAError) as caught:
                Runtime(root).run("puts PLAINEDA_COMPLETE", root)

            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_TIMEOUT")
            self.assertEqual(Path(caught.exception.diagnostic.location).name, "operation.tcl")


@unittest.skipUnless(os.name == "nt", "Windows native profile cache boundary")
class CaptureRuntimeTests(unittest.TestCase):
    def test_only_the_exact_internal_cache_junction_is_removed(self):
        with temporary_directory() as root:
            home = root / "home"
            cache = home / "AppData/Local/Microsoft/Windows/INetCache"
            for name in ("IE", "unexpected"):
                target = cache / name
                target.mkdir(parents=True)
                data = target / "retained.bin"
                data.write_bytes(b"cache bytes stay available for inspection")
                alias = cache / "Content.IE5"
                directory_junction(alias, target)
                try:
                    _remove_cache_alias(home)
                    self.assertEqual(alias.is_junction(), name != "IE")
                    self.assertEqual(
                        data.read_bytes(), b"cache bytes stay available for inspection"
                    )
                finally:
                    if alias.is_junction():
                        alias.rmdir()
            self.assertTrue((cache / "IE/retained.bin").is_file())
            self.assertTrue((cache / "unexpected/retained.bin").is_file())


if __name__ == "__main__":
    unittest.main()
