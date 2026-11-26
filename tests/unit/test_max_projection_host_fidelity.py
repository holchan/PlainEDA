"""Exercise real host metadata import/export with a minimal runtime double."""

import importlib.util
import json
import sys
from contextlib import nullcontext
from decimal import Decimal as D
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from plaineda.core.document import canonical_json, freeze, table
from plaineda.core.values import Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Arc, Artwork, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.native.max.edit_session import open_session, save, write_session
from plaineda.native.max.reconcile import reconcile


@pytest.mark.parametrize("edit", ["noop", "member", "common", "fallback"])
def test_imported_proxy_metadata_survives_real_witness_and_source_save(tmp_path, monkeypatch, edit):
    pymxs = ModuleType("pymxs")
    pymxs.runtime = SimpleNamespace()
    pymxs.undo = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "pymxs", pymxs)
    extension = Path(__file__).resolve().parents[2] / "src/extensions/3dsmax/plaineda_max.py"
    spec = importlib.util.spec_from_file_location("max_projection_host_fidelity", extension)
    assert spec is not None and spec.loader is not None
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)

    owners = {}

    def add(node, definition, **kwargs):
        owners[id(node)] = SimpleNamespace(record="")

    runtime = SimpleNamespace(
        selection=[],
        name=str,
        isProperty=lambda obj, key: hasattr(obj, key),
        custAttributes=SimpleNamespace(add=add, get=lambda node, *args, **kw: owners[id(node)]),
        Array=lambda *nodes: nodes,
        select=lambda nodes: None,
        redrawViews=lambda: None,
    )
    monkeypatch.setattr(host, "rt", runtime)
    monkeypatch.setattr(host, "_initialize", lambda: object())
    monkeypatch.setattr(host, "_scene_catalog", lambda: {"documents": []})
    monkeypatch.setattr(host, "_catalog_rollback", lambda: lambda: None)
    monkeypatch.setattr(host, "_scene_edit", lambda *args: nullcontext())
    monkeypatch.setattr(host, "_scene_header", lambda *args, **kw: None)
    monkeypatch.setattr(host, "_create_helpers", lambda *args: None)
    checked = []
    monkeypatch.setattr(host, "check_artwork", lambda nodes: checked.append(host._witness(nodes)))

    def create(proxy, unit, created):
        ca = SimpleNamespace()
        node = SimpleNamespace(
            handle=10,
            PlainEDAArtwork=ca,
            baseObject=SimpleNamespace(PlainEDAArtwork=ca),
            geometry=proxy["geometry"],
        )
        created.append(node)
        return node

    monkeypatch.setattr(host, "_create_shape", create)
    monkeypatch.setattr(host, "_geometry", lambda node, unit: node.geometry)

    layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    a, b, c = Point(D(-5), D(-5)), Point(D(0), D(-5)), Point(D(-5), D(0))
    first = D("0.1000000000000000001")
    source = tmp_path / "artwork.toml"
    artwork_io.write(
        source,
        Artwork(
            layer,
            Units("mm", 4),
            (
                Entity(
                    None,
                    Kind.LINE,
                    layer,
                    GeometryPath((Line(a, b), Arc(b, c, a))),
                    first,
                    segment_widths=(first, D("0.2")),
                ),
            ),
            layer,
        ),
    )
    before = source.read_bytes()
    session = open_session(source)
    transport = tmp_path / "session.json"
    write_session(transport, session)
    envelope = json.loads(canonical_json(session.envelope(transport)), parse_float=D)
    # Isolate metadata from the host's existing flat-row naming requirement.
    for key in ("source", "projection"):
        envelope[key]["entities"][0].update(id="stroke", parent="")
    nodes = host._open_projection(host._exact_json(envelope), source)
    assert len(checked) == 1
    node = nodes[0]
    strokes = node.PlainEDAArtwork.segmentWidths.split(", ")
    assert len(strokes) == len(node.geometry["segments"]) > 2
    assert D(strokes[0]) == first
    assert set(map(D, strokes[1:])) == {D("0.2")}
    if edit == "member":
        strokes[-1] = "0.7"
        node.PlainEDAArtwork.segmentWidths = ", ".join(strokes)
    elif edit == "common":
        node.PlainEDAArtwork.segmentWidths = ""
        node.PlainEDAArtwork.semanticWidth = 0.35
    elif edit == "fallback":
        del node.PlainEDAArtwork.segmentWidths
    witness = json.loads(json.dumps(host._witness(nodes)), parse_float=D)
    candidate = reconcile(table(freeze(witness)))
    saved = save(transport, candidate, tmp_path / "state")
    actual = saved.baseline.entities[0]
    if edit in {"noop", "fallback"}:
        assert source.read_bytes() == before
        assert isinstance(actual.geometry.segments[1], Arc)
    elif edit == "member":
        assert actual.segment_widths == tuple(map(D, strokes))
        assert actual.width == first
    else:
        assert actual.width == D("0.35")
        assert actual.segment_widths == ()
