"""Keep domain engines and application routes independent of Capture adapter internals."""

import ast
import subprocess
import sys
import textwrap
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
    def test_source_operations_work_in_a_fresh_process_without_the_capture_adapter(self):
        script = textwrap.dedent(
            """
            import importlib.abc
            import sys
            from pathlib import Path

            root = Path(sys.argv[1])
            sys.path.insert(0, str(root / "src"))

            class DenyCaptureAdapter(importlib.abc.MetaPathFinder):
                attempts = []

                def find_spec(self, fullname, path=None, target=None):
                    if fullname == "plaineda.native.capture" or fullname.startswith(
                        "plaineda.native.capture."
                    ):
                        self.attempts.append(fullname)
                        raise ModuleNotFoundError(fullname)
                    return None

            blocker = DenyCaptureAdapter()
            sys.meta_path.insert(0, blocker)

            from plaineda.capture.ports import CapturePort, SchematicObservation
            from plaineda.application import Context, registry
            from plaineda.core.resolution import Resolver
            from plaineda.schematic import engine as schematic_engine
            from plaineda.symbol import engine as symbol_engine

            assert CapturePort is not None and SchematicObservation is not None
            assert schematic_engine is not None and symbol_engine is not None
            api = registry()
            context = Context(Resolver(()))
            symbol_source = root / "docs/examples/symbol/dual-amplifier/symbol.toml"
            schematic_source = root / "docs/examples/schematic/two-channels/schematic.toml"
            symbol = api.validate(symbol_source, context, portable=True)
            schematic = api.validate(schematic_source, context, portable=True)
            assert symbol.domain == "symbol"
            assert schematic.domain == "schematic"

            provenance = api.explain(schematic, ('symbols[id="resistor"]', "name"))
            shared_symbol = schematic_source.parent / "schematic.sources/symbols/Resistor.toml"
            assert any(
                Path(item.source).resolve() == shared_symbol.resolve() for item in provenance
            )
            assert blocker.attempts == []
            assert not any(
                name == "plaineda.native.capture" or name.startswith("plaineda.native.capture.")
                for name in sys.modules
            )
            """
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(ROOT)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_shared_symbol_model_does_not_import_its_native_adapter(self):
        path = ROOT / "src/plaineda/symbol/model.py"
        self.assertFalse(any(name.startswith("plaineda.native") for name in imports(path)))
