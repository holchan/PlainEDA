from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/analysis/occurrence-contact"


def _copy_fixture(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copytree(FIXTURE, target))


def _validate(path: Path) -> tuple[int, dict[str, object]]:
    command = [sys.executable]
    if sys.flags.optimize:
        command.append("-O")
    command.extend(
        [
            str(ROOT / "plaineda.py"),
            "--_run",
            "--json",
            "validate",
            str(path),
            "--portable",
        ]
    )
    completed = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
    )
    return completed.returncode, json.loads(completed.stdout)


def _source_bytes(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*.toml"))}


def _alternate_schema(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    assert 'schema = "plaineda/project/1"' in source
    path.write_text(
        source.replace('schema = "plaineda/project/1"', "schema    =    'plaineda/project/1'"),
        encoding="utf-8",
        newline="",
    )


def test_project_validation_dispatch_uses_parsed_schema(tmp_path: Path) -> None:
    source_root = _copy_fixture(tmp_path, "project")
    project = source_root / "assembly/project.toml"

    code, original = _validate(project)
    assert code == 0
    assert original["domain"] == "project"
    assert original["valid"] is True
    assert (original["components"], original["nets"]) == (3, 2)

    _alternate_schema(project)
    before = _source_bytes(source_root)
    code, alternate = _validate(project)
    assert code == 0
    assert alternate == original
    assert _source_bytes(source_root) == before


def test_repeated_channel_connectivity_mismatch_survives_both_schema_spellings(
    tmp_path: Path,
) -> None:
    source_root = _copy_fixture(tmp_path, "mismatch")
    schematic = source_root / "assembly/schematic.toml"
    source = schematic.read_text(encoding="utf-8")
    occurrence = '{ path = ["top", "X2", "channel", "R1"], reference = "R201" },'
    edited = (
        '{ path = ["top", "X2", "channel", "R1"], reference = "R201", '
        'pins = [{ pin = "hi", number = "2" }, { pin = "lo", number = "1" }] },'
    )
    assert occurrence in source
    schematic.write_text(source.replace(occurrence, edited), encoding="utf-8", newline="")
    project = source_root / "assembly/project.toml"

    for alternate in (False, True):
        if alternate:
            _alternate_schema(project)
        before = _source_bytes(source_root)
        code, result = _validate(project)
        assert code == 1
        assert result["error"] == "PROJECT_CONNECTIVITY_MISMATCH"
        assert result["location"] == "GND"
        assert "R201.1" in str(result["message"])
        assert "R201.2" in str(result["message"])
        assert _source_bytes(source_root) == before


def test_non_project_schema_comment_keeps_ordinary_validation(tmp_path: Path) -> None:
    package = tmp_path / "commented-footprint"
    shutil.copytree(ROOT / "docs/examples/footprint/blank", package)
    project = package / "footprint.toml"
    with project.open("a", encoding="utf-8", newline="") as stream:
        stream.write('\n# schema = "plaineda/project/1"\n')

    code, result = _validate(project)
    assert code == 0
    assert result["domain"] == "footprint"
    assert result["valid"] is True
    assert result["inputs"]


def test_relocated_toml_only_project_closure_is_read_only(tmp_path: Path) -> None:
    source_root = _copy_fixture(tmp_path / "relocated" / "twice", "design")
    paths = tuple(source_root.rglob("*"))
    assert paths
    assert all(path.is_dir() or path.suffix == ".toml" for path in paths)
    before = _source_bytes(source_root)
    assert len(before) == 18

    code, result = _validate(source_root / "assembly/project.toml")
    assert code == 0
    assert result["domain"] == "project"
    assert result["valid"] is True
    assert _source_bytes(source_root) == before


@pytest.mark.parametrize(
    ("contents", "expected_error"),
    (
        ('schema = "plaineda/project/999"\nname = "Unsupported"\n', "PROJECT_SCHEMA_UNSUPPORTED"),
        ('schema = "plaineda/project/1"\nname = []\n', "PROJECT_NAME_INVALID"),
        ('schema = "plaineda/project/1"\nname = [\n', "INVALID_TOML"),
    ),
)
def test_malformed_project_input_is_refused_at_its_source(
    tmp_path: Path, contents: str, expected_error: str
) -> None:
    source_root = _copy_fixture(tmp_path, expected_error)
    project = source_root / "assembly/project.toml"
    project.write_text(contents, encoding="utf-8", newline="")

    code, result = _validate(project)
    assert code == 1
    assert result["error"] == expected_error
    assert result["location"] == str(project.resolve())
