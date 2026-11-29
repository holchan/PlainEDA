"""Graphic provenance follows authored rows and declared view ownership."""

from copy import deepcopy
from pathlib import Path

import pytest

from plaineda.application import Context, registry
from plaineda.core.composition import field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.resolution import EMPTY_RESOLVER


def write(path: Path, document: object) -> Path:
    path.write_text(dumps(table(freeze(document))), encoding="utf-8")
    return path


def scene(grouped: bool = False) -> dict[str, object]:
    rows = [
        {"id": "other", "geometry": {"type": "line", "start": [9, 7], "end": [11, 7]}, "width": 2},
        {
            "id": "target",
            "geometry": {"type": "rectangle", "minimum": [3, 5], "maximum": [6, 8]},
            "width": 2,
        },
    ]
    return (
        {"groups": [{"name": "Glyph", "at": [100, 100], "graphics": rows}]}
        if grouped
        else {"graphics": rows}
    )


def query(grouped: bool, view: str = "normal", index: int = 1) -> tuple[str, ...]:
    prefix = f"views[name={view}]."
    if grouped:
        prefix += "groups[index=0]."
    return field_path(prefix + f"graphics[index={index}].width")


@pytest.mark.parametrize("grouped", (False, True))
def test_equal_compose_graphic_edit_reports_authored_owner_and_isolated_change(tmp_path, grouped):
    base = write(
        tmp_path / "base.toml", {"schema": "plaineda/symbol-unit/1", "id": "main", **scene(grouped)}
    )
    prefix = "groups[name=Glyph]." if grouped else ""
    local = write(
        tmp_path / "local.toml",
        {
            "compose": [
                {"source": "base.toml"},
                {"set": {prefix + "graphics[other].width": 2}},
                {"set": {prefix + "graphics[target].width": 2}},
            ]
        },
    )
    value = registry().load(local, Context(EMPTY_RESOLVER), portable=True)
    selected = registry()
    before = {item.path: item.path.read_bytes() for item in value.snapshot.inputs}
    result = selected.explain(value, query(grouped))[-1]
    assert result.category == "compose-edit"
    assert result.source == str(local)
    assert result.operation == 2
    assert result.field == field_path(prefix + "graphics[target].width")
    assert lookup(value.display, query(grouped)) == 2
    assert {path: path.read_bytes() for path in before} == before
    value.snapshot.verify()

    literal = load(local)
    operations = list(sequence(literal.require("compose")))
    edit = table(operations[2]).with_field(
        "set", table(freeze({prefix + "graphics[target].width": 7}))
    )
    write(local, literal.with_field("compose", (operations[0], operations[1], edit)))
    with pytest.raises(PlainEDAError) as error:
        selected.explain(value, query(grouped))
    assert error.value.diagnostic.code == "INPUT_CHANGED"
    changed = selected.load(local, Context(EMPTY_RESOLVER), portable=True)
    assert lookup(changed.display, query(grouped)) == 7
    sibling = query(grouped)[:-2] + field_path("graphics[index=0].width")
    assert lookup(changed.display, sibling) == 2
    assert lookup(load(base), field_path(prefix + "graphics[index=0].width")) == 2
    relocated = tmp_path / "relocated"
    relocated.mkdir()
    for dependency in (base, local):
        (relocated / dependency.name).write_bytes(dependency.read_bytes())
    rebuilt = selected.load(relocated / local.name, Context(EMPTY_RESOLVER), portable=True)
    assert rebuilt.semantic == changed.semantic
    assert all(item.path.is_relative_to(relocated) for item in rebuilt.snapshot.inputs)
    assert all(item.path.suffix == ".toml" for item in rebuilt.snapshot.inputs)


@pytest.mark.parametrize("grouped", (False, True))
@pytest.mark.parametrize("relationship", ("file", "ref"))
def test_split_normal_convert_graphics_follow_declared_owner_and_authored_order(
    tmp_path, relationship, grouped
):
    normal = write(
        tmp_path / "normal.toml",
        {"schema": "plaineda/symbol-unit/1", "id": "main", **scene(grouped)},
    )
    alternate_scene = deepcopy(scene(grouped))
    alternate_rows = (
        alternate_scene["groups"][0]["graphics"] if grouped else alternate_scene["graphics"]
    )
    alternate_rows.reverse()
    alternate_rows[0]["width"] = 5
    alternate = write(
        tmp_path / "alternate.toml",
        {
            "schema": "plaineda/symbol-unit/1",
            "id": "main",
            "convert": True,
            **alternate_scene,
        },
    )
    symbol = write(
        tmp_path / "symbol.toml",
        {
            "schema": "plaineda/symbol/1",
            "id": "part",
            "name": "Part",
            "units": [{relationship: "normal.toml", "convert_file": "alternate.toml"}],
        },
    )
    selected = registry()
    value = selected.load(symbol, Context(EMPTY_RESOLVER), portable=True)
    for view, index, expected, source_path in (
        ("normal", 1, 2, normal),
        ("convert", 0, 5, alternate),
    ):
        selected_query = field_path("units[id=main]." + ".".join(query(grouped, view, index)))
        view_path = field_path(f"units[index=0].views[name={view}]")
        view_document = table(lookup(value.display, view_path))
        if grouped:
            view_document = table(lookup(view_document, field_path("groups[index=0]")))
        graphics = sequence(view_document.require("graphics"))
        assert [table(table(row).require("geometry")).require("type") for row in graphics] == (
            ["line", "rectangle"] if view == "normal" else ["rectangle", "line"]
        )
        result = selected.explain(value, selected_query)[-1]
        assert result.source == str(source_path), result
        assert result.category == (
            "shared-ref" if relationship == "ref" and view == "normal" else "owned-file"
        )
        assert (
            lookup(load(source_path), result.field)
            == lookup(value.display, selected_query)
            == expected
        )
    value.snapshot.verify()


@pytest.mark.parametrize("selector", ("name=Glyph", "glyph", "id=glyph"))
def test_named_group_selector_alias_and_last_equal_edit(tmp_path, selector):
    drawing = scene(True)
    drawing["groups"][0]["id"] = "glyph"
    write(tmp_path / "base.toml", {"schema": "plaineda/symbol-unit/1", "id": "main", **drawing})
    point = f"groups[{selector}].graphics[target].width"
    local = write(
        tmp_path / "local.toml",
        {
            "compose": [
                {"source": "base.toml"},
                {"set": {"groups[name=Glyph].graphics[target].width": 2}},
                {"set": {point: 2}},
            ]
        },
    )
    value = registry().load(local, Context(EMPTY_RESOLVER), portable=True)
    result = registry().explain(value, query(True))[-1]
    assert result.category == "compose-edit"
    assert result.source == str(local)
    assert result.operation == 2
    assert result.field == field_path(point)


@pytest.mark.parametrize("grouped", (False, True))
def test_graphic_structural_index_edit_remains_refused(tmp_path, grouped):
    write(
        tmp_path / "base.toml", {"schema": "plaineda/symbol-unit/1", "id": "main", **scene(grouped)}
    )
    prefix = "groups[name=Glyph]." if grouped else ""
    local = write(
        tmp_path / "local.toml",
        {"compose": [{"source": "base.toml"}, {"set": {prefix + "graphics[index=1].width": 7}}]},
    )
    with pytest.raises(PlainEDAError) as error:
        registry().load(local, Context(EMPTY_RESOLVER))
    assert error.value.diagnostic.code == "COMPOSITION_SELECTOR_UNSUPPORTED"
