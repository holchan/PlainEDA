"""Keep domain engines and application routes independent of Capture adapter internals."""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def imports(path):
    return tuple(
        name
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        for name in (
            [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    )


class CaptureBoundaryTests(unittest.TestCase):
    def test_domain_engines_and_applications_use_only_the_public_capture_port(self):
        for domain in ("symbol", "schematic"):
            for module in ("engine.py", "application.py"):
                path = ROOT / "src/plaineda" / domain / module
                native = [
                    name for name in imports(path) if name.startswith("plaineda.native.capture")
                ]
                with self.subTest(path=path):
                    self.assertEqual(
                        native,
                        ["plaineda.native.capture.port"]
                        if module == "engine.py"
                        else ["plaineda.native.capture.port"] * 2,
                    )

    def test_shared_symbol_model_does_not_import_its_native_adapter(self):
        path = ROOT / "src/plaineda/symbol/model.py"
        self.assertFalse(any(name.startswith("plaineda.native") for name in imports(path)))
