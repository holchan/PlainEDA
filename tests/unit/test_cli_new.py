"""Unit tests for the unified `plaineda new <domain>` CLI entry point."""

import io
import json
import unittest
from contextlib import redirect_stdout

from plaineda.cli import main
from tests.support import temporary_directory


class CliNewTests(unittest.TestCase):
    def test_creates_sources_across_all_four_domains_via_top_level_new(self):
        with temporary_directory() as root:
            for domain, name, filename in (
                ("footprint", "R0402", "fp"),
                ("symbol", "Resistor", "sym/symbol.toml"),
                ("schematic", "Amp", "sch/schematic.toml"),
                ("board", "Main", "brd/board.toml"),
            ):
                output = root / filename
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = main(["new", domain, name, "--output", str(output), "--json"])
                self.assertEqual(code, 0)
                payload = json.loads(buf.getvalue())
                manifest = output / "footprint.toml" if domain == "footprint" else output
                self.assertTrue(manifest.is_file())
                self.assertIn("path", payload)
