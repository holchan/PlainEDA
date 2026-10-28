"""Native DRA/BRD no-op technology exports have stable structural XML."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine as board_engine
from plaineda.board.source import blank as blank_board
from plaineda.board.source import from_data as board_from_data
from plaineda.board.source import write_source as write_board_source
from plaineda.core.transactions import content_digest
from plaineda.footprint.package import read as read_footprint
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.build import build as build_footprint
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.session import session
from tests.fixtures.legacy_footprint import create as create_footprint
from tests.fixtures.techfile_xml import stable_snapshot, structural_diff


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def export_techfile(
    test: unittest.TestCase, runtime: Runtime, source: Path, directory: Path, name: str
) -> Path:
    """Export a private same-basename copy, retaining logs and guarding source."""
    directory.mkdir(parents=True)
    source_guard = content_digest(source)
    native_copy = directory / name
    shutil.copyfile(source, native_copy)
    target = directory / "technology.tcf"
    command = [
        str(runtime.root / "tools" / "bin" / "techfile.exe"),
        "-w",
        str(native_copy),
        str(target),
    ]
    environment = runtime.environment(directory)
    with session(runtime.root, runtime.timeout):
        result = subprocess.run(
            command,
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            timeout=runtime.timeout,
            check=False,
        )
    test.assertEqual(result.returncode, 0, msg=f"{result.stdout}\n{result.stderr}")
    test.assertTrue(target.is_file(), msg=f"Missing TCF output; stdout={result.stdout!r}")
    test.assertTrue((directory / "techfile.log").is_file())
    test.assertEqual(content_digest(source), source_guard)
    (directory / "export-result.json").write_text(
        json.dumps(
            {
                "command": command,
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "source": str(source),
                "source_content_digest": source_guard,
                "native_copy_sha256": sha256(native_copy),
                "tcf_sha256": sha256(target),
                "techfile_log_sha256": sha256(directory / "techfile.log"),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return target


def mutate_exported_value(source: Path, destination: Path) -> tuple[str, tuple[str, ...]]:
    """Prove value changes remain visible without changing the native fixture."""
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    root = ET.fromstring(source.read_bytes(), parser=parser)
    selected: tuple[str, ET.Element] | None = None
    for attribute in root.iter():
        if not isinstance(attribute.tag, str) or attribute.tag.rsplit("}", 1)[-1] != "attribute":
            continue
        name = attribute.attrib.get("Name")
        value = next(
            (
                node
                for node in attribute.iter()
                if isinstance(node.tag, str)
                and node.tag.rsplit("}", 1)[-1] == "value"
                and "Value" in node.attrib
            ),
            None,
        )
        if name and value is not None:
            selected = name, value
            break
    if selected is None:
        raise AssertionError(f"No named value record exists in {source}")
    name, value = selected
    value.attrib["Value"] += "-OPS-TASK-0022"
    changed = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    destination.write_bytes(changed)
    return name, structural_diff(source.read_bytes(), changed)


@unittest.skipUnless(
    os.environ.get("PLAINEDA_NATIVE_TESTS") == "1",
    "Set PLAINEDA_NATIVE_TESTS=1 to launch isolated Allegro sessions.",
)
class TechfileNoopTests(unittest.TestCase):
    def test_dra_and_board_source_only_generations_have_empty_techfile_diff(self):
        root = ROOT / ".plaineda/native-tests" / f"task22-{uuid4()}"
        print(f"DRA/BRD no-op techfile evidence: {root}", flush=True)
        root.mkdir(parents=True)
        runtime = Runtime.discover(timeout=120)

        # Footprint: two independent builds from the same public source package.
        package_root = root / "footprint-authored"
        package_root.parent.mkdir(parents=True, exist_ok=True)
        create_footprint(package_root, "Techfile no-op", root / "footprint-state")
        footprint_source_guard = content_digest(package_root)
        (root / "dra-generation-1").mkdir()
        dra_first = build_footprint(
            read_footprint(package_root),
            root / "dra-generation-1" / "same.dra",
            root / "footprint-state",
            runtime,
        )
        dra_first_guard = content_digest(dra_first.output)
        (root / "dra-generation-2").mkdir()
        dra_second = build_footprint(
            read_footprint(package_root),
            root / "dra-generation-2" / "same.dra",
            root / "footprint-state",
            runtime,
        )
        self.assertEqual(dra_first.semantic_digest, dra_second.semantic_digest)
        dra_one_tcf = export_techfile(
            self, runtime, dra_first.output, root / "export-dra-1", "same.dra"
        )
        dra_two_tcf = export_techfile(
            self, runtime, dra_second.output, root / "export-dra-2", "same.dra"
        )
        dra_diff = structural_diff(dra_one_tcf.read_bytes(), dra_two_tcf.read_bytes())
        self.assertEqual(dra_diff, ())
        self.assertEqual(content_digest(dra_first.output), dra_first_guard)
        self.assertEqual(content_digest(package_root), footprint_source_guard)

        # Board: two independent builds from the same public source package.
        (root / "board-authored").mkdir()
        board_source = write_board_source(
            board_from_data(blank_board("Techfile no-op board", "techfile-noop-board")),
            root / "board-authored" / "board.toml",
        )
        board_source_guard = content_digest(board_source.parent)
        board_port = AllegroBoardPort(runtime)
        (root / "brd-generation-1").mkdir()
        brd_first = board_engine.build(
            board_source, root / "brd-generation-1" / "same.brd", root / "board-state", board_port
        )
        brd_first_guard = content_digest(brd_first)
        (root / "brd-generation-2").mkdir()
        brd_second = board_engine.build(
            board_source,
            root / "brd-generation-2" / "same.brd",
            root / "board-state",
            board_port,
        )
        brd_second_guard = content_digest(brd_second)
        brd_one_tcf = export_techfile(
            self, runtime, brd_first, root / "export-brd-1", "same.brd"
        )
        brd_two_tcf = export_techfile(
            self, runtime, brd_second, root / "export-brd-2", "same.brd"
        )
        brd_diff = structural_diff(brd_one_tcf.read_bytes(), brd_two_tcf.read_bytes())
        self.assertEqual(brd_diff, ())
        self.assertEqual(content_digest(brd_first), brd_first_guard)
        self.assertEqual(content_digest(brd_second), brd_second_guard)
        self.assertEqual(content_digest(board_source.parent), board_source_guard)

        dra_mutated_path = root / "dra-mutated.tcf"
        dra_mutated_name, dra_mutation_diff = mutate_exported_value(dra_one_tcf, dra_mutated_path)
        self.assertEqual(len(dra_mutation_diff), 1)
        self.assertIn(f'attribute[@Name="{dra_mutated_name}"]', dra_mutation_diff[0])
        self.assertIn("value[0]", dra_mutation_diff[0])
        brd_mutated_path = root / "brd-mutated.tcf"
        brd_mutated_name, brd_mutation_diff = mutate_exported_value(brd_one_tcf, brd_mutated_path)
        self.assertEqual(len(brd_mutation_diff), 1)
        self.assertIn(f'attribute[@Name="{brd_mutated_name}"]', brd_mutation_diff[0])
        self.assertIn("value[0]", brd_mutation_diff[0])

        comparison = {
            "profile": "Allegro 25.1 S010",
            "export_command": "techfile.exe -w <layout> <new_techfile>",
            "comparison": (
                "Lossless structural XML comparison; normalize only uniquely named attribute order "
                "and element-only indentation."
            ),
            "dra": {
                "generation_1": str(dra_one_tcf),
                "generation_2": str(dra_two_tcf),
                "generation_1_tcf_sha256": sha256(dra_one_tcf),
                "generation_2_tcf_sha256": sha256(dra_two_tcf),
                "stable_snapshot_sha256_generation_1": hashlib.sha256(
                    repr(stable_snapshot(dra_one_tcf.read_bytes())).encode("utf-8")
                ).hexdigest(),
                "stable_snapshot_sha256_generation_2": hashlib.sha256(
                    repr(stable_snapshot(dra_two_tcf.read_bytes())).encode("utf-8")
                ).hexdigest(),
                "diff_paths": list(dra_diff),
                "mutation_adversary": {
                    "attribute_name": dra_mutated_name,
                    "diff_paths": list(dra_mutation_diff),
                    "tcf": str(dra_mutated_path),
                },
                "native_input_guard": dra_first_guard,
                "public_source_guard": footprint_source_guard,
            },
            "brd": {
                "generation_1": str(brd_one_tcf),
                "generation_2": str(brd_two_tcf),
                "generation_1_tcf_sha256": sha256(brd_one_tcf),
                "generation_2_tcf_sha256": sha256(brd_two_tcf),
                "stable_snapshot_sha256_generation_1": hashlib.sha256(
                    repr(stable_snapshot(brd_one_tcf.read_bytes())).encode("utf-8")
                ).hexdigest(),
                "stable_snapshot_sha256_generation_2": hashlib.sha256(
                    repr(stable_snapshot(brd_two_tcf.read_bytes())).encode("utf-8")
                ).hexdigest(),
                "diff_paths": list(brd_diff),
                "mutation_adversary": {
                    "attribute_name": brd_mutated_name,
                    "diff_paths": list(brd_mutation_diff),
                    "tcf": str(brd_mutated_path),
                },
                "generation_1_native_guard": brd_first_guard,
                "generation_2_native_guard": brd_second_guard,
                "public_source_guard": board_source_guard,
            },
            "task7": "REVIEW",
            "acceptance_statuses_changed": False,
            "release_state": "RELEASE_HOLD",
        }
        (root / "comparison.json").write_text(
            json.dumps(comparison, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    unittest.main()
