"""Same-grid Board conversion keeps the authored editable package."""

from __future__ import annotations

import json
import shutil
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from plaineda.board.source import load as load_board
from plaineda.cli import main
from plaineda.commands import convert as conversion
from plaineda.core.document import load, table

ROOT = Path(__file__).resolve().parents[2]
ROUTING = "layout/power-traces.toml"
WIDTH = "routing.routes[index=0].segments[index=1].width"


def invoke(*arguments):
    output = StringIO()
    with redirect_stdout(output):
        status = main([*map(str, arguments), "--json"], checkout=ROOT)
    return status, json.loads(output.getvalue())


def tree(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


@pytest.fixture
def package(tmp_path):
    root = tmp_path / "source"
    shutil.copytree(ROOT / "docs/examples/board/two-components-routed", root)
    routing = root / ROUTING
    routing.parent.mkdir()
    (root / "board.sources/routing.toml").rename(routing)
    routing.write_bytes(
        routing.read_bytes().replace(b"width = 0.25", b"# Explicit teaching width\nwidth = 0.25")
    )
    manifest = root / "board.toml"
    manifest.write_bytes(
        manifest.read_bytes().replace(b"board.sources/routing.toml", ROUTING.encode())
    )
    (root / "fabrication-note.txt").write_bytes(b"Keep this fabrication note.\r\n")
    (root / "fabrication/empty").mkdir(parents=True)
    return root


@pytest.mark.parametrize("in_place", [False, True])
def test_same_grid_keeps_layout_bytes_and_live_original_width(package, tmp_path, in_place):
    before = tree(package)
    identities = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in package.rglob("*")}
    destination = package if in_place else tmp_path / "copy/deeper/board"
    options = [] if in_place else ["--output", destination]
    status, reply = invoke(
        "convert", package / "board.toml", "--unit", "mm", "--accuracy", "4", *options
    )
    assert status == 0, reply
    assert reply["converted_fields"] == reply["quantized_fields"] == 0
    assert Path(reply["report"]).is_file()
    assert tree(package) == before
    if in_place:
        assert {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in identities} == identities
    assert tree(destination) == before
    manifest = destination / "board.toml"
    assert table(load(manifest).require("routing")).require("file") == ROUTING
    assert (destination / "fabrication/empty").is_dir()
    assert load_board(manifest).value.units.name == "mm"
    status, reply = invoke("validate", manifest, "--portable")
    assert status == 0, reply

    routing = destination / ROUTING
    routing.write_bytes(routing.read_bytes().replace(b"width = 0.25", b"width = 0.26"))
    status, reply = invoke("why", manifest, WIDTH)
    assert status == 0, reply
    assert reply["value"] == 0.26
    assert Path(reply["origins"][0]["source"]) == routing
    baseline = tmp_path / "baseline"
    shutil.copytree(package, baseline)
    (baseline / ROUTING).write_bytes(before[ROUTING])
    status, reply = invoke("diff", baseline / "board.toml", manifest)
    assert status == 2, reply
    assert "segments[1].width" in json.dumps(reply)
    assert "0.26" in json.dumps(reply)
    routing.write_bytes(routing.read_bytes().replace(b"width = 0.26", b"width = -0.26"))
    status, reply = invoke("validate", manifest, "--portable")
    assert status == 1, reply
    assert reply["error"] == "BOARD_INVALID_NUMBER"
    assert reply["message"] == "segment width must be positive."
    if not in_place:
        assert tree(package) == before


@pytest.mark.parametrize("target", ["existing", "inside", "same"])
def test_same_grid_destination_controls_preserve_inputs(package, tmp_path, target):
    before = tree(package)
    destination = {"existing": tmp_path / "existing", "inside": package / "copy", "same": package}[
        target
    ]
    if target == "existing":
        destination.mkdir()
        (destination / "keep.txt").write_bytes(b"original destination")
    status, reply = invoke(
        "convert", package / "board.toml", "--accuracy", "4", "--output", destination
    )
    assert status == 1, reply
    assert reply["error"] == (
        "DESTINATION_EXISTS" if target == "existing" else "OUTPUT_OVERLAPS_INPUT"
    )
    assert tree(package) == before
    if target == "existing":
        assert (destination / "keep.txt").read_bytes() == b"original destination"


@pytest.mark.parametrize("in_place", [False, True])
def test_same_grid_shared_ref_keeps_owner_and_future_edits(package, tmp_path, in_place):
    shared = tmp_path / "shared.toml"
    shared.write_bytes((package / ROUTING).read_bytes())
    manifest = package / "board.toml"
    manifest.write_bytes(
        manifest.read_bytes().replace(f'file = "{ROUTING}"'.encode(), b'ref = "../shared.toml"')
    )
    before = tree(package)
    destination = package if in_place else tmp_path / "copies/deeper/board"
    options = [] if in_place else ["--output", destination]
    status, reply = invoke("convert", manifest, "--accuracy", "4", *options)
    assert status == 0, reply
    assert tree(package) == before
    relationship = table(load(destination / "board.toml").require("routing"))
    assert relationship.get("file") is None
    assert (destination / relationship.require("ref")).resolve() == shared
    shared.write_bytes(shared.read_bytes().replace(b"width = 0.25", b"width = 0.26"))
    status, reply = invoke("why", destination / "board.toml", WIDTH)
    assert status == 0, reply
    assert reply["value"] == 0.26
    assert Path(reply["origins"][0]["source"]) == shared


@pytest.mark.parametrize("in_place", [False, True])
@pytest.mark.parametrize("mutation", ["candidate", "input"])
def test_same_grid_guards_staged_model_and_input_snapshot(package, tmp_path, in_place, mutation):
    before = tree(package)
    destination = package if in_place else tmp_path / "converted"
    options = [] if in_place else ["--output", destination]
    preserve = conversion._preserve_unrelated_files

    def change_after_staging(source, candidate, snapshot, manifest):
        preserve(source, candidate, snapshot, manifest)
        selected = candidate if mutation == "candidate" else source
        path = selected / ROUTING
        path.write_bytes(path.read_bytes().replace(b"width = 0.25", b"width = 0.26"))

    with patch.object(conversion, "_preserve_unrelated_files", change_after_staging):
        status, reply = invoke("convert", package / "board.toml", "--accuracy", "4", *options)
    assert status == 1, reply
    assert reply["error"] == (
        "CONVERSION_VALIDATION_FAILED" if mutation == "candidate" else "INPUT_CHANGED"
    )
    if mutation == "candidate":
        assert tree(package) == before
    else:
        assert b"width = 0.26" in (package / ROUTING).read_bytes()
    if not in_place:
        assert not destination.exists()
    assert not list((tmp_path / ".plaineda-conversion-reports").glob("*.toml"))


@pytest.mark.parametrize("timing", ["before", "after"])
def test_same_grid_in_place_guards_inputs_through_report_commit(package, tmp_path, timing):
    commit = conversion.Publication.commit
    note = package / "fabrication-note.txt"

    def edit_at_commit(publication, *args, **kwargs):
        if timing == "before":
            note.write_bytes(b"concurrent author edit")
        result = commit(publication, *args, **kwargs)
        if timing == "after":
            note.write_bytes(b"concurrent author edit")
        return result

    with patch.object(conversion.Publication, "commit", edit_at_commit):
        status, reply = invoke("convert", package / "board.toml", "--accuracy", "4")
    assert status == 1, reply
    assert reply["error"] == "INPUT_CHANGED"
    assert note.read_bytes() == b"concurrent author edit"
    assert not list((tmp_path / ".plaineda-conversion-reports").glob("*.toml"))
