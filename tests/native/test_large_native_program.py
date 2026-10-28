"""Generated programs can exceed SKILL's per-form argument limit safely."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.native.allegro.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class LargeProgramTests(unittest.TestCase):
    def test_more_than_65535_top_level_forms_execute_and_attest_completion(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Large native program evidence: {root}", flush=True)
        code = (
            "(setq pedaLargeCounter 0)\n"
            + "(setq pedaLargeCounter (add1 pedaLargeCounter))\n" * 70_000
        )
        code += '(unless (equal pedaLargeCounter 70000) (error "LARGE_COUNT_MISMATCH"))\n'
        code += '(setq pedaCountPort (outfile "count.txt"))\n'
        code += '(fprintf pedaCountPort "%d\\n" pedaLargeCounter)\n(close pedaCountPort)\n'
        Runtime.discover(timeout=120).run(root, code, new_name="plaineda_large_program")
        self.assertEqual((root / "count.txt").read_text().strip(), "70000")
        self.assertEqual(
            (root / "operation.complete").read_text(), "plaineda/operation-complete/1\n"
        )


if __name__ == "__main__":
    unittest.main()
