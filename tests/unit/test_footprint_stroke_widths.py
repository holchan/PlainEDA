"""Stroke assignments survive public comparison, native matching and shared Refs."""

import contextlib
import io
import json
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext

import pytest

from plaineda.board import source as board_source
from plaineda.board.comparison import compare as board_compare
from plaineda.cli import main
from plaineda.core.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, sequence, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Cubic,
    Entity,
    Kind,
    Line,
    Point,
    entity_data,
    entity_witness_data,
)
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.source_comparator import artwork as native_compare

LAYER = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
UNITS = Units("mm", 4)


def stroke(points, widths, *, closed=False, cline=False):
    vertices = tuple(Point(D(str(x)), D(str(y))) for x, y in points)
    widths = tuple(D(str(w)) for w in widths)
    entity = Entity(
        None,
        Kind.CLINE if cline else Kind.LINE,
        "ETCH/TOP" if cline else LAYER,
        Curve(tuple(Line(a, b) for a, b in zip(vertices, vertices[1:], strict=False)), closed),
        widths[0],
        net="AUTH_SUPPLY" if cline else "",
        segment_widths=widths,
    )
    members = (entity,)
    if cline:
        members += (
            Entity(
                None,
                Kind.SHAPE,
                entity.layer,
                Circle(Point(D(0), D(0)), D(1)),
                filled=True,
                net="AUTH_SUPPLY",
            ),
        )
    return Artwork(entity.layer, UNITS, members, entity.layer)


def opened(junction="1", *, redundant=False, cline=False):
    end = 4 if cline else 2
    points = [(0, 0), (junction, 0), (end, 0)]
    widths = ["0.1", "0.3"]
    if redundant:
        points.insert(1, ("0.5", 0))
        widths.insert(0, "0.1")
    return stroke(points, widths, cline=cline)


def package(root, artwork):
    return replace(
        Sources.empty(EntityId("r0402"), "R0402", UNITS),
        artworks=(artwork,),
        electrical=Electrical((Net(EntityId("supply"), "AUTH_SUPPLY"),))
        if artwork.entities[0].net
        else Electrical(),
    ).write(root, root.parent / "state")


@pytest.mark.parametrize("junction", ["1.5", "1.0001"])
@pytest.mark.parametrize("frame", [None, Point(10, 20)])
def test_open_transition_public_comparison_and_native_refusal(tmp_path, junction, frame):
    original = package(tmp_path / "original", opened())
    moved = package(tmp_path / "moved", opened(junction))
    assert compare(original.semantic_state, moved.semantic_state)
    assert original.semantic_digest != moved.semantic_digest
    row = table(
        sequence(
            table(sequence(original.semantic_state.require("artwork"))[0]).require("entities")
        )[0]
    )
    assert len(sequence(table(row.require("geometry")).require("segments"))) == 2
    assert len(sequence(row.require("segment_widths"))) == 2
    with pytest.raises(PlainEDAError, match="Artwork") as caught:
        native_compare(opened(), opened(junction), frame)
    assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"


def test_equal_width_redundancy_and_variable_run_control(tmp_path):
    for original, split in (
        (stroke([(0, 0), (2, 0)], ["0.1"]), stroke([(0, 0), (1, 0), (2, 0)], ["0.1", "0.1"])),
        (opened(), opened(redundant=True)),
    ):
        left = package(tmp_path / f"left-{len(original.entities[0].geometry.segments)}", original)
        right = package(tmp_path / f"right-{len(split.entities[0].geometry.segments)}", split)
        assert compare(left.semantic_state, right.semantic_state) == ()
        assert left.semantic_digest == right.semantic_digest
        assert native_compare(original, split) == ()
        leaf, authored = right.artworks[0]
        before = leaf.read_bytes()
        assert authored.entities[0].geometry == split.entities[0].geometry
        assert authored.entities[0].segment_widths == split.entities[0].segment_widths
        exported = Sources.resolved(right).write(
            right.root.parent / (right.root.name + "-copy"), tmp_path / "state"
        )
        assert exported.artworks[0][0].read_bytes() == before


def closed_variants():
    points = [(0, 0), (2, 0), (2, 2), (0, 2), (0, 0)]
    shifted = points[1:] + [points[1]]
    return (
        stroke(points, ["0.1", "0.2", "0.3", "0.4"], closed=True),
        stroke(shifted, ["0.2", "0.3", "0.4", "0.1"], closed=True),
        stroke(list(reversed(points)), ["0.4", "0.3", "0.2", "0.1"], closed=True),
        stroke(shifted, ["0.1", "0.2", "0.3", "0.4"], closed=True),
    )


def test_closed_seam_and_reversal_attach_widths_to_edges(tmp_path):
    variants = closed_variants()
    original = package(tmp_path / "original", variants[0])
    for index, artwork in enumerate(variants):
        candidate = package(tmp_path / str(index), artwork)
        assert native_compare(artwork, artwork) == ()
        if index == 3:
            assert compare(original.semantic_state, candidate.semantic_state)
            assert original.semantic_digest != candidate.semantic_digest
            with pytest.raises(PlainEDAError):
                native_compare(variants[0], artwork)
        else:
            assert compare(original.semantic_state, candidate.semantic_state) == ()
            assert original.semantic_digest == candidate.semantic_digest
            assert native_compare(variants[0], artwork) == ()


def test_cline_geometry_is_independent_of_unchanged_net_membership(tmp_path):
    original, moved = opened("2", cline=True), opened("2.5", cline=True)
    left = package(tmp_path / "original", original)
    right = package(tmp_path / "moved", moved)
    assert compare(left.semantic_state, right.semantic_state)
    assert left.semantic_digest != right.semantic_digest
    assert native_compare(original, original) == ()
    with pytest.raises(PlainEDAError) as caught:
        native_compare(original, moved)
    assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"


def board(root, footprint):
    path = root / "board.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    relationship = Table(
        (
            ("id", "r0402"),
            ("ref", str(footprint.root / "footprint.toml")),
            ("schema", "plaineda/footprint/1"),
        )
    )
    path.write_text(
        dumps(board_source.blank("Stroke", "stroke").with_field("footprints", (relationship,))),
        encoding="utf-8",
    )
    return board_source.load(path)


def test_board_definition_and_shared_ref_guard(tmp_path):
    original = package(tmp_path / "supplier", opened())
    moved = package(tmp_path / "edited", opened("1.5"))
    left = board(tmp_path / "left", original)
    right = board(tmp_path / "right", moved)
    assert board_compare(left.value, right.value)
    assert left.semantic_digest != right.semantic_digest
    before = {p: p.read_bytes() for p in original.root.rglob("*") if p.is_file()}
    output = board_source.write_source(left.value, tmp_path / "unchanged/board.toml")
    assert table(sequence(load(output).require("footprints"))[0]).get("ref")
    assert board_source.load(output).semantic_digest == left.semantic_digest
    definition = replace(left.value.footprints[0], footprint=moved)
    destination = tmp_path / "refused/board.toml"
    with pytest.raises(PlainEDAError) as caught:
        board_source.write_source(replace(left.value, footprints=(definition,)), destination)
    assert caught.value.diagnostic.code == "BOARD_SHARED_SOURCE_CHANGED"
    assert not destination.exists()
    assert all(p.read_bytes() == content for p, content in before.items())


def cli(*args):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = main([*map(str, args), "--json"])
    return code, json.loads(output.getvalue())


def test_public_inspection_and_diff_keep_transition_and_summary_width(tmp_path):
    original = package(tmp_path / "original", opened())
    moved = package(tmp_path / "moved", opened("1.0001"))
    code, inspection = cli("inspect", original.root)
    assert code == 0
    row = inspection["artwork"][0]["entities"][0]
    assert len(row["geometry"]["segments"]) == len(row["segment_widths"]) == 2
    assert row["geometry"]["segments"][0]["end"] == [1, 0]
    assert row["width"] == row["segment_widths"][0] == 0.1
    code, diff = cli("diff", original.root, moved.root)
    assert code == 2
    assert diff["equivalent"] is False
    assert any("geometry.segments" in change["path"] for change in diff["changes"])
    closed = package(tmp_path / "closed", closed_variants()[0])
    code, inspection = cli("inspect", closed.root)
    assert code == 0
    row = inspection["artwork"][0]["entities"][0]
    assert row["width"] == row["segment_widths"][0]


def test_closed_redundant_vertex_across_seam_preserves_assignments(tmp_path):
    original = closed_variants()[0]
    seam = stroke(
        [(1, 0), (2, 0), (2, 2), (0, 2), (0, 0), (1, 0)],
        ["0.1", "0.2", "0.3", "0.4", "0.1"],
        closed=True,
    )
    left, right = package(tmp_path / "left", original), package(tmp_path / "right", seam)
    assert left.semantic_digest == right.semantic_digest
    assert native_compare(original, seam) == ()
    changed = replace(
        seam.entities[0], segment_widths=tuple(map(D, ["0.1", "0.2", "0.3", "0.4", "0"]))
    )
    with pytest.raises(PlainEDAError):
        native_compare(original, replace(seam, entities=(changed,)))


def test_retrace_and_zero_width_transition_remain_semantic():
    forward = stroke([(0, 0), (2, 0)], [0])
    retrace = stroke([(0, 0), (2, 0), (1, 0), (2, 0)], [0, 0, 0])
    varied = stroke([(0, 0), (1, 0), (2, 0)], [0, "0.1"])
    for actual in (retrace, varied):
        with pytest.raises(PlainEDAError):
            native_compare(forward, actual)


@pytest.mark.parametrize("curved", ["arc", "cubic"])
def test_closed_curved_reversal_preserves_widths_and_authored_codec(curved):
    start, end = Point(0, 0), Point(2, 0)
    edge = (
        Arc(start, end, Point(1, 0))
        if curved == "arc"
        else Cubic(start, Point(0, 1), Point(2, 1), end)
    )
    reverse = (
        Arc(end, start, edge.center, not edge.clockwise)
        if isinstance(edge, Arc)
        else Cubic(end, edge.control2, edge.control1, start)
    )
    left = Entity(
        None,
        Kind.LINE,
        LAYER,
        Curve((edge, Line(end, start)), True),
        D("0.1"),
        segment_widths=(D("0.1"), D("0.3")),
    )
    right = replace(
        left,
        geometry=Curve((Line(start, end), reverse), True),
        width=D("0.3"),
        segment_widths=(D("0.3"), D("0.1")),
    )
    before = entity_data(left), entity_data(right)
    with localcontext() as context:
        context.prec = 2
        assert entity_witness_data(left) == entity_witness_data(right)
    assert before == (entity_data(left), entity_data(right))
    assert (
        native_compare(
            Artwork(LAYER, UNITS, (left,), LAYER), Artwork(LAYER, UNITS, (right,), LAYER)
        )
        == ()
    )


def test_board_reopened_definition_mismatch_refuses_before_publication(tmp_path):
    # A deterministic external-port double exercises the real Board build judge.
    from plaineda.board import engine
    from tests.unit.test_board_engine import FakePort

    original = package(tmp_path / "original", opened())
    moved = package(tmp_path / "moved", opened("1.5"))
    left = board(tmp_path / "left", original)
    right = board(tmp_path / "right", moved)
    port = FakePort(left.value)
    destination = tmp_path / "result.brd"
    engine.build(tmp_path / "left/board.toml", destination, tmp_path / "state", port)
    before = destination.read_bytes()
    port.reopened_board = right.value
    with pytest.raises(PlainEDAError) as caught:
        engine.build(
            tmp_path / "left/board.toml", destination, tmp_path / "state", port, replace=True
        )
    assert caught.value.diagnostic.code == "BOARD_NATIVE_SEMANTIC_MISMATCH"
    assert "footprints" in caught.value.diagnostic.location
    assert destination.read_bytes() == before


def test_registered_analytic_allowance_keeps_width_assignments():
    start, end = Point(D("-74.64"), D("-91.54")), Point(D("74.65"), D("-91.54"))
    arc = Arc(start, end, Point(D("0.005"), D("-0.003575436575374")), True)
    left = Entity(
        None,
        Kind.LINE,
        LAYER,
        Curve((arc, Line(end, start)), True),
        D("0.1"),
        segment_widths=(D("0.1"), D("0.3")),
    )
    changed_arc = replace(arc, center=Point(arc.center.x, D("-0.0035754365753746242")))
    right = replace(left, geometry=Curve((changed_arc, Line(end, start)), True))
    # This characterized allowance is independent of artwork width and uses mil/2.
    units = Units("mil", 2)
    original, actual = Artwork(LAYER, units, (left,), LAYER), Artwork(LAYER, units, (right,), LAYER)
    frame = Point(D("0.01"), D("13.28"))
    records = native_compare(original, actual, frame)
    assert len(records) == 1
    assert records[0].field.endswith("center.y")
    with pytest.raises(PlainEDAError):
        native_compare(original, actual)
    wrong = replace(right, width=D("0.3"), segment_widths=(D("0.3"), D("0.1")))
    with pytest.raises(PlainEDAError):
        native_compare(original, replace(actual, entities=(wrong,)), frame)


def test_equivalent_closed_shared_ref_keeps_supplier_bytes(tmp_path):
    variants = closed_variants()
    original = package(tmp_path / "supplier", variants[0])
    left = board(tmp_path / "board", original)
    for index, artwork in enumerate(variants[1:]):
        candidate = package(tmp_path / f"candidate-{index}", artwork)
        definition = replace(left.value.footprints[0], footprint=candidate)
        value = replace(left.value, footprints=(definition,))
        target = tmp_path / f"output-{index}/board.toml"
        if index < 2:
            result = board_source.write_source(value, target)
            assert board_source.load(result).semantic_digest == left.semantic_digest
            assert table(sequence(load(result).require("footprints"))[0]).get("ref")
        else:
            with pytest.raises(PlainEDAError) as caught:
                board_source.write_source(value, target)
            assert caught.value.diagnostic.code == "BOARD_SHARED_SOURCE_CHANGED"
