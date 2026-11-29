"""Keep parser registration and stored-result commands portable without CAD adapters."""

import json
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run_cli(*arguments: str, block_native: bool) -> subprocess.CompletedProcess[str]:
    script = textwrap.dedent(
        """
        import importlib.abc
        import json
        import sys
        from pathlib import Path

        root = Path(sys.argv[1])
        sys.path.insert(0, str(root / "src"))
        attempts = []

        class DenyNative(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "plaineda.native" or fullname.startswith("plaineda.native."):
                    attempts.append(fullname)
                    raise ModuleNotFoundError(fullname)
                return None

        if sys.argv[2] == "1":
            sys.meta_path.insert(0, DenyNative())
        from plaineda.cli import main

        try:
            status = main(sys.argv[3:])
        except SystemExit as error:
            status = error.code
        print("__adapter_attempts__=" + json.dumps(attempts), file=sys.stderr)
        raise SystemExit(status)
        """
    )
    return subprocess.run(
        [sys.executable, "-c", script, str(ROOT), "1" if block_native else "0", *arguments],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


class CliStartupTests(unittest.TestCase):
    def test_help_registers_native_commands_without_adapter_imports(self) -> None:
        root = run_cli("--help", block_native=True)
        self.assertEqual(root.returncode, 0, root.stderr)
        self.assertIn("result", root.stdout)
        self.assertIn("doctor", root.stdout)
        self.assertIn("max", root.stdout)
        self.assertEqual(root.stderr.strip(), "__adapter_attempts__=[]")

        maximum = run_cli("max", "install", "--help", block_native=True)
        self.assertEqual(maximum.returncode, 0, maximum.stderr)
        self.assertIn("--directory", maximum.stdout)
        self.assertEqual(maximum.stderr.strip(), "__adapter_attempts__=[]")

    def test_stored_reads_match_with_or_without_adapters(self) -> None:
        report = ROOT / "tests/fixtures/analysis/pspice-ac-print/sweep.out"
        report_arguments = ("--json", "result", str(report), "VP(OUT)", "--at", "1 kHz")
        blocked_report = run_cli(*report_arguments, block_native=True)
        available_report = run_cli(*report_arguments, block_native=False)
        self.assertEqual(blocked_report.returncode, 0, blocked_report.stderr)
        self.assertEqual(available_report.returncode, 0, available_report.stderr)
        blocked_reading = json.loads(blocked_report.stdout)
        self.assertEqual(blocked_reading, json.loads(available_report.stdout))
        self.assertEqual(blocked_reading["value"], "-7.234E+01")
        self.assertEqual(blocked_reading["unit"], "deg")
        self.assertEqual(blocked_reading["at_hz"], "1.000E+03")

        source = ROOT / "docs/examples/analysis/rc/transient.toml"
        source_arguments = ("--json", "inspect", str(source))
        blocked_source = run_cli(*source_arguments, block_native=True)
        available_source = run_cli(*source_arguments, block_native=False)
        self.assertEqual(blocked_source.returncode, 0, blocked_source.stderr)
        self.assertEqual(available_source.returncode, 0, available_source.stderr)
        blocked_inspection = json.loads(blocked_source.stdout)
        self.assertEqual(blocked_inspection, json.loads(available_source.stdout))
        response = blocked_inspection["natural_response"]
        self.assertEqual(response["model"], "ideal-parallel-rc")
        self.assertEqual(response["time_constant"], {"unit": "s", "value": 0.000001})
        self.assertEqual(blocked_report.stderr.strip(), "__adapter_attempts__=[]")
        self.assertEqual(blocked_source.stderr.strip(), "__adapter_attempts__=[]")


if __name__ == "__main__":
    unittest.main()
