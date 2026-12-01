"""Board placement diagnostics and explanations follow effective authored fields."""

from __future__ import annotations

import io
import json
import shutil
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from plaineda.board import source
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, loads, sequence, table

ROOT = Path(__file__).resolve().parents[2]
THERMAL = ROOT / "docs/examples/analysis/thermal-power-map/board"
FORMS = ("direct", "inline", "file", "ref", "compose")


def invoke(*arguments):
    with redirect_stdout(io.StringIO()) as output:
        status = main(["--json", *map(str, arguments)])
    return status, json.loads(output.getvalue())


def write(path, document):
    path.write_text(dumps(table(freeze(document))), encoding="utf-8")


def prepare(root, form, point=(10, 5), *, selector="refdes=U1", reverse=False):
    shutil.copytree(THERMAL, root, dirs_exist_ok=True)
    manifest = root / "board.toml"
    child = root / "board.sources/placement.toml"
    placement = loads(child.read_text(encoding="utf-8"))
    rows = sequence(placement.require("components"))
    if form != "compose":
        rows = (table(rows[0]).with_field("at", point), *rows[1:])
    if reverse:
        rows = tuple(reversed(rows))
    placement = placement.with_field("components", rows)
    write(child, placement)
    target = "board.sources/placement.toml"
    if form == "direct":
        relationship = placement
    elif form == "inline":
        relationship = {"inline": placement}
    elif form in {"file", "ref"}:
        relationship = {form: target}
    else:
        relationship = {
            "compose": (
                {"source": target},
                {"set": {f"components[{selector}].at": point}},
            )
        }
    write(
        manifest,
        loads(manifest.read_text(encoding="utf-8")).with_field(
            "placement", table(freeze(relationship))
        ),
    )
    return manifest, child


def input_bytes(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("form", FORMS)
def test_valid_forms_keep_thermal_digest_and_position(tmp_path, form):
    expected = source.load(THERMAL / "board.toml")
    manifest, _ = prepare(tmp_path, form)
    before = input_bytes(tmp_path)
    actual = source.load(manifest)
    assert actual.semantic_digest == expected.semantic_digest
    u1 = next(row for row in actual.value.placement.components if row.refdes == "U1")
    assert (u1.at.x, u1.at.y) == (10, 5)
    status, reply = invoke("validate", manifest)
    assert status == 0, reply
    assert input_bytes(tmp_path) == before


@pytest.mark.parametrize("form", FORMS)
def test_invalid_point_locates_effective_declaration(tmp_path, form):
    manifest, child = prepare(tmp_path, form, (10,))
    before = input_bytes(tmp_path)
    status, reply = invoke("validate", manifest)
    assert status == 1, reply
    assert reply["error"] == "BOARD_INVALID_POINT"
    supplying = child if form in {"file", "ref"} else manifest
    assert reply["location"].startswith(str(supplying.resolve()) + ": ")
    field = reply["location"].split(": ", 1)[1]
    if form == "compose":
        assert field == 'placement.compose[index=1].set."components[refdes=U1].at"'
        assert source.load(THERMAL / "board.toml").value.placement.components[0].at.x == 10
    else:
        prefix = (
            "placement." if form == "direct" else "placement.inline." if form == "inline" else ""
        )
        assert field == prefix + 'components[refdes="U1"].at'
    assert input_bytes(tmp_path) == before


@pytest.mark.parametrize("query", ("refdes=U1", "index=0"))
@pytest.mark.parametrize("assignment", ("refdes=U1", 'refdes="U1"'))
def test_composed_why_binds_displayed_row_by_component_identity(tmp_path, query, assignment):
    # Authored order differs from inspection order; displayed row zero still selects U1.
    manifest, child = prepare(tmp_path, "compose", (11, 5), selector=assignment, reverse=True)
    before = input_bytes(tmp_path)
    status, reply = invoke("why", manifest, f"placement.components[{query}].at")
    assert status == 0, reply
    assert reply["value"] == [11, 5]
    effective = reply["origins"][-1]
    assert effective["category"] == "compose-edit"
    assert effective["source"] == str(manifest.resolve())
    assert effective["operation"] == 1
    assert effective["field"] == f"components[{assignment}].at"
    assert any(
        origin.get("source") == str(child.resolve())
        and "components[" in origin["field"]
        and origin["field"].endswith(".at")
        for origin in reply["origins"][:-1]
    )
    base = loads(child.read_text(encoding="utf-8"))
    original = next(
        table(row)
        for row in sequence(base.require("components"))
        if table(row).get("refdes") == "U1"
    )
    assert original.require("at") == (10, 5)
    assert input_bytes(tmp_path) == before


@pytest.mark.parametrize(
    "wrapper",
    (
        {"file": "board.sources/placement.toml", "ref": "board.sources/placement.toml"},
        {"file": "board.sources/placement.toml", "components": ()},
        {"compose": ({"source": "board.sources/placement.toml"},), "components": ()},
    ),
)
def test_invalid_wrapper_locates_declaring_placement(tmp_path, wrapper):
    manifest, _ = prepare(tmp_path, "file")
    write(
        manifest,
        loads(manifest.read_text(encoding="utf-8")).with_field("placement", table(freeze(wrapper))),
    )
    before = input_bytes(tmp_path)
    status, reply = invoke("validate", manifest)
    assert status == 1, reply
    assert reply["error"] == "INVALID_SOURCE"
    assert reply["location"] == f"{manifest.resolve()}: placement"
    assert input_bytes(tmp_path) == before


@pytest.mark.parametrize("form", ("file", "ref"))
@pytest.mark.parametrize("failure", ("missing", "schema"))
def test_dependency_diagnostics_keep_the_selected_target(tmp_path, form, failure):
    manifest, child = prepare(tmp_path, form)
    target = tmp_path / "missing.toml" if failure == "missing" else child
    wrapper = {form: target.relative_to(tmp_path).as_posix()}
    if failure == "schema":
        wrapper["schema"] = "plaineda/board-routing/1"
    write(
        manifest,
        loads(manifest.read_text(encoding="utf-8")).with_field("placement", table(freeze(wrapper))),
    )
    before = input_bytes(tmp_path)
    status, reply = invoke("validate", manifest)
    assert status == 1, reply
    assert reply["error"] == (
        "SOURCE_NOT_FOUND" if failure == "missing" else "SOURCE_DOMAIN_MISMATCH"
    )
    assert reply["location"] == str(target.resolve())
    assert input_bytes(tmp_path) == before


def test_point_decode_without_source_keeps_semantic_field(tmp_path):
    manifest, child = prepare(tmp_path, "file", (10,))
    document = loads(manifest.read_text(encoding="utf-8")).with_field(
        "placement", loads(child.read_text(encoding="utf-8"))
    )
    with pytest.raises(PlainEDAError) as caught:
        source.from_data(document.without("footprints"))
    assert caught.value.diagnostic.code == "BOARD_INVALID_POINT"
    assert caught.value.diagnostic.location == 'placement.components[refdes="U1"].at'


@pytest.mark.parametrize("query", ("refdes=U10", "index=1"))
def test_other_component_does_not_borrow_u1_assignment(tmp_path, query):
    manifest, child = prepare(tmp_path, "compose", (11, 5), reverse=True)
    status, reply = invoke("why", manifest, f"placement.components[{query}].at")
    assert status == 0, reply
    assert reply["value"] == [20, 8]
    assert all(origin["category"] != "compose-edit" for origin in reply["origins"])
    assert reply["origins"][-1]["source"] == str(child.resolve())


def test_indexed_compose_assignment_remains_refused(tmp_path):
    manifest, _ = prepare(tmp_path, "compose", (11, 5), selector="index=0")
    status, reply = invoke("validate", manifest)
    assert status == 1, reply
    assert reply["error"] == "COMPOSITION_SELECTOR_UNSUPPORTED"


@pytest.mark.parametrize("external", (False, True))
@pytest.mark.parametrize("whole_collection", (False, True))
def test_invalid_composed_point_locates_actual_assignment_scope(
    tmp_path, external, whole_collection
):
    manifest, child = prepare(tmp_path, "compose", (10,))
    declaration = table(loads(manifest.read_text(encoding="utf-8")).require("placement"))
    field = "components[refdes=U1].at"
    if whole_collection:
        components = sequence(loads(child.read_text(encoding="utf-8")).require("components"))
        components = (table(components[0]).with_field("at", (10,)), *components[1:])
        field = "components"
        declaration = table(
            freeze(
                {
                    "compose": (
                        {"source": "board.sources/placement.toml"},
                        {"set": {field: components}},
                    )
                }
            )
        )
    supplier = manifest
    prefix = "placement."
    if external:
        supplier = tmp_path / "composed.toml"
        write(supplier, declaration)
        declaration = table(freeze({"file": "composed.toml"}))
        prefix = ""
    write(
        manifest, loads(manifest.read_text(encoding="utf-8")).with_field("placement", declaration)
    )
    before = input_bytes(tmp_path)
    status, reply = invoke("validate", manifest)
    assert status == 1, reply
    assert reply["error"] == "BOARD_INVALID_POINT"
    assert reply["location"] == f'{supplier.resolve()}: {prefix}compose[index=1].set."{field}"'
    assert input_bytes(tmp_path) == before
