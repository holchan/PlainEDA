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

    def test_board_portable_operations_never_import_native(self) -> None:
        path = str(ROOT / "docs/examples/board/blank/board.toml")
        for prefix in ((), ("board",)):
            for operation in (
                ("validate", path, "--portable"),
                ("graph", path),
                ("refs", path),
                ("diff", path, path),
                ("why", path, "units"),
                ("why", path, "unitz"),
            ):
                with self.subTest(prefix=prefix, operation=operation):
                    arguments = ("--json", *prefix, *operation)
                    blocked = run_cli(*arguments, block_native=True)
                    available = run_cli(*arguments, block_native=False)
                    self.assertEqual(blocked.returncode, available.returncode, blocked.stderr)
                    self.assertEqual(blocked.stdout, available.stdout)
                    self.assertEqual(blocked.stderr.strip(), "__adapter_attempts__=[]")
                    result = json.loads(blocked.stdout)
                    if operation[0] == "why":
                        if operation[-1] == "units":
                            self.assertEqual(result["value"], "mm")
                        else:
                            self.assertEqual(result["error"], "FIELD_NOT_FOUND")
                    elif operation[0] == "diff":
                        self.assertEqual(result["changes"], [])
                    else:
                        self.assertEqual(blocked.returncode, 0, blocked.stdout)

    def test_board_inspection_with_optional_native_profile(self) -> None:
        for example, status in (("blank", "supported"), ("rigid-flex", "unsupported")):
            path = str(ROOT / "docs/examples/board" / example / "board.toml")
            for prefix in ((), ("board",)):
                with self.subTest(example=example, prefix=prefix):
                    available = run_cli("--json", *prefix, "inspect", path, block_native=False)
                    self.assertEqual(available.returncode, 0, available.stderr)
                    preflight = json.loads(available.stdout)["native_capabilities"]["preflight"]
                    self.assertEqual(preflight["status"], status)
                    if example == "rigid-flex":
                        self.assertEqual(preflight["code"], "BOARD_NATIVE_STACKUP_UNCLASSIFIED")
                        self.assertEqual(preflight["location"], "technology.stackups")
                    blocked = run_cli("--json", *prefix, "inspect", path, block_native=True)
                    self.assertEqual(blocked.returncode, 0, blocked.stderr)
                    capability = json.loads(blocked.stdout)["native_capabilities"]
                    self.assertNotIn("profile", capability)
                    self.assertTrue(all(set(row) == {"feature"} for row in capability["required"]))
                    if example == "blank":
                        self.assertIn({"feature": "board.blank-bootstrap"}, capability["required"])
                    self.assertEqual(capability["preflight"]["status"], "unavailable")
                    self.assertEqual(
                        capability["preflight"]["code"], "BOARD_NATIVE_PROFILE_UNAVAILABLE"
                    )
                    self.assertIn("plaineda.native", capability["preflight"]["reason"])
            why = run_cli(
                "--json",
                "board",
                "why",
                path,
                "native_capabilities.preflight.status",
                block_native=True,
            )
            self.assertEqual(why.returncode, 0, why.stderr)
            reading = json.loads(why.stdout)
            self.assertEqual(reading["value"], "unavailable")
            self.assertEqual(reading["origins"][0]["category"], "default/derived")
        human = run_cli("board", "inspect", path, block_native=True)
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("plaineda.native", human.stdout)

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
