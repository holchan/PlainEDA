"""Supported mixed LINE strokes must remain aligned with Max proxy segments."""

from dataclasses import replace
from decimal import Decimal as D

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import table
from plaineda.core.values import Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Cubic,
    Entity,
    Kind,
    Line,
    Path,
    Point,
    artwork_from_data,
)
from plaineda.native.max.edit_session import open_session, save, write_session
from plaineda.native.max.projection import project, project_entity, verify
from plaineda.native.max.topology import validate_edit


@pytest.mark.parametrize("units", [Units("mm", 4), Units("mil", 2), Units("in", 6), Units("um", 0)])
def test_supported_variable_width_arc_line_can_open_projection(tmp_path, units):
    layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    start = Point(D(-5), D(-5))
    join = Point(D(0), D(-5))
    end = Point(D(-5), D(0))
    geometry = Path((Line(start, join), Arc(join, end, start)))
    entity = Entity(None, Kind.LINE, layer, geometry, D("0.1"), segment_widths=(D("0.1"), D("0.2")))
    source = tmp_path / "artwork.toml"
    artwork_io.write(source, Artwork(layer, units, (entity,), layer))
    loaded = artwork_io.read(source)
    assert loaded.entities[0].segment_widths == (D("0.1"), D("0.2"))
    before = source.read_bytes()
    session = open_session(source)
    envelope = session.envelope(tmp_path / "session.json")
    assert envelope.require("schema") == "plaineda/max-projection/2"
    projected = artwork_from_data(table(envelope.require("projection")))
    proxy = projected.entities[0]
    assert isinstance(proxy.geometry, Path)
    assert len(proxy.segment_widths) == len(proxy.geometry.segments)
    assert proxy.segment_widths[0] == D("0.1")
    assert set(proxy.segment_widths[1:]) == {D("0.2")}
    transport = tmp_path / "session.json"
    write_session(transport, session)
    save(transport, projected, tmp_path / "state")
    assert source.read_bytes() == before
    changed = replace(proxy, width=D("0.15"), segment_widths=(D("0.15"), *proxy.segment_widths[1:]))
    saved = save(transport, replace(projected, entities=(changed,)), tmp_path / "state")
    assert saved.baseline.entities[0].segment_widths == changed.segment_widths
    first = source.read_bytes()
    relocated = tmp_path / "relocated.toml"
    artwork_io.write(relocated, artwork_io.read(source))
    assert relocated.read_bytes() == first


def mixed_entity(closed=False, widths=(D("0.1"), D("0.2"))):
    start, join, end = Point(D(-5), D(-5)), Point(D(0), D(-5)), Point(D(-5), D(0))
    segments = (Line(start, join), Arc(join, end, start))
    if closed:
        segments += (Line(end, start),)
        widths += (D("0.3"),) if widths else ()
    return Entity(
        None,
        Kind.LINE,
        "PACKAGE GEOMETRY/SILKSCREEN_TOP",
        Path(segments, closed),
        widths[0] if widths else D("0.1"),
        segment_widths=widths,
    )


@pytest.mark.parametrize("clockwise", [False, True])
@pytest.mark.parametrize("kind", [Kind.LINE, Kind.ARC])
def test_single_arc_keeps_analytic_fast_path(clockwise, kind):
    source = mixed_entity()
    arc = replace(source.geometry.segments[1], clockwise=clockwise)
    source = replace(
        source,
        kind=kind,
        geometry=Path((arc,)),
        width=D("0.7"),
        segment_widths=(D("0.7"),) if kind is Kind.LINE else (),
    )
    actual = project_entity(source, Units("mm", 4))
    assert actual.geometry is source.geometry
    assert actual.width == D("0.7")
    assert not actual.segment_widths


@pytest.mark.parametrize("clockwise", [False, True])
def test_equal_endpoint_arc_is_invalid_source(clockwise):
    point, center = Point(D(1), D(0)), Point(D(0), D(0))
    with pytest.raises(PlainEDAError) as caught:
        Arc(point, point, center, clockwise)
    assert caught.value.diagnostic.code == "INVALID_ARC"


@pytest.mark.parametrize("offset", [0, 1, 3, -1])
@pytest.mark.parametrize("widths", [(D("0.1"), D("0.2")), ()])
def test_cyclic_noop_restores_analytic_geometry_with_corresponding_strokes(offset, widths):
    source = mixed_entity(True, widths)
    units = Units("mm", 4)
    proxy = project_entity(source, units)
    segments = proxy.geometry.segments
    strokes = proxy.segment_widths
    proxy = replace(
        proxy,
        geometry=Path(segments[offset:] + segments[:offset], True),
        segment_widths=strokes[offset:] + strokes[:offset],
        width=strokes[offset] if strokes else proxy.width,
    )
    baseline = Artwork(source.layer, units, (source,), source.layer)
    actual = validate_edit(baseline, baseline.with_entities((proxy,))).entities[0]
    assert actual == source


@pytest.mark.parametrize("common", [False, True])
def test_width_only_edit_preserves_new_strokes_without_mismatched_analytic_restore(common):
    source = mixed_entity()
    units = Units("mm", 4)
    proxy = project_entity(source, units)
    changed = replace(
        proxy,
        width=D("0.35") if common else proxy.width,
        segment_widths=() if common else (*proxy.segment_widths[:-1], D("0.9")),
    )
    baseline = Artwork(source.layer, units, (source,), source.layer)
    actual = validate_edit(baseline, baseline.with_entities((changed,))).entities[0]
    assert actual == changed
    assert actual.geometry == project(source.geometry, units)


def test_new_variable_widths_on_uniform_source_keep_proxy_members():
    source = mixed_entity(widths=())
    units = Units("mm", 4)
    proxy = project_entity(source, units)
    widths = (D("0.1"),) * (len(proxy.geometry.segments) - 1) + (D("0.7"),)
    changed = replace(proxy, segment_widths=widths)
    baseline = Artwork(source.layer, units, (source,), source.layer)
    assert validate_edit(baseline, baseline.with_entities((changed,))).entities[0] == changed


def test_cyclic_geometry_with_unshifted_widths_is_an_edit_not_a_noop():
    source = mixed_entity(True)
    units = Units("mm", 4)
    proxy = project_entity(source, units)
    segments = proxy.geometry.segments
    changed = replace(proxy, geometry=Path(segments[1:] + segments[:1], True))
    baseline = Artwork(source.layer, units, (source,), source.layer)
    assert validate_edit(baseline, baseline.with_entities((changed,))).entities[0] == changed


@pytest.mark.parametrize("kind", [Kind.LINE, Kind.CLINE])
def test_uniform_width_edit_can_restore_geometry_without_restoring_old_width(kind):
    source = replace(
        mixed_entity(widths=()),
        kind=kind,
        layer="ETCH/TOP" if kind is Kind.CLINE else mixed_entity().layer,
    )
    units = Units("mm", 4)
    proxy = replace(project_entity(source, units), width=D("0.8"))
    baseline = Artwork(source.layer, units, (source,), source.layer)
    actual = validate_edit(baseline, baseline.with_entities((proxy,))).entities[0]
    assert actual.geometry == source.geometry
    assert actual.width == D("0.8")
    assert actual.segment_widths == ()


def test_reversed_closed_line_keeps_evaluated_strokes_without_restoring_order():
    source = mixed_entity(True)
    units = Units("mm", 4)
    proxy = project_entity(source, units)
    segments = tuple(
        Cubic(s.end, s.control2, s.control1, s.start)
        if isinstance(s, Cubic)
        else Line(s.end, s.start)
        for s in reversed(proxy.geometry.segments)
    )
    strokes = tuple(reversed(proxy.segment_widths))
    changed = replace(
        proxy, geometry=Path(segments, True), width=strokes[0], segment_widths=strokes
    )
    verify(source.geometry, changed.geometry, units)
    baseline = Artwork(source.layer, units, (source,), source.layer)
    assert validate_edit(baseline, baseline.with_entities((changed,))).entities[0] == changed
