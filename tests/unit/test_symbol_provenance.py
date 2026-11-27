"""Canonical Symbol queries identify controlling authored rows and view sources."""

from copy import deepcopy
from pathlib import Path

import pytest

from plaineda.application import Context, registry
from plaineda.core.composition import field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.provenance import explain
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_graph import SourceGraph


def write(path, document):
    path.write_text(dumps(table(freeze(document))), encoding="utf-8")
    return path


def symbol():
    return {
        "schema": "plaineda/symbol/1",
        "id": "part",
        "name": "Part",
        "units": [
            {
                "schema": "plaineda/symbol-unit/1",
                "id": "main",
                "pins": [
                    {
                        "id": key,
                        "name": key,
                        "position": pos,
                        "start": [2, pos],
                        "hotspot": [0, pos],
                    }
                    for key, pos in (("trim", 8), ("return", 0), ("rail", 3))
                ],
            }
        ],
        "mappings": [
            {
                "unit": "main",
                "designator": "B",
                "numbers": [{"position": pos, "number": "same"} for pos in (8, 0, 3)],
                "swaps": [{"position": pos, "group": 2} for pos in (8, 0, 3)],
                "excluded": [8, 0, 3],
            }
        ],
    }


def wrap(root, document, kind):
    if kind == "standalone":
        return write(root / "symbol.toml", document), ""
    if kind == "direct":
        declaration = document
    elif kind == "inline":
        declaration = {"inline": document}
    elif kind in {"file", "ref"}:
        write(root / "member.toml", document)
        declaration = {kind: "member.toml"}
    else:
        write(
            root / "member.toml",
            {
                "parts": [document],
                "forward": {"ref": "member.toml", "section": "parts[index=0]"},
            },
        )
        declaration = {
            "file": "member.toml",
            "section": ("forward" if kind == "chain" else "parts[index=0]"),
        }
    return write(
        root / "collection.toml",
        {
            "schema": "plaineda/collection/1",
            "domain": "symbol",
            "symbols": [declaration],
        },
    ), "symbols[index=0]."


def origin(path, query):
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER), portable=True)
    before = {item.path: item.path.read_bytes() for item in value.snapshot.inputs}
    (result,) = selected_registry.explain(value, field_path(query))
    assert {path: path.read_bytes() for path in before} == before
    value.snapshot.verify()
    return result, value


@pytest.mark.parametrize(
    "kind", ("standalone", "direct", "inline", "file", "ref", "section", "chain")
)
@pytest.mark.parametrize("mapping", ("designator=B", "index=0"))
@pytest.mark.parametrize(
    "field,leaf", (("numbers", ".number"), ("swaps", ".group"), ("excluded", ""))
)
def test_mapping_origins_select_integer_position_not_equal_value(
    tmp_path, kind, mapping, field, leaf
):
    path, prefix = wrap(tmp_path, symbol(), kind)
    for index, position in enumerate((0, 3, 8)):
        query = f"{prefix}mappings[{mapping}].{field}[index={index}]{leaf}"
        result, value = origin(path, query)
        literal = lookup(load(Path(result.source)), result.field)
        assert literal == lookup(value.display, field_path(query))
        row_path = result.field[:-1] if leaf else result.field
        row = lookup(load(Path(result.source)), row_path)
        assert (row.require("position") if leaf else row) == position
        expected_prefix = {
            "direct": "symbols[index=0].",
            "inline": "symbols[index=0].inline.",
            "section": "parts[index=0].",
            "chain": "parts[index=0].",
        }.get(kind, "")
        raw_index = (8, 0, 3).index(position)
        assert ".".join(result.field) == (
            f"{expected_prefix}mappings[index=0].{field}[index={raw_index}]{leaf}"
        )
        assert result.category == {
            "file": "owned-file",
            "section": "owned-file",
            "ref": "shared-ref",
            "chain": "shared-ref",
        }.get(kind, "inline")


@pytest.mark.parametrize("kind", ("standalone", "inline", "file", "section", "chain"))
@pytest.mark.parametrize("relationship", ("file", "ref"))
@pytest.mark.parametrize("view_selector", ("name=convert", "index=1"))
@pytest.mark.parametrize("pin_selector", ("id=return", "index=0"))
def test_split_view_hotspot_has_declared_alternate_owner(
    tmp_path, kind, relationship, view_selector, pin_selector
):
    document = symbol()
    normal = document["units"][0]
    alternate = deepcopy(normal)
    alternate["convert"] = True
    alternate["pins"][1]["hotspot"] = [3, 6]
    write(tmp_path / "normal.toml", normal)
    write(tmp_path / "alternate.toml", alternate)
    document["units"] = [{relationship: "normal.toml", "convert_file": "alternate.toml"}]
    path, prefix = wrap(tmp_path, document, kind)
    result, value = origin(
        path, f"{prefix}units[index=0].views[{view_selector}].pins[{pin_selector}].hotspot"
    )
    assert result.category == "owned-file"
    assert result.source == str(tmp_path / "alternate.toml")
    assert result.field == (
        "pins[id=return]" if pin_selector == "id=return" else "pins[index=1]",
        "hotspot",
    )
    assert lookup(load(tmp_path / "alternate.toml"), result.field) == (3, 6)
    normal_result, _ = origin(
        path, f"{prefix}units[id=main].views[name=normal].pins[id=return].hotspot"
    )
    assert normal_result.source == str(tmp_path / "normal.toml")
    assert normal_result.category == ("owned-file" if relationship == "file" else "shared-ref")
    assert lookup(load(tmp_path / "normal.toml"), normal_result.field) == (0, 0)
    assert len(value.snapshot.inputs) >= 3


@pytest.mark.parametrize("combined", (False, True))
@pytest.mark.parametrize("kind", ("standalone", "inline", "chain"))
def test_inline_and_legacy_views_preserve_containing_fields(tmp_path, combined, kind):
    document = symbol()
    if combined:
        unit = document["units"][0]
        pins = unit.pop("pins")
        unit["views"] = [{"name": "normal", "pins": pins}]
    path, prefix = wrap(tmp_path, document, kind)
    result, _ = origin(path, f"{prefix}units[id=main].views[name=normal].pins[id=return].hotspot")
    assert lookup(load(Path(result.source)), result.field) == (0, 0)


def test_section_cycle_refuses_and_snapshot_stays_guarded(tmp_path):
    path = tmp_path / "source.toml"
    path.write_text(
        'first={ref="source.toml",section="second"}\nsecond={ref="source.toml",section="first"}\n',
        encoding="utf-8",
    )
    graph = SourceGraph()
    with pytest.raises(PlainEDAError, match="cycle"):
        explain(graph, graph.document(path), ("first", "value"), path)
    path, prefix = wrap(tmp_path, symbol(), "standalone")
    selected_registry = registry()
    value = selected_registry.load(path, Context(EMPTY_RESOLVER))
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(PlainEDAError) as error:
        selected_registry.explain(value, field_path(prefix + "mappings[index=0].excluded[index=0]"))
    assert error.value.diagnostic.code == "INPUT_CHANGED"
