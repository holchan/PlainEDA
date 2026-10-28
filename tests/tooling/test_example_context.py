"""Page examples use their explicit containing graph, never neighboring directories."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

import validate_examples

from plaineda.core.document import dumps, freeze, table
from tests.support import temporary_directory


class ExampleContextTests(unittest.TestCase):
    def test_private_page_uses_root_definitions_but_a_neighbor_requires_its_own_context(self):
        with temporary_directory() as root:
            examples = root / "docs/examples"
            examples.mkdir(parents=True)
            documents = {
                "symbol.toml": {
                    "schema": "plaineda/symbol/1",
                    "id": "part",
                    "name": "Part",
                    "units": [
                        {
                            "schema": "plaineda/symbol-unit/1",
                            "id": "main",
                            "views": [{"name": "normal"}],
                        }
                    ],
                },
                "page.toml": {
                    "schema": "plaineda/schematic-page/1",
                    "id": "top",
                    "name": "Top",
                    "instances": [
                        {"reference": "R1", "definition": "part", "unit": "main", "at": [0, 0]}
                    ],
                },
                "schematic.toml": {
                    "schema": "plaineda/schematic/1",
                    "id": "design",
                    "name": "Design",
                    "pages": [{"file": "page.toml"}],
                    "symbols": [{"file": "symbol.toml"}],
                },
            }
            for name, document in documents.items():
                (examples / name).write_text(dumps(table(freeze(document))), encoding="utf-8")
            with patch.object(validate_examples, "ROOT", root):
                self.assertEqual(validate_examples.validate(canonical=False), [])
                (examples / "neighbor.toml").write_bytes((examples / "page.toml").read_bytes())
                errors = validate_examples.validate()
                self.assertTrue(
                    any(
                        "neighbor.toml" in error and "Missing instance Symbol" in error
                        for error in errors
                    )
                )
                (examples / "neighbor.toml").unlink()
                documents["page.toml"]["instances"][0]["definition"] = "missing"
                (examples / "page.toml").write_text(
                    dumps(table(freeze(documents["page.toml"]))), encoding="utf-8"
                )
                self.assertTrue(
                    any(
                        "schematic.toml" in error and "Missing instance Symbol" in error
                        for error in validate_examples.validate()
                    )
                )


if __name__ == "__main__":
    unittest.main()
