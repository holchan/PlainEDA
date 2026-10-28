"""Discard only the known Windows cache alias, preserving every target byte."""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.native.capture.runtime import _remove_cache_alias
from tests.support import directory_junction, temporary_directory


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
