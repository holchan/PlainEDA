"""Board member publication validates final paths and preserves concurrent edits."""

from __future__ import annotations

import json
import shutil
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

from plaineda.board.source import load as load_board
from plaineda.cli import main
from plaineda.commands import convert
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import Publication

ROOT = Path(__file__).resolve().parents[2]


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


@pytest.fixture
def package(tmp_path):
    root = tmp_path / "board"
    shutil.copytree(ROOT / "docs/examples/board/two-components-routed", root)
    (root / "note.txt").write_bytes(b"unrelated note")
    (root / "unrelated.toml").write_bytes(b"invalid TOML [ leave untouched")
    (root / "empty").mkdir()
    return root


def invoke(root):
    output = StringIO()
    with redirect_stdout(output):
        status = main(
            ["convert", str(root / "board.toml"), "--unit", "um", "--json"], checkout=ROOT
        )
    return status, json.loads(output.getvalue())


def files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "failure", ["member", "final_readback", "input", "new_input", "published_edit"]
)
def test_member_group_failure_guards_and_rollback(package, tmp_path, monkeypatch, failure):
    before = files(package)
    identity = package.stat().st_ino
    commit = Publication.commit
    read = convert.board_source.load
    calls = []
    edited = package / "note.txt"

    def publish(publication, *args, **kwargs):
        nonlocal edited
        calls.append(publication.destination)
        if failure == "member" and len(calls) == 2:
            raise PermissionError("member cannot be replaced")
        if failure in {"input", "new_input"} and len(calls) == 2:
            if failure == "new_input":
                edited = package / "new-editor.txt"
            edited.write_bytes(b"concurrent input")
        result = commit(publication, *args, **kwargs)
        if failure == "published_edit" and len(calls) == 1:
            edited = publication.destination
            edited.write_bytes(edited.read_bytes() + b"\n# concurrent editor\n")
        return result

    def reload(path, *args, **kwargs):
        if failure == "final_readback" and Path(path) == package / "board.toml" and calls:
            raise PlainEDAError("FINAL_READBACK_REFUSED", "Complete final Board cannot reopen")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Publication, "commit", publish)
    monkeypatch.setattr(convert.board_source, "load", reload)
    status, reply = invoke(package)
    require(status == 1, reply)
    require(package.stat().st_ino == identity and (package / "empty").is_dir(), reply)
    require(
        not list((tmp_path / ".plaineda-conversion-reports").glob("*.toml")),
        "Failed group left a committed report",
    )
    if failure in {"member", "final_readback"}:
        require(files(package) == before, "Rollback did not preserve every prior file")
        require(read(package / "board.toml").value.units.name == "mm", "Prior Board did not reopen")
    elif failure in {"input", "new_input"}:
        require(edited.read_bytes() == b"concurrent input", "Input guard erased editor bytes")
        require(
            {k: v for k, v in files(package).items() if k != edited.name}
            == {k: v for k, v in before.items() if k != edited.name},
            "Input failure changed Board",
        )
    else:
        require(edited.read_bytes().endswith(b"# concurrent editor\n"), "Rollback erased editor")
        require(reply["error"] == "ROLLBACK_CONFLICT" and "recover " in reply["remedy"], reply)


def test_changed_grid_retains_owned_routing_path_and_unchanged_declarations(package):
    routing = package / "layout/power-traces.toml"
    routing.parent.mkdir()
    (package / "board.sources/routing.toml").rename(routing)
    manifest = package / "board.toml"
    manifest.write_bytes(
        manifest.read_bytes().replace(b"board.sources/routing.toml", b"layout/power-traces.toml")
    )
    logical = package / "board.sources/logical.toml"
    logical.write_bytes(b"# preserve authored logical comment\n" + logical.read_bytes())
    original_logical = logical.read_bytes()
    status, reply = invoke(package)
    require(status == 0, reply)
    require(b"layout/power-traces.toml" in manifest.read_bytes(), "Owned routing path changed")
    require(logical.read_bytes() == original_logical, "Unchanged logical bytes changed")
    require(load_board(manifest).value.units.name == "um", "Converted Board did not reopen")
