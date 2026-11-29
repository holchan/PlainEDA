"""Source loading stays portable and resolves declared cross-file owners."""

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from plaineda.application import Context, capture_project, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_graph import SourceGraph
from plaineda.symbol.source import load_collection, write_collection
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "docs/examples"


def _cli_without_capture(*arguments: str) -> subprocess.CompletedProcess[str]:
    script = """
import importlib.abc
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "src"))

class RefuseCapture(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "plaineda.native.capture" or fullname.startswith("plaineda.native.capture."):
            raise AssertionError(f"Source operation imported {fullname}")

sys.meta_path.insert(0, RefuseCapture())
from plaineda.cli import main
raise SystemExit(main(sys.argv[1:]))
"""
    return subprocess.run(
        [sys.executable, "-c", script, "--json", *arguments],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _shared_schematic(root: Path) -> tuple[Path, Path]:
    bundle = root / "bundle"
    schematic = bundle / "schematic"
    shutil.copytree(EXAMPLES / "schematic/two-channels", schematic)
    shared = bundle / "shared"
    shared.mkdir()
    symbol = schematic / "schematic.sources/symbols/Resistor.toml"
    shared_symbol = shared / "Resistor.toml"
    shutil.copyfile(symbol, shared_symbol)
    manifest = schematic / "schematic.toml"
    authored = manifest.read_text(encoding="utf-8")
    owned = 'file = "schematic.sources/symbols/Resistor.toml"'
    if authored.count(owned) != 1:
        raise AssertionError("Expected one Resistor source declaration.")
    manifest.write_text(
        authored.replace(owned, 'ref = "../shared/Resistor.toml"'),
        encoding="utf-8",
        newline="\n",
    )
    return manifest, shared_symbol


class CaptureSourceBoundaryTests(unittest.TestCase):
    def test_cli_validates_sources_with_capture_imports_blocked_in_a_fresh_interpreter(self):
        with temporary_directory() as root:
            manifest, _ = _shared_schematic(root)
            for source in (EXAMPLES / "symbol/dual-amplifier/symbol.toml", manifest):
                with self.subTest(source=source):
                    result = _cli_without_capture("validate", str(source))
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertTrue(json.loads(result.stdout)["valid"])

    def test_symbol_source_writer_reloads_split_normal_convert_views(self):
        value = load_collection(EXAMPLES / "symbol/dual-amplifier/symbol.toml").value
        with temporary_directory() as root:
            destination = write_collection(value, root / "collection.toml")
            restored = load_collection(destination).value

        self.assertEqual(restored, value)
        self.assertEqual(
            tuple(view.name for view in restored.symbols[0].units[0].views),
            ("normal", "convert"),
        )
        self.assertEqual(
            restored.symbols[0].mappings[0].numbers,
            ((0, "3"), (1, "2"), (2, "1")),
        )

    def test_project_captures_schematic_closure_on_the_callers_guarded_graph(self):
        with temporary_directory() as root:
            shutil.copytree(
                ROOT / "tests/fixtures/analysis/occurrence-contact", root, dirs_exist_ok=True
            )
            project = root / "assembly/project.toml"
            result = _cli_without_capture("validate", str(project), "--portable")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(json.loads(result.stdout)["valid"])
            graph = SourceGraph(portable=True)
            captured = capture_project(project, graph)
            self.assertTrue(captured.report.require("valid"))
            snapshot = graph.snapshot()
            for name in ("schematic.toml", "channel.toml", "resistor.toml"):
                with self.subTest(input=name):
                    path = root / "assembly" / name
                    original = path.read_bytes()
                    path.write_bytes(original + b"\n# concurrent source edit\n")
                    with self.assertRaises(PlainEDAError) as caught:
                        snapshot.verify()
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                    self.assertIn(str(path.resolve()), caught.exception.diagnostic.location)
                    path.write_bytes(original)
                    snapshot.verify()

    def test_shared_symbol_reference_and_owner_survive_relocation(self):
        with temporary_directory() as root:
            manifest, shared_symbol = _shared_schematic(root)
            moved = root / "moved"
            shutil.copytree(manifest.parent.parent, moved)
            relocated_manifest = moved / "schematic/schematic.toml"
            relocated_symbol = moved / "shared/Resistor.toml"
            app = registry()
            context = Context(EMPTY_RESOLVER)
            original = app.load(manifest, context)
            relocated = app.load(relocated_manifest, context)
            original_reading = app.read(original, ("symbols[index=0]", "name"))
            relocated_reading = app.read(relocated, ("symbols[index=0]", "name"))
            manifest.parent.parent.rename(root / "unavailable")
            result = _cli_without_capture("why", str(relocated_manifest), "symbols[index=0].name")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            explanation = json.loads(result.stdout)
            self.assertEqual(explanation["value"], "Resistor")
            self.assertEqual(explanation["origins"][0]["category"], "shared-ref")
            self.assertEqual(
                explanation["origins"][0]["source"], str(relocated_symbol.resolve())
            )

        self.assertEqual(relocated.document, original.document)
        self.assertEqual(original_reading.value, relocated_reading.value)
        self.assertEqual(original_reading.origins[0].category, "shared-ref")
        self.assertEqual(relocated_reading.origins[0].source, str(relocated_symbol.resolve()))
        self.assertEqual(original_reading.origins[0].source, str(shared_symbol.resolve()))
        symbol = table(sequence(relocated.document.require("symbols"))[0])
        mapping = table(sequence(symbol.require("mappings"))[0])
        self.assertEqual(
            tuple(
                (table(row).require("position"), table(row).require("number"))
                for row in sequence(mapping.require("numbers"))
            ),
            ((0, "1"), (1, "2")),
        )

    def test_dangling_split_unit_fails_while_loading_its_declaration(self):
        with temporary_directory() as root:
            package = root / "symbol"
            shutil.copytree(EXAMPLES / "symbol/dual-amplifier", package)
            manifest = package / "symbol.toml"
            authored = manifest.read_text(encoding="utf-8")
            declared = 'file = "symbol.sources/units/A.toml"'
            self.assertEqual(authored.count(declared), 1)
            manifest.write_text(
                authored.replace(declared, 'file = "symbol.sources/units/Missing.toml"'),
                encoding="utf-8",
                newline="\n",
            )
            with self.assertRaises(PlainEDAError) as caught:
                load_collection(manifest)
            result = _cli_without_capture("validate", str(manifest))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SOURCE_NOT_FOUND", result.stdout)
            self.assertIn("symbol.sources", result.stdout)
            self.assertIn("Missing.toml", result.stdout)

        self.assertEqual(caught.exception.diagnostic.code, "SOURCE_NOT_FOUND")
        self.assertIn("Missing.toml", caught.exception.diagnostic.location)


if __name__ == "__main__":
    unittest.main()
