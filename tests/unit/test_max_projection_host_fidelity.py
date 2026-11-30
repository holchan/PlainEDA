"""Exercise real host metadata import/export with a minimal runtime double."""

import importlib.util
import io
import json
import sys
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from plaineda.core.document import canonical_json, freeze, table
from plaineda.core.values import Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Arc, Artwork, Circle, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.native.max.edit_session import open_session, save, write_session
from plaineda.native.max.reconcile import reconcile


@pytest.fixture
def host_runtime(monkeypatch):
    pymxs = ModuleType("pymxs")
    pymxs.runtime = SimpleNamespace()
    pymxs.undo = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "pymxs", pymxs)
    extension = Path(__file__).resolve().parents[2] / "src/extensions/3dsmax/plaineda_max.py"
    spec = importlib.util.spec_from_file_location("max_projection_host_fidelity", extension)
    assert spec is not None and spec.loader is not None
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    host._transport_core = host._core

    owners = {}

    def add(node, definition, **kwargs):
        owners[id(node)] = SimpleNamespace(record="")

    runtime = SimpleNamespace(
        selection=[],
        objects=[],
        name=str,
        isProperty=lambda obj, key: hasattr(obj, key),
        custAttributes=SimpleNamespace(add=add, get=lambda node, *args, **kw: owners[id(node)]),
        Array=lambda *nodes: nodes,
        select=lambda nodes: None,
        redrawViews=lambda: None,
    )
    monkeypatch.setattr(host, "rt", runtime)
    monkeypatch.setattr(host, "_initialize", lambda: object())
    catalog = {"schema": "plaineda/max-scene/2", "documents": [], "active": None}
    host._validated_scene_catalog = host._scene_catalog
    monkeypatch.setattr(host, "_scene_catalog", lambda: deepcopy(catalog))

    def store(value):
        catalog.clear()
        catalog.update(deepcopy(value))

    monkeypatch.setattr(host, "_store_catalog", store)
    monkeypatch.setattr(host, "_catalog_rollback", lambda: lambda: None)
    monkeypatch.setattr(host, "_scene_edit", lambda *args: nullcontext())
    monkeypatch.setattr(host, "_create_helpers", lambda *args: None)
    checked = []
    monkeypatch.setattr(host, "check_artwork", lambda nodes: checked.append(host._witness(nodes)))

    def create(proxy, unit, created):
        ca = SimpleNamespace()
        node = SimpleNamespace(
            handle=10 + len(created),
            PlainEDAArtwork=ca,
            baseObject=SimpleNamespace(PlainEDAArtwork=ca),
            geometry=proxy["geometry"],
        )
        created.append(node)
        runtime.objects.append(node)
        return node

    monkeypatch.setattr(host, "_create_shape", create)
    monkeypatch.setattr(host, "_geometry", lambda node, unit: node.geometry)

    return host, checked


@pytest.fixture
def connected_host(host_runtime, monkeypatch):
    from plaineda.cli import main

    host, _ = host_runtime

    def core(*args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            status = main(list(map(str, args)))
        return host._core_output(status, output.getvalue(), errors.getvalue())

    monkeypatch.setattr(host, "_core", core)
    return host


@pytest.mark.parametrize("edit", ["noop", "member", "common", "fallback"])
def test_imported_proxy_metadata_survives_real_witness_and_source_save(
    tmp_path, host_runtime, edit
):
    host, checked = host_runtime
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


def test_canonical_nested_voids_and_repeated_occurrences_roundtrip(tmp_path, host_runtime):
    host, _ = host_runtime
    layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    zero, distant = Point(D(0), D(0)), Point(D(10), D(0))
    first = Entity(None, Kind.SHAPE, layer, Circle(zero, D(3)), filled=True)
    first_void = Entity(None, Kind.VOID, layer, Circle(zero, D(1)), owner=first)
    second = Entity(None, Kind.SHAPE, layer, Circle(distant, D(3)), filled=True)
    second_void = Entity(None, Kind.VOID, layer, Circle(distant, D(1)), owner=second)
    line = Entity(None, Kind.LINE, layer, GeometryPath((Line(zero, distant),)), D("0.1"))
    original = Artwork(
        layer, Units("mm", 4), (first, first_void, second, second_void, line, line), layer
    )
    source = tmp_path / "nested.toml"
    artwork_io.write(source, original)
    before = source.read_bytes()
    session = open_session(source)
    transport = tmp_path / "session.json"
    write_session(transport, session)
    raw = canonical_json(session.envelope(transport))
    document = json.loads(raw)["source"]
    assert len(document["entities"]) == 4
    assert all("id" not in entity and "parent" not in entity for entity in document["entities"])
    nodes = host._open_projection(raw, source)
    assert len(nodes) == 6
    assert len({node.name for node in nodes}) == 6
    assert nodes[1].PlainEDAArtwork.parentIdentity == str(nodes[0].handle)
    assert nodes[3].PlainEDAArtwork.parentIdentity == str(nodes[2].handle)
    assert all(not nodes[index].PlainEDAArtwork.parentIdentity for index in (0, 2, 4, 5))
    witness = json.loads(json.dumps(host._witness(nodes)), parse_float=D)
    candidate = reconcile(table(freeze(witness)))
    saved = save(transport, candidate, tmp_path / "state")
    assert len(saved.baseline.entities) == 6
    assert saved.baseline.entities[1].owner is saved.baseline.entities[0]
    assert saved.baseline.entities[3].owner is saved.baseline.entities[2]
    assert source.read_bytes() == before


def test_legacy_flat_projection_parents_still_resolve(host_runtime):
    host, _ = host_runtime
    root = {"id": "owner", "kind": "SHAPE"}
    child = {"id": "hole", "kind": "VOID", "parent": "owner"}
    assert host._projection_rows({"entities": [child, root]}) == [(child, 1), (root, None)]


def test_generated_visible_names_do_not_collide_with_legacy_names(tmp_path, host_runtime):
    host, _ = host_runtime
    layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    start, end = Point(D(0), D(0)), Point(D(1), D(0))
    source = tmp_path / "drawing.toml"
    artwork_io.write(
        source,
        Artwork(
            layer,
            Units("mm", 4),
            (Entity(None, Kind.LINE, layer, GeometryPath((Line(start, end),))),),
            layer,
        ),
    )
    session = open_session(source)
    envelope = json.loads(canonical_json(session.envelope(tmp_path / "session.json")))
    for key in ("source", "projection"):
        legacy = dict(envelope[key]["entities"][0], id="line-1")
        envelope[key]["entities"].append(legacy)
    nodes = host._open_projection(json.dumps(envelope), source)
    assert [node.name for node in nodes] == ["line-1-copy", "line-1"]


def mixed_artwork():
    layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    a, b, c, d = (Point(D(x), D(y)) for x, y in ((-3, -5), (-2, -5), (-1, -4), (0, -4)))
    mixed = Entity(
        None,
        Kind.LINE,
        layer,
        GeometryPath((Line(a, b), Arc(b, c, Point(D(-2), D(-4))), Line(c, d))),
        D("0.1"),
        segment_widths=(D("0.1"), D("0.2"), D("0.3")),
    )
    separate = Entity(
        None,
        Kind.LINE,
        layer,
        GeometryPath((Line(Point(D(0), D(0)), Point(D(1), D(0))),)),
        D("0.15"),
    )
    return Artwork(layer, Units("mm", 4), (mixed, separate), layer)


def open_host(host, source, transport):
    session = open_session(source)
    write_session(transport, session)
    return host._open_projection(canonical_json(session.envelope(transport)), source)


@pytest.mark.parametrize("replace", [False, True])
@pytest.mark.parametrize("bind", [False, True])
def test_save_as_uses_accepted_arcs_and_rebinds_followup_edits(
    tmp_path, connected_host, replace, bind
):
    from plaineda.footprint.artwork import semantic_data

    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "copy.toml"
    artwork_io.write(source, mixed_artwork())
    original_bytes = source.read_bytes()
    nodes = open_host(host, source, tmp_path / "session.json")
    # Enumeration is independent of canonical writer order.
    host.rt.objects.reverse()
    from plaineda.core.document import read_json
    from plaineda.footprint.artwork import artwork_from_data

    witness = write_witness(tmp_path, host._witness())
    for arguments in (
        ("validate", tmp_path / "session.json", "--witness", witness),
        ("reconcile", witness, "--session", tmp_path / "session.json", "--check"),
    ):
        accepted = artwork_from_data(table(read_json(host._core("artwork", *arguments, "--json"))))
        assert semantic_data(accepted) == semantic_data(artwork_io.read(source))
    if replace:
        copy.write_text("# confirmed replacement\n", encoding="utf-8")
    assert host.export_artwork(copy, replace=replace, bind_source=bind) == copy
    assert semantic_data(artwork_io.read(copy)) == semantic_data(artwork_io.read(source))
    assert host.source_path() == str(copy if bind else source)
    separate = next(node for node in nodes if len(node.geometry["segments"]) == 1)
    separate.PlainEDAArtwork.semanticWidth = 0.25
    host.save_artwork()
    first_bytes = (copy if bind else source).read_bytes()
    host.save_artwork()
    assert (copy if bind else source).read_bytes() == first_bytes
    if bind:
        assert source.read_bytes() == original_bytes
    else:
        assert source.read_bytes() != original_bytes
    actual = artwork_io.read(copy if bind else source)
    assert sorted(entity.width for entity in actual.entities) == [D("0.1"), D("0.25")]
    curve = next(entity for entity in actual.entities if len(entity.geometry.segments) == 3)
    assert isinstance(curve.geometry.segments[1], Arc)
    assert curve.segment_widths == (D("0.1"), D("0.2"), D("0.3"))
    assert b"session:" not in copy.read_bytes() and b"handle" not in copy.read_bytes()
    (copy if bind else source).write_bytes(first_bytes + b"\n# external edit\n")
    with pytest.raises(RuntimeError, match="SOURCE_CHANGED_DURING_EDIT"):
        host.save_artwork()


def test_save_and_bound_copy_acknowledge_all_nested_voids(tmp_path, connected_host):
    host = connected_host
    layer = "ETCH/TOP"
    center = Point(D(0), D(0))
    owner = Entity(None, Kind.SHAPE, layer, Circle(center, D(4)), filled=True)
    voids = tuple(
        Entity(None, Kind.VOID, layer, Circle(center, D(radius)), owner=owner) for radius in (1, 2)
    )
    source, copy = tmp_path / "nested.toml", tmp_path / "copy.toml"
    artwork_io.write(source, Artwork(layer, Units("mm", 4), (owner, *voids), layer))
    nodes = open_host(host, source, tmp_path / "session.json")
    nodes[0].PlainEDAArtwork.semanticWidth = 0.25
    host.rt.objects.reverse()
    host.check_artwork = lambda: host._core(
        "artwork",
        "validate",
        host._document_record()["session"],
        "--witness",
        write_witness(tmp_path, host._witness()),
        "--json",
    )
    host.check_artwork()
    host.save_artwork()
    before = source.read_bytes()
    host.save_artwork()
    assert source.read_bytes() == before
    host.export_artwork(copy, bind_source=True)
    host.save_artwork()
    assert source.read_bytes() == before
    actual = artwork_io.read(copy)
    assert len(actual.entities) == 3
    assert actual.entities[0].width == D("0.25")
    assert all(child.owner is actual.entities[0] for child in actual.entities[1:])
    assert {child.geometry.radius for child in actual.entities[1:]} == {D(1), D(2)}


def write_witness(root, witness):
    path = root / "witness.json"
    path.write_text(json.dumps(witness), encoding="utf-8")
    return path


def circle_source(
    path,
    x="1.234567890123456789",
    y="-0.765432109876543211",
    radius="1.000000000000000001",
    holes=(),
):
    layer = "ETCH/TOP" if holes else "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    owner = Entity(
        None,
        Kind.SHAPE if holes else Kind.CIRCLE,
        layer,
        Circle(Point(D(x), D(y)), D(radius)),
        filled=bool(holes),
    )
    children = tuple(
        Entity(None, Kind.VOID, layer, Circle(Point(D(hx), D(hy)), D(hr)), owner=owner)
        for hx, hy, hr in holes
    )
    artwork_io.write(path, Artwork(layer, Units("mm", 4), (owner, *children), layer))


def validate_host(host, root):
    return host._core(
        "artwork",
        "validate",
        host._document_record()["session"],
        "--witness",
        write_witness(root, host._witness()),
        "--json",
    )


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"radius": 2.25}, ("1.234567890123456789", "-0.765432109876543211", "2.25")),
        (
            {"center": [4, -0.7654321098765432]},
            ("4", "-0.765432109876543211", "1.000000000000000001"),
        ),
        (
            {"center": [1.2345678901234567, -0.7653], "radius": 1.0001},
            ("1.234567890123456789", "-0.7653", "1.0001"),
        ),
    ],
)
@pytest.mark.parametrize("save_as", [False, True])
def test_analytic_circle_dimensions_validate_revert_repeat_and_reopen(
    tmp_path, connected_host, monkeypatch, changes, expected, save_as
):
    host = connected_host
    source, copy = tmp_path / "circle.toml", tmp_path / "copy.toml"
    circle_source(source)
    # Deterministic host readings, including binary viewport error, before grid rounding.
    geometry = host._geometry
    monkeypatch.setattr(
        host, "_geometry", lambda node, unit: json.loads(json.dumps(node.geometry, default=float))
    )
    node = open_host(host, source, tmp_path / "session.json")[0]
    initial = deepcopy(node.geometry)
    before = source.read_bytes(), (tmp_path / "session.json").read_bytes()
    node.geometry = dict(initial, **changes)
    validate_host(host, tmp_path)
    validate_host(host, tmp_path)
    assert (source.read_bytes(), (tmp_path / "session.json").read_bytes()) == before
    node.geometry = initial
    host.save_artwork()
    assert source.read_bytes() == before[0]
    node.geometry = dict(initial, **changes)
    validate_host(host, tmp_path)
    if save_as:
        host.export_artwork(copy, bind_source=True)
    else:
        host.save_artwork()
    destination = copy if save_as else source
    accepted = artwork_io.read(destination).entities[0].geometry
    assert (accepted.center.x, accepted.center.y, accepted.radius) == tuple(map(D, expected))
    saved = destination.read_bytes()
    host.save_artwork()
    assert destination.read_bytes() == saved
    if save_as:
        assert source.read_bytes() == before[0]
    assert b"occurrence" not in saved and b"evaluated" not in saved
    # Source alone is enough to create another independent session.
    assert open_session(destination).baseline.entities[0].geometry == accepted
    monkeypatch.setattr(host, "_geometry", geometry)


@pytest.mark.parametrize(
    "x, measured, edited, expected, refused",
    [
        ("1.00005", 1.0000499606134368, {"center": [1.0, 0]}, "1", False),
        ("1.23445", 1.2344500192793086, {"radius": 2.25}, "1.23445", False),
        ("32768.1234", 32768.124023437966, {}, "", True),
    ],
)
def test_circle_same_rounding_cell_and_projection_refusal(
    tmp_path, connected_host, monkeypatch, x, measured, edited, expected, refused
):
    host = connected_host
    source, copy = tmp_path / "circle.toml", tmp_path / "copy.toml"
    circle_source(source, x=x, y="0", radius="1")
    original_geometry = host._geometry

    def reading(node, unit):
        return dict(node.geometry, center=[measured, 0])

    monkeypatch.setattr(host, "_geometry", reading)
    # Open's projection check goes through the real public Validate entry.
    monkeypatch.setattr(host, "check_artwork", lambda nodes: validate_host(host, tmp_path))
    before = source.read_bytes()
    if refused:
        with pytest.raises(RuntimeError, match="MAX_PROJECTION_MISMATCH") as error:
            open_host(host, source, tmp_path / "session.json")
        assert "circle-1" in str(error.value)
        assert source.read_bytes() == before
        return
    node = open_host(host, source, tmp_path / "session.json")[0]
    node.geometry = dict(reading(node, "mm"), **edited)
    monkeypatch.setattr(host, "_geometry", original_geometry)
    validate_host(host, tmp_path)
    host.export_artwork(copy, bind_source=True)
    accepted = artwork_io.read(copy).entities[0].geometry
    assert accepted.center.x == D(expected)
    assert accepted.radius == (D("2.25") if "radius" in edited else D(1))
    host.save_artwork()
    assert source.read_bytes() == before


@pytest.mark.parametrize(
    "hole, radius, accepted",
    [
        (("0.75", "1", "0.25"), "1.5003", True),
        (("0.75", "1", "0.25"), "1.5002", True),
        (("0.75", "1", "0.25"), "1.5001", True),
        (("0.75", "1", "0.25"), "1.5000", False),
        (("0.75", "1", "0.25"), "1.4999", False),
        (("0.750049", "1.000049", "0.250049"), "1.5001", False),
        (("0.74995", "0", "0.24995"), "1", True),
        (("0.74995", "0", "0.24995"), "0.9999", False),
    ],
)
def test_circle_owner_exact_untouched_hole_and_refusal_retry(
    tmp_path, connected_host, hole, radius, accepted
):
    host = connected_host
    source = tmp_path / "holes.toml"
    circle_source(source, "0", "0", "2", (hole,))
    nodes = open_host(host, source, tmp_path / "session.json")
    owner = next(
        node for node in nodes if node.PlainEDAArtwork.kindIndex == host.KINDS.index("SHAPE") + 1
    )
    before = source.read_bytes(), (tmp_path / "session.json").read_bytes()
    owner.geometry = dict(owner.geometry, radius=float(radius))
    if not accepted:
        for operation in (lambda: validate_host(host, tmp_path), host.save_artwork):
            with pytest.raises(RuntimeError, match="MAX_TOPOLOGY_CHANGED") as error:
                operation()
            assert "shape-1" in str(error.value) and "void-2" in str(error.value)
        assert (source.read_bytes(), (tmp_path / "session.json").read_bytes()) == before
        assert owner.geometry["radius"] == float(radius)
        owner.geometry = dict(owner.geometry, radius=1.75)
    validate_host(host, tmp_path)
    host.save_artwork()
    observed = artwork_io.read(source)
    root, child = observed.entities
    assert child.owner is root
    assert (child.geometry.center.x, child.geometry.center.y, child.geometry.radius) == tuple(
        map(D, hole)
    )
    assert root.geometry.radius == (D(radius) if accepted else D("1.75"))
    saved = source.read_bytes()
    host.save_artwork()
    assert source.read_bytes() == saved


@pytest.mark.parametrize("x, accepted", [(0.2499, True), (0.25, False), (0.2501, False)])
def test_circle_hole_sibling_separation(tmp_path, connected_host, x, accepted):
    host = connected_host
    source = tmp_path / "siblings.toml"
    circle_source(source, "0", "0", "2", (("-1", "0", "0.25"), ("1", "0", "0.5")))
    nodes = open_host(host, source, tmp_path / "session.json")
    hole = next(node for node in nodes if node.geometry["radius"] == 0.25)
    hole.geometry = dict(hole.geometry, center=[x, 0])
    before = source.read_bytes()
    if not accepted:
        for operation in (lambda: validate_host(host, tmp_path), host.save_artwork):
            with pytest.raises(RuntimeError, match="MAX_TOPOLOGY_CHANGED"):
                operation()
        assert source.read_bytes() == before
        hole.geometry = dict(hole.geometry, center=[0.2499, 0])
    validate_host(host, tmp_path)
    host.save_artwork()
    observed = artwork_io.read(source)
    assert sorted(child.geometry.center.x for child in observed.entities[1:]) == [D("0.2499"), D(1)]


@pytest.mark.parametrize("corruption", ["source", "occurrence", "negative", "boolean"])
def test_circle_reading_cannot_override_session_source(tmp_path, connected_host, corruption):
    host = connected_host
    source = tmp_path / "circle.toml"
    circle_source(source)
    transport = tmp_path / "session.json"
    node = open_host(host, source, transport)[0]
    node.geometry = dict(node.geometry, radius=2.25)
    request = host._witness()
    reading = request["nodes"][0]["circle_reading"]
    if corruption == "source":
        reading["source"] = json.dumps(dict(type="circle", center=[1.2345, -0.7654], radius=1))
    else:
        reading["occurrence"] = {"occurrence": 99, "negative": -1, "boolean": True}[corruption]
    witness = write_witness(tmp_path, request)
    before = source.read_bytes(), transport.read_bytes()
    for operation in ("validate", "save"):
        with pytest.raises(RuntimeError, match="MAX_TOPOLOGY_UNPROVEN|INVALID_MAX_REQUEST"):
            host._core("artwork", operation, transport, "--witness", witness, "--json")
        assert (source.read_bytes(), transport.read_bytes()) == before
    host.save_artwork()
    assert artwork_io.read(source).entities[0].geometry.radius == D("2.25")


def test_inherited_save_as_retains_offgrid_circle_and_authored_arc(tmp_path, connected_host):
    from plaineda.core.source_graph import SourceGraph
    from plaineda.footprint.artwork import artwork_from_data, semantic_data

    host = connected_host
    shared = tmp_path / "supplier.toml"
    shared.write_bytes((Path(__file__).parents[1] / "fixtures/max/artwork.toml").read_bytes())
    ref, copy = tmp_path / "ref.toml", tmp_path / "copy.toml"
    ref.write_text('ref = "supplier.toml"\n', encoding="utf-8")
    before = shared.read_bytes(), ref.read_bytes()
    nodes = open_host(host, ref, tmp_path / "session.json")
    expected = SourceGraph().resolve(ref, artwork_from_data).value
    host.export_artwork(copy, bind_source=True)
    observed = artwork_io.read(copy)
    assert semantic_data(observed) == semantic_data(expected)
    circle = next(entity for entity in observed.entities if isinstance(entity.geometry, Circle))
    assert circle.geometry.center.x == D("1.234567890123456789")
    shape = next(entity for entity in observed.entities if entity.kind is Kind.SHAPE)
    assert any(isinstance(segment, Arc) for segment in shape.geometry.segments)
    circle_node = next(node for node in nodes if node.geometry["type"] == "circle")
    circle_node.PlainEDAArtwork.semanticWidth = 0.25
    host.save_artwork()
    assert (shared.read_bytes(), ref.read_bytes()) == before
    assert copy.read_bytes() != shared.read_bytes()


def test_failed_scene_acknowledgement_blocks_saving_original(tmp_path, connected_host, monkeypatch):
    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "committed.toml"
    artwork_io.write(source, mixed_artwork())
    before = source.read_bytes()
    open_host(host, source, tmp_path / "session.json")

    def fail(*args):
        raise RuntimeError("lost scene acknowledgement")

    monkeypatch.setattr(host, "_accept_saved", fail)
    with pytest.raises(RuntimeError, match="Artwork committed to"):
        host.export_artwork(copy, bind_source=True)
    assert copy.exists()
    with pytest.raises(RuntimeError, match="Reopen the committed source"):
        host.save_artwork()
    assert source.read_bytes() == before


def test_selection_cannot_publish_then_fail_to_bind(tmp_path, connected_host):
    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "copy.toml"
    artwork_io.write(source, mixed_artwork())
    nodes = open_host(host, source, tmp_path / "session.json")
    with pytest.raises(RuntimeError, match="complete document"):
        host.export_artwork(copy, nodes=nodes, bind_source=True)
    assert not copy.exists()


@pytest.mark.parametrize("corruption", ["width", "count"])
def test_staged_binding_failure_preserves_destination_and_session(
    tmp_path, connected_host, monkeypatch, corruption
):
    from dataclasses import replace

    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "copy.toml"
    artwork_io.write(source, mixed_artwork())
    previous = mixed_artwork()
    artwork_io.write(copy, replace(previous, entities=previous.entities[1:]))
    assert len(artwork_io.read(copy).entities) == 1
    transport = tmp_path / "session.json"
    open_host(host, source, transport)
    before = source.read_bytes(), copy.read_bytes(), transport.read_bytes()
    original_write = artwork_io.write

    def corrupt(path, artwork, **kwargs):
        entities = artwork.entities
        if corruption == "width":
            artwork = artwork.with_entities(
                (replace(entities[0], width=D(7), segment_widths=()), *entities[1:])
            )
        else:
            artwork = replace(artwork, entities=entities[:-1])
        original_write(path, artwork, **kwargs)

    monkeypatch.setattr(artwork_io, "write", corrupt)
    with pytest.raises(RuntimeError, match="MAX_BINDING_MISMATCH"):
        host.export_artwork(copy, replace=True, bind_source=True)
    assert (source.read_bytes(), copy.read_bytes(), transport.read_bytes()) == before
    assert host.source_path() == str(source)
    assert not host._document_record().get("pending_save")
    monkeypatch.setattr(artwork_io, "write", original_write)
    host.export_artwork(copy, replace=True, bind_source=True)
    host.save_artwork()


@pytest.mark.parametrize("operation", ["save", "save_as"])
def test_lost_command_acknowledgement_identifies_path_and_blocks_save(
    tmp_path, connected_host, monkeypatch, operation
):
    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "copy.toml"
    artwork_io.write(source, mixed_artwork())
    nodes = open_host(host, source, tmp_path / "session.json")
    separate = next(node for node in nodes if len(node.geometry["segments"]) == 1)
    separate.PlainEDAArtwork.semanticWidth = 0.25
    core = host._core

    def lose_acknowledgement(*args):
        core(*args)
        raise RuntimeError("connection interrupted after publication")

    monkeypatch.setattr(host, "_core", lose_acknowledgement)
    with pytest.raises(RuntimeError, match="Publication may have completed") as error:
        if operation == "save":
            host.save_artwork()
        else:
            host.export_artwork(copy, bind_source=True)
    target = source if operation == "save" else copy
    assert str(target) in str(error.value) and str(source) in str(error.value)
    assert any(entity.width == D("0.25") for entity in artwork_io.read(target).entities)
    with pytest.raises(RuntimeError, match="Reopen the committed source"):
        host.save_artwork()


def test_pending_save_survives_real_catalog_validation(tmp_path, connected_host, monkeypatch):
    host = connected_host
    source = tmp_path / "original.toml"
    artwork_io.write(source, mixed_artwork())
    open_host(host, source, tmp_path / "session.json")
    host._pending_save(host._witness(), tmp_path / "committed.toml")
    catalog = host._scene_catalog()
    host.rt.rootNode = object()
    monkeypatch.setattr(
        host.rt.custAttributes, "get", lambda *a, **kw: SimpleNamespace(header=json.dumps(catalog))
    )
    assert host._validated_scene_catalog()["documents"][0]["pending_save"].endswith(
        "committed.toml"
    )
    catalog["documents"][0]["pending_save"] = True
    with pytest.raises(RuntimeError, match="Invalid PlainEDA document metadata"):
        host._validated_scene_catalog()


@pytest.mark.parametrize("operation", ["save", "save_as"])
@pytest.mark.parametrize("refusal", ["candidate", "source_conflict"])
def test_proven_rejection_keeps_live_document_correctable_and_retryable(
    tmp_path, connected_host, operation, refusal
):
    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "copy.toml"
    artwork_io.write(source, mixed_artwork())
    artwork_io.write(copy, mixed_artwork())
    transport = tmp_path / "session.json"
    nodes = open_host(host, source, transport)
    separate = next(node for node in nodes if len(node.geometry["segments"]) == 1)
    separate.PlainEDAArtwork.semanticWidth = 0.25
    original_bytes = source.read_bytes()
    if refusal == "candidate":
        separate.PlainEDAArtwork.layerName = "ETCH/TOP"
        diagnostic = "MAX_SCOPE_CHANGED"
    else:
        source.write_bytes(original_bytes + b"\n# external edit\n")
        diagnostic = "SOURCE_CHANGED_DURING_EDIT"
    before = source.read_bytes(), copy.read_bytes(), transport.read_bytes(), host._document_record()

    def attempt():
        return (
            host.save_artwork()
            if operation == "save"
            else host.export_artwork(copy, replace=True, bind_source=True)
        )

    with pytest.raises(RuntimeError, match=diagnostic) as error:
        attempt()
    assert "Publication may have completed" not in str(error.value)
    assert (
        source.read_bytes(),
        copy.read_bytes(),
        transport.read_bytes(),
        host._document_record(),
    ) == before
    # Correct the witness or restore the captured bytes; keep the live nodes/session.
    separate.PlainEDAArtwork.layerName = mixed_artwork().layer
    source.write_bytes(original_bytes)
    assert attempt() == (source if operation == "save" else copy)
    assert host.source_path() == str(source if operation == "save" else copy)
    assert not host._document_record().get("pending_save")
    host.save_artwork()
    if operation == "save_as":
        assert source.read_bytes() == original_bytes


def test_save_staged_validation_refusal_can_retry_without_reopening(
    tmp_path, connected_host, monkeypatch
):
    from plaineda.native.max import edit_session

    host = connected_host
    source = tmp_path / "original.toml"
    artwork_io.write(source, mixed_artwork())
    transport = tmp_path / "session.json"
    nodes = open_host(host, source, transport)
    separate = next(node for node in nodes if len(node.geometry["segments"]) == 1)
    separate.PlainEDAArtwork.semanticWidth = 0.25
    before = source.read_bytes(), transport.read_bytes(), host._document_record()
    updated_source = edit_session._updated_source

    def corrupt(session, candidate):
        return updated_source(session, candidate).with_field("entities", ())

    monkeypatch.setattr(edit_session, "_updated_source", corrupt)
    with pytest.raises(host.CoreRejection, match="MAX_SAVE_MISMATCH"):
        host.save_artwork()
    assert (source.read_bytes(), transport.read_bytes(), host._document_record()) == before
    monkeypatch.setattr(edit_session, "_updated_source", updated_source)
    host.save_artwork()
    assert source.read_bytes() != before[0]
    host.save_artwork()


@pytest.mark.parametrize("operation", ["save", "save_as"])
def test_post_commit_refresh_failure_stays_uncertain_even_with_conflict_diagnostic(
    tmp_path, connected_host, monkeypatch, operation
):
    from plaineda.core.diagnostics import PlainEDAError
    from plaineda.native.max import edit_session

    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "copy.toml"
    artwork_io.write(source, mixed_artwork())
    nodes = open_host(host, source, tmp_path / "session.json")
    before = source.read_bytes()
    separate = next(node for node in nodes if len(node.geometry["segments"]) == 1)
    separate.PlainEDAArtwork.semanticWidth = 0.25
    outcomes = []
    decode = host._core_output

    def capture(returncode, stdout, stderr):
        if returncode:
            outcomes.append(json.loads(stdout))
        return decode(returncode, stdout, stderr)

    def fail(*args):
        raise PlainEDAError("SOURCE_CHANGED_DURING_EDIT", "Failure after source publication.")

    monkeypatch.setattr(host, "_core_output", capture)
    monkeypatch.setattr(edit_session, "write_session", fail)
    with pytest.raises(RuntimeError, match="Publication may have completed"):
        if operation == "save":
            host.save_artwork()
        else:
            host.export_artwork(copy, bind_source=True)
    assert outcomes[0]["publication"] == "uncertain"
    if operation == "save":
        assert outcomes[0]["error"] == "SOURCE_CHANGED_DURING_EDIT"
    target = source if operation == "save" else copy
    assert target.is_file()
    assert any(entity.width == D("0.25") for entity in artwork_io.read(target).entities)
    if operation == "save_as":
        assert source.read_bytes() == before
    with pytest.raises(RuntimeError, match="Reopen the committed source"):
        host.save_artwork()


@pytest.mark.parametrize("operation", ["save", "save_as"])
@pytest.mark.parametrize("reply", ["legacy", "malformed", "uncertain"])
def test_unproven_transport_failure_blocks_even_when_prose_claims_rejection(
    tmp_path, connected_host, monkeypatch, operation, reply
):
    host = connected_host
    source, copy = tmp_path / "original.toml", tmp_path / "copy.toml"
    artwork_io.write(source, mixed_artwork())
    open_host(host, source, tmp_path / "session.json")
    outcome = {
        "ok": False,
        "error": "SOURCE_CHANGED_DURING_EDIT",
        "message": "Candidate rejected before publication.",
    }
    if reply != "legacy":
        outcome.update(schema="plaineda/max-save-outcome/1", publication="uncertain")
    if reply == "malformed":
        outcome["publication"] = "rejected"
    stdout = json.dumps(outcome)
    if reply == "malformed":
        stdout = stdout[:-1]
    monkeypatch.setattr(host, "PYTHON", Path(sys.executable))
    monkeypatch.setattr(
        host.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=1, stdout=stdout, stderr=""),
    )
    # Use the actual subprocess response decoder, rather than the in-process CLI relay.
    monkeypatch.setattr(host, "_core", host._transport_core)
    with pytest.raises(RuntimeError, match="Publication may have completed"):
        if operation == "save":
            host.save_artwork()
        else:
            host.export_artwork(copy, bind_source=True)
    assert host._document_record()["pending_save"] == str(source if operation == "save" else copy)
    with pytest.raises(RuntimeError, match="Reopen the committed source"):
        host.save_artwork()


def test_stale_circle_scene_refuses_before_occurrence_validation(tmp_path, connected_host):
    host = connected_host
    source, session = tmp_path / "circle.toml", tmp_path / "session.json"
    circle_source(source)
    node = open_host(host, source, session)[0]
    stale_scene = deepcopy(host._scene_catalog())
    stale_geometry = deepcopy(node.geometry)
    stale_metadata = deepcopy(vars(node.PlainEDAArtwork))
    node.geometry = dict(node.geometry, radius=2.25)
    host.save_artwork()
    committed = source.read_bytes(), session.read_bytes()
    host._store_catalog(stale_scene)
    node.geometry = stale_geometry
    vars(node.PlainEDAArtwork).clear()
    vars(node.PlainEDAArtwork).update(stale_metadata)
    with pytest.raises(RuntimeError, match="SOURCE_CHANGED_DURING_EDIT"):
        host.save_artwork()
    assert (source.read_bytes(), session.read_bytes()) == committed
    assert node.geometry == stale_geometry
    assert host._scene_catalog() == stale_scene
