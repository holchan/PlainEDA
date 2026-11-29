from pathlib import Path

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.provenance import explain
from plaineda.core.source_documents import resolve_document
from plaineda.core.source_graph import SourceGraph, source
from tests.support import temporary_directory


@pytest.mark.parametrize("relationship", ("file", "ref"))
@pytest.mark.parametrize("nested", (False, True))
@pytest.mark.parametrize("override", (False, True))
def test_untouched_external_blank_keeps_leaf_writer(relationship, nested, override):
    with temporary_directory() as root:
        leaf = root / "leaf.toml"
        leaf.write_text('schema="test/1"\nx=11\ny=0\n', encoding="utf-8")
        inner = root / "inner.toml"
        inner.write_text('compose=[{source="leaf.toml"},{set={x=11}}]\n', encoding="utf-8")
        selected = inner if nested else leaf
        owner = root / "outer.toml"
        operations = "{set={y=99}}" + (",{set={x=11}}" if override else "")
        owner.write_text(
            f'blank={{{relationship}="{selected.name}"}}\ncompose=[{operations}]\n',
            encoding="utf-8",
        )
        graph = SourceGraph()
        authored = graph.document(owner)
        resolved = resolve_document(
            graph, source(authored), Table((("schema", "test/1"),)), owner=owner
        )
        events = explain(graph, authored, ("x",), owner)
        assert resolved.document.require("x") == 11
        expected = owner if override else inner if nested else leaf
        assert Path(events[-1].source) == expected
        assert events[-1].field == ("x",)
        if nested or override:
            assert events[-1].category == "compose-edit"
            assert events[-1].operation == 1
        else:
            expected_category = "owned-file" if relationship == "file" else "shared-ref"
            assert events[-1].category == expected_category
        leaf.write_text('schema="test/1"\nx=12\ny=0\n', encoding="utf-8")
        with pytest.raises(PlainEDAError) as error:
            explain(graph, authored, ("x",), owner)
        assert error.value.diagnostic.code == "INPUT_CHANGED"
        assert Path(error.value.diagnostic.location) == leaf
