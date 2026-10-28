"""Host-independent checks for the optional 3ds Max source projection."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
EXTENSION = ROOT / "src/extensions/3dsmax/plaineda_max.py"


class MaxExtensionTests(unittest.TestCase):
    def test_layer_scoped_artwork_header_uses_the_layer_as_its_document_key(self) -> None:
        pymxs = ModuleType("pymxs")
        pymxs.runtime = SimpleNamespace()
        pymxs.undo = SimpleNamespace()
        spec = importlib.util.spec_from_file_location("plaineda_max_test", EXTENSION)
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"pymxs": pymxs}):
            spec.loader.exec_module(module)

        layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
        header = json.loads(module._new_artwork_header("mm", 4, layer))
        self.assertEqual(header, {"id": layer, "unit": "mm", "accuracy": 4})

    def test_unscoped_artwork_requires_a_layer_instead_of_inventing_a_document_key(self) -> None:
        pymxs = ModuleType("pymxs")
        pymxs.runtime = SimpleNamespace()
        pymxs.undo = SimpleNamespace()
        spec = importlib.util.spec_from_file_location("plaineda_max_test", EXTENSION)
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"pymxs": pymxs}):
            spec.loader.exec_module(module)

        with self.assertRaisesRegex(RuntimeError, "Choose an artwork layer"):
            module._new_artwork_header("mm", 4)


if __name__ == "__main__":
    unittest.main()
