"""Source loading stays portable and resolves declared cross-file owners."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.symbol.source import load_collection, write_collection
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "docs/examples"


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
    def test_registry_loads_sources_without_capture_in_a_fresh_interpreter(self):
        with temporary_directory() as root:
            manifest, shared_symbol = _shared_schematic(root)
            script = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "src"))
from plaineda.application import Context, registry
from plaineda.core.resolution import EMPTY_RESOLVER
app = registry()
context = Context(EMPTY_RESOLVER)
symbol = app.load(Path(sys.argv[1]), context)
schematic = app.load(Path(sys.argv[2]), context)
reading = app.read(schematic, ("symbols[index=0]", "name"))
assert symbol.document.require("units")
assert reading.value == "Resistor"
assert any(origin.source == sys.argv[3] for origin in reading.origins)
assert "plaineda.native.capture.port" not in sys.modules
assert "plaineda.native.capture.runtime" not in sys.modules
"""
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    script,
                    str(EXAMPLES / "symbol/dual-amplifier/symbol.toml"),
                    str(manifest),
                    str(shared_symbol.resolve()),
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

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

        self.assertEqual(caught.exception.diagnostic.code, "SOURCE_NOT_FOUND")
        self.assertIn("Missing.toml", caught.exception.diagnostic.location)


if __name__ == "__main__":
    unittest.main()
