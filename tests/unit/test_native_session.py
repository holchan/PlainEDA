"""Installation admission survives different scratch paths in separate processes."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.native.allegro.session import session
from tests.support import temporary_directory


@unittest.skipUnless(os.name == "nt", "Windows desktop installation mutex.")
class NativeSessionTests(unittest.TestCase):
    def test_different_temp_paths_share_one_installation_mutex(self):
        with temporary_directory() as root:
            alternate = root / "alternate"
            alternate.mkdir()
            environment = os.environ.copy()
            environment.update(
                PYTHONPATH=str(ROOT / "src"), TEMP=str(alternate), TMP=str(alternate)
            )
            code = """import sys
from pathlib import Path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.session import session
try:
    with session(Path(sys.argv[1]), 1):
        print('acquired')
except PlainEDAError as error:
    print(error.diagnostic.code)
"""
            with session(root, 5):
                result = subprocess.run(
                    [sys.executable, "-c", code, str(root)],
                    env=environment,
                    cwd=alternate,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "NATIVE_SESSION_BUSY")
            result = subprocess.run(
                [sys.executable, "-c", code, str(root)],
                env=environment,
                cwd=alternate,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "acquired")


if __name__ == "__main__":
    unittest.main()
