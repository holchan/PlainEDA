"""Exercise shared argument diagnostics through the actual module entry point."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARGUMENT_FAILURES = (
    (("reference", "unknown-domain"), "invalid choice"),
    (("reference", "board", "--unknown-option"), "unrecognized arguments"),
    (("reference", "board", "--schema"), "expected one argument"),
    (
        ("reference", "board", "--schema", "placement", "--blank", "board"),
        "not allowed with argument",
    ),
)


def run_cli(*arguments: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    optimization = ["-O"] if sys.flags.optimize else []
    return subprocess.run(
        [sys.executable, *optimization, "-m", "plaineda", *arguments],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


class CliArgumentDiagnosticTests(unittest.TestCase):
    def assert_diagnostic(self, result, message, *, status=2, code="ARGUMENT_ERROR"):
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertEqual(result.stderr, "")
        diagnostic = json.loads(result.stdout)
        self.assertEqual(set(diagnostic), {"ok", "error", "message", "location", "remedy"})
        self.assertIs(diagnostic["ok"], False)
        self.assertEqual(diagnostic["error"], code)
        self.assertIn(message, diagnostic["message"])
        return diagnostic

    def test_json_argument_failures_before_and_after_arguments(self):
        for arguments, message in ARGUMENT_FAILURES:
            for invocation in (("--json", *arguments), (*arguments, "--json")):
                with self.subTest(invocation=invocation):
                    diagnostic = self.assert_diagnostic(run_cli(*invocation), message)
                    self.assertIn("plaineda", diagnostic["location"])
                    self.assertIn("--help", diagnostic["remedy"])

    def test_human_argument_failures_retain_usage(self):
        for arguments, message in ARGUMENT_FAILURES:
            with self.subTest(arguments=arguments):
                result = run_cli(*arguments)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("usage: plaineda", result.stderr)
                self.assertIn(message, result.stderr)

    def test_unknown_section_remains_an_operation_failure(self):
        for invocation in (
            ("--json", "reference", "board", "--schema", "unknown-section"),
            ("reference", "board", "--schema", "unknown-section", "--json"),
        ):
            with self.subTest(invocation=invocation):
                self.assert_diagnostic(
                    run_cli(*invocation), "Choose one of:", status=1, code="UNKNOWN_SECTION"
                )

    def test_attached_selector_value_does_not_select_json(self):
        result = run_cli("reference", "board", "--schema=--json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("--json", result.stderr)
        self.assertNotIn("usage:", result.stderr)
        self.assert_diagnostic(
            run_cli("reference", "board", "--schema=--json", "--json"),
            "Choose one of:",
            status=1,
            code="UNKNOWN_SECTION",
        )

    def test_selector_value_does_not_select_json_on_argument_failure(self):
        result = run_cli("reference", "board", "--schema=--json", "--unknown-option")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("usage:", result.stderr)
        self.assertIn("unrecognized arguments", result.stderr)

    def test_separator_keeps_json_as_a_positional_token(self):
        result = run_cli("reference", "--", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid choice: '--json'", result.stderr)
        self.assertIn("usage:", result.stderr)
        self.assert_diagnostic(
            run_cli("--json", "reference", "--", "--json"),
            "invalid choice: '--json'",
        )
        result = run_cli("reference", "board", "--", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("unrecognized arguments: --json", result.stderr)

    def test_placement_reference_and_schema_export_succeed(self):
        for suffix in ((), ("--format", "json-schema")):
            with self.subTest(suffix=suffix):
                result = run_cli("reference", "board", "--schema", "placement", *suffix)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                value = json.loads(result.stdout)
                self.assertTrue(value)
                if suffix:
                    self.assertEqual(
                        value["$schema"], "https://json-schema.org/draft/2020-12/schema"
                    )

    def test_explicit_help_succeeds_with_and_without_json(self):
        for invocation in (
            ("reference", "--help"),
            ("--json", "reference", "--help"),
            ("reference", "--help", "--json"),
        ):
            with self.subTest(invocation=invocation):
                result = run_cli(*invocation)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertIn("usage: plaineda reference", result.stdout)
                self.assertIn("--schema", result.stdout)

    def test_shared_argument_failures_and_unknown_commands(self):
        for arguments, message in (
            (("unknown-command",), "invalid choice"),
            (("--workspace",), "expected one argument"),
            (("--library",), "expected one argument"),
            (("--project",), "expected one argument"),
        ):
            for invocation in (("--json", *arguments), (*arguments, "--json")):
                with self.subTest(invocation=invocation):
                    self.assert_diagnostic(run_cli(*invocation), message)

    def test_shared_option_value_containing_json_keeps_human_mode(self):
        result = run_cli("--workspace=--json", "reference", "unknown-domain")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid choice", result.stderr)
        self.assertIn("usage:", result.stderr)


if __name__ == "__main__":
    unittest.main()
