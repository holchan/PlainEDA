"""Symbol label queries retain the authored field and composition operation."""

from copy import deepcopy
from shutil import copytree

import pytest

from plaineda.application import Context, registry
from plaineda.core.composition import field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.symbol.model import from_data
from plaineda.symbol.source import source_data


def write(path, document):
    path.write_text(dumps(table(freeze(document))), encoding="utf-8")
    return path


def scene(grouped):
    labels = [
        {"id": "other", "content": "same", "at": [9, 7]},
        {"id": 'label.["A"]', "content": "same", "at": [3, 5]},
    ]
    if grouped:
        return {"groups": [{"name": "Glyph", "at": [100, 100], "labels": labels}]}
    return {"labels": labels}


@pytest.mark.parametrize("grouped", (False, True))
@pytest.mark.parametrize("combined", (False, True))
@pytest.mark.parametrize("equal", (False, True))
@pytest.mark.parametrize(
    "field,original,changed",
    (
        ("content", "same", "local"),
        ("color", 48, 2),
        ("font.italic", False, True),
        ("at", [3, 5], [13, 17]),
    ),
)
def test_compose_label_fields_keep_local_owner(
    tmp_path, grouped, combined, equal, field, original, changed
):
    drawing = scene(grouped)
    unit = {"schema": "plaineda/symbol-unit/1", "id": "main", **drawing}
    group = "groups[name=Glyph]." if grouped else ""
    point = group + 'labels[id="label.[\\"A\\"]"].' + field
    if combined:
        unit = {
            "schema": "plaineda/symbol-unit/1",
            "id": "main",
            "views": [
                {"name": "normal", **deepcopy(drawing)},
                {"name": "convert", **drawing},
            ],
        }
        point = "views[name=convert]." + point
    write(tmp_path / "base.toml", unit)
    path = write(
        tmp_path / "unit.toml",
        {"compose": [{"source": "base.toml"}, {"set": {point: original if equal else changed}}]},
    )
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    query = f"views[index={1 if combined else 0}]."
    query += "groups[index=0]." if grouped else ""
    query += "labels[index=1]." + field
    assert lookup(value.display, field_path(query)) == freeze(original if equal else changed)
    before = {item.path: item.path.read_bytes() for item in value.snapshot.inputs}
    result = selected_registry.explain(value, field_path(query))[-1]
    assert result.category == "compose-edit"
    assert result.source == str(path)
    assert result.operation == 1
    assert result.field == field_path(point)
    assert {path: path.read_bytes() for path in before} == before
    value.snapshot.verify()
    sibling_query = field_path(query.rsplit("labels[", 1)[0] + "labels[index=0].content")
    sibling = selected_registry.explain(value, sibling_query)[-1]
    assert sibling.category == "compose-source"
    assert sibling.source == str(tmp_path / "base.toml")
    assert lookup(load(tmp_path / "base.toml"), sibling.field) == "same"
    assert lookup(load(tmp_path / "base.toml"), (*sibling.field[:-1], "at")) == (9, 7)


@pytest.mark.parametrize("relationship", ("file", "ref"))
@pytest.mark.parametrize("combined", (False, True))
@pytest.mark.parametrize("legacy", (False, True))
def test_grouped_label_sources_follow_reordered_rows_and_alternate_owner(
    tmp_path, relationship, combined, legacy
):
    drawing = scene(True)
    drawing["groups"].insert(0, {"name": "Other", "at": [0, 0], "labels": []})
    if legacy:
        drawing["groups"][1]["id"] = "glyph"
    else:
        for label in drawing["groups"][1]["labels"]:
            label.pop("id")
    normal = {"schema": "plaineda/symbol-unit/1", "id": "main", **deepcopy(drawing)}
    alternate = {**deepcopy(normal), "convert": True}
    alternate["groups"].reverse()
    alternate["groups"][0]["labels"].reverse()
    alternate["groups"][0]["labels"][0]["content"] = "alternate"
    write(tmp_path / "normal.toml", normal)
    write(tmp_path / "alternate.toml", alternate)
    declaration = {relationship: "normal.toml", "convert_file": "alternate.toml"}
    if combined:
        declaration = {
            "schema": "plaineda/symbol-unit/1",
            "id": "main",
            "views": [
                {"name": "normal", **drawing},
                {"name": "convert", "groups": alternate["groups"]},
            ],
        }
        write(tmp_path / "combined.toml", declaration)
        declaration = {relationship: "combined.toml"}
    symbol = {"schema": "plaineda/symbol/1", "id": "part", "name": "Part", "units": [declaration]}
    write(tmp_path / "symbol.toml", symbol)
    path = write(
        tmp_path / "collection.toml",
        {
            "schema": "plaineda/collection/1",
            "domain": "symbol",
            "symbols": [{"file": "symbol.toml"}],
        },
    )
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    prefix = "symbols[index=0].units[id=main].views"
    for view, group_index, label_index in (("normal", 1, 1), ("convert", 0, 0)):
        query = field_path(
            f"{prefix}[name={view}].groups[index={group_index}].labels[index={label_index}].content"
        )
        result = selected_registry.explain(value, query)[-1]
        expected_source = tmp_path / (
            "combined.toml" if combined else f"{view if view == 'normal' else 'alternate'}.toml"
        )
        assert result.source == str(expected_source)
        assert result.category == (
            "shared-ref"
            if relationship == "ref" and (combined or view == "normal")
            else "owned-file"
        )
        assert lookup(load(expected_source), result.field) == lookup(value.display, query)
        assert lookup(value.display, query) == ("same" if view == "normal" else "alternate")
    value.snapshot.verify()


@pytest.mark.parametrize("group_selector", ("name=Glyph", "id=glyph", "glyph"))
@pytest.mark.parametrize("relationship", ("inline", "file", "ref"))
def test_group_compatibility_selector_and_equal_label_edit(tmp_path, group_selector, relationship):
    drawing = scene(True)
    drawing["groups"][0]["id"] = "glyph"
    write(tmp_path / "base.toml", {"schema": "plaineda/symbol-unit/1", "id": "main", **drawing})
    point = f"groups[{group_selector}].labels[other].content"
    composed = {"compose": [{"source": "base.toml"}, {"set": {point: "same"}}]}
    write(tmp_path / "local.toml", composed)
    declaration = composed if relationship == "inline" else {relationship: "local.toml"}
    path = write(
        tmp_path / "symbol.toml",
        {"schema": "plaineda/symbol/1", "id": "part", "name": "Part", "units": [declaration]},
    )
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    query = field_path("units[id=main].views[name=normal].groups[index=0].labels[index=0].content")
    result = selected_registry.explain(value, query)[-1]
    assert result.category == "compose-edit"
    assert result.source == str(path if relationship == "inline" else tmp_path / "local.toml")
    assert result.operation == 1
    assert result.field == field_path(point)


def test_label_index_edit_is_still_refused(tmp_path):
    write(tmp_path / "base.toml", {"schema": "plaineda/symbol-unit/1", "id": "main", **scene(True)})
    path = write(
        tmp_path / "unit.toml",
        {
            "compose": [
                {"source": "base.toml"},
                {"set": {"groups[name=Glyph].labels[index=0].content": "edit"}},
            ]
        },
    )
    with pytest.raises(PlainEDAError) as error:
        registry().load(path, Context(EMPTY_RESOLVER))
    assert error.value.diagnostic.code == "COMPOSITION_SELECTOR_UNSUPPORTED"


@pytest.mark.parametrize("nested", (False, True))
def test_grouped_label_reported_edit_and_source_only_reconstruction(tmp_path, nested):
    original = tmp_path / "original"
    original.mkdir()
    drawing = scene(True)
    drawing["groups"][0]["id"] = "glyph"
    write(original / "base.toml", {"schema": "plaineda/symbol-unit/1", "id": "main", **drawing})
    point = 'groups[name=Glyph].labels[id="label.[\\"A\\"]"].content'
    local = write(
        original / "local.toml",
        {"compose": [{"source": "base.toml"}, {"set": {point: "same"}}]},
    )
    if nested:
        write(original / "outer.toml", {"compose": [{"source": "local.toml"}]})
    path = write(
        original / "symbol.toml",
        {
            "schema": "plaineda/symbol/1",
            "id": "part",
            "name": "Part",
            "units": [{"ref": "outer.toml" if nested else "local.toml"}],
        },
    )
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    query = field_path("units[id=main].views[name=normal].groups[index=0].labels[index=1].content")
    result = selected_registry.explain(value, query)[-1]
    assert result.category == "compose-edit"
    assert result.source == str(local)
    assert result.operation == 1
    assert result.field == field_path(point)
    literal = load(local)
    operations = sequence(literal.require("compose"))
    edit = table(operations[result.operation]).with_field(
        "set",
        table(operations[result.operation].require("set")).with_field(
            ".".join(result.field), "edited"
        ),
    )
    write(local, literal.with_field("compose", (operations[0], edit)))
    with pytest.raises(PlainEDAError) as error:
        selected_registry.explain(value, query)
    assert error.value.diagnostic.code == "INPUT_CHANGED"
    changed = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    assert lookup(changed.display, query) == "edited"
    assert lookup(changed.display, (*query[:-1], "at")) == (3, 5)
    sibling = field_path(
        "units[id=main].views[name=normal].groups[index=0].labels[index=0].content"
    )
    assert lookup(changed.display, sibling) == "same"
    relocated = tmp_path / "relocated"
    copytree(original, relocated)
    rebuilt = selected_registry.load(
        relocated / "symbol.toml", Context(EMPTY_RESOLVER), portable=True
    )
    assert rebuilt.semantic == changed.semantic
    assert all(item.path.is_relative_to(relocated) for item in rebuilt.snapshot.inputs)
    compact = source_data(from_data(rebuilt.document))
    canonical = write(tmp_path / "canonical.toml", compact)
    independent = selected_registry.load(canonical, Context(EMPTY_RESOLVER), portable=True)
    assert independent.semantic == changed.semantic
    assert source_data(from_data(independent.document)) == compact
    assert len(independent.snapshot.inputs) == 1


@pytest.mark.parametrize("duplicate", (False, True))
def test_label_queries_do_not_require_a_unique_compatibility_id(tmp_path, duplicate):
    drawing = scene(True)
    labels = drawing["groups"][0]["labels"]
    for label in labels:
        if duplicate:
            label["id"] = "same"
        else:
            label.pop("id")
    path = write(
        tmp_path / "unit.toml", {"schema": "plaineda/symbol-unit/1", "id": "main", **drawing}
    )
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    query = field_path("views[name=normal].groups[index=0].labels[index=1].at")
    result = selected_registry.explain(value, query)[-1]
    assert result.category == "inline"
    assert result.source == str(path)
    assert lookup(load(path), result.field) == (3, 5)
    assert lookup(value.display, query) == (3, 5)
    row = table(lookup(value.display, query[:-1]))
    assert row.get("id") is None


@pytest.mark.parametrize("later_source", (False, True))
def test_later_label_owner_wins_across_group_selector_aliases(tmp_path, later_source):
    drawing = scene(True)
    drawing["groups"][0]["id"] = "glyph"
    unit = {"schema": "plaineda/symbol-unit/1", "id": "main", **drawing}
    write(tmp_path / "base.toml", unit)
    first = "groups[name=Glyph].labels[other].content"
    last = "groups[id=glyph].labels[id=other].content"
    operation = {"set": {last: "last"}}
    if later_source:
        unit["groups"][0]["labels"][0]["content"] = "last"
        write(tmp_path / "later.toml", unit)
        operation = {"source": "later.toml"}
    path = write(
        tmp_path / "unit.toml",
        {"compose": [{"source": "base.toml"}, {"set": {first: "same"}}, operation]},
    )
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    query = field_path("views[name=normal].groups[index=0].labels[index=0].content")
    result = selected_registry.explain(value, query)[-1]
    assert lookup(value.display, query) == "last"
    assert result.category == ("compose-source" if later_source else "compose-edit")
    assert result.source == str(tmp_path / "later.toml" if later_source else path)
    assert result.operation == 2
    if later_source:
        assert lookup(load(tmp_path / "later.toml"), result.field) == "last"
    else:
        assert result.field == field_path(last)
