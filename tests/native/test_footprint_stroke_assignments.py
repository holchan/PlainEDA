"""Opt-in independent reopen gates for width transitions and closed edge assignments."""

import os
import shutil
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Foreign, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import artwork as verify
from plaineda.native.allegro.source_reader import read

pytestmark = pytest.mark.skipif(
    os.environ.get("PLAINEDA_NATIVE_TESTS") != "1", reason="Opt-in Allegro runtime test."
)
UNITS = Units("mm", 4)


def drawing(points, widths, *, closed=False, cline=False):
    vertices = tuple(Point(*map(D, point)) for point in points)
    widths = tuple(map(D, widths))
    layer = "ETCH/TOP" if cline else "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    path = Entity(
        None,
        Kind.CLINE if cline else Kind.LINE,
        layer,
        Curve(tuple(Line(a, b) for a, b in zip(vertices, vertices[1:], strict=False)), closed),
        widths[0],
        net="AUTH_SUPPLY" if cline else "",
        segment_widths=widths,
    )
    entities = (path,)
    if cline:
        entities += (
            Entity(
                None, Kind.SHAPE, layer, Circle(Point(0, 0), D(1)), filled=True, net="AUTH_SUPPLY"
            ),
        )
    return Artwork(layer, UNITS, entities, layer)


def edges(artwork):
    """Read the actual edge/width association independently of canonical normalization."""
    result = []
    for entity in artwork.entities:
        if not isinstance(entity.geometry, Curve):
            continue
        widths = entity.segment_widths or (entity.width,) * len(entity.geometry.segments)
        for edge, width in zip(entity.geometry.segments, widths, strict=True):
            result.append((frozenset((edge.start, edge.end)), width))
    return frozenset(result)


@pytest.mark.parametrize("case", ["open", "one-grid", "closed", "cline"])
def test_independent_reopen_and_cross_verification(case):
    # The coordinator selects an external evidence directory and schedules the host.
    root = Path(os.environ["PLAINEDA_STROKE_EVIDENCE"]) / f"{case}-{uuid4()}"
    print(f"Stroke assignment evidence: {root}", flush=True)
    runtime = Runtime.discover(timeout=120)
    if case == "closed":
        points = [(0, 0), (2, 0), (2, 2), (0, 2), (0, 0)]
        shifted = points[1:] + [points[1]]
        variants = (
            drawing(points, [".1", ".2", ".3", ".4"], closed=True),
            drawing(shifted, [".2", ".3", ".4", ".1"], closed=True),
            drawing(list(reversed(points)), [".4", ".3", ".2", ".1"], closed=True),
            drawing(shifted, [".1", ".2", ".3", ".4"], closed=True),
        )
    else:
        original = "2" if case == "cline" else "1"
        moved = {"open": "1.5", "one-grid": "1.0001", "cline": "2.5"}[case]
        end = 4 if case == "cline" else 2
        variants = tuple(
            drawing([(0, 0), (D(x), 0), (end, 0)], [".1", ".3"], cline=case == "cline")
            for x in (original, moved)
        )
    observed = []
    for index, artwork in enumerate(variants):
        variant = root / str(index)
        source = replace(
            Sources.empty(EntityId("stroke"), "Stroke", UNITS),
            artworks=(artwork,),
            electrical=Electrical((Net(EntityId("supply"), "AUTH_SUPPLY"),))
            if case == "cline"
            else Electrical(),
        )
        package = source.write(variant / "source", root / "state")
        result = build(package, variant / "stroke.dra", root / "state", runtime)
        observation = observe(result.output, variant / "independent-reopen", runtime)
        decoded = read(observation, source.id, source.name).sources
        actual = next(art for art in decoded.artworks if art.layer == artwork.layer)
        assert edges(actual) == edges(artwork)
        assert verify(artwork, actual) == ()
        if case == "cline":
            nets = [
                item
                for item in observation.objects
                if item.attributes.get("objType") == "net"
                and item.attributes.get("name") == "AUTH_SUPPLY"
            ]
            assert len(nets) == 1
            branches = related(nets[0].attributes.get("branches"), observation)
            assert len(branches) == 1
            members = related(branches[0].attributes.get("children"), observation)
            assert sorted(item.attributes.get("objType") for item in members) == ["path", "shape"]
            assert all(
                item.attributes.get("branch") == Foreign(branches[0].locator)
                and item.attributes.get("net") == Foreign(nets[0].locator)
                for item in members
            )
        observed.append(actual)
    for expected_index, expected in enumerate(variants):
        for actual_index, actual in enumerate(observed):
            equivalent = (
                expected_index == actual_index
                or case == "closed"
                and expected_index < 3
                and actual_index < 3
            )
            if equivalent:
                assert verify(expected, actual) == ()
            else:
                with pytest.raises(PlainEDAError) as caught:
                    verify(expected, actual)
                assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"


def test_board_embedded_transition_and_replayed_publication_guard():
    from plaineda.board import engine, source
    from plaineda.board import model as m
    from plaineda.native.allegro.board.port import AllegroBoardPort
    from tests.fixtures.board_component import component_board, component_sources

    root = Path(os.environ["PLAINEDA_STROKE_EVIDENCE"]) / f"board-{uuid4()}"
    print(f"Board stroke assignment evidence: {root}", flush=True)
    port = AllegroBoardPort(Runtime.discover(timeout=240))
    template = component_board(root / "template")
    paths, natives, observations = [], [], []
    for index, junction in enumerate(("1", "1.5")):
        variant = root / str(index)
        art = drawing([(0, 0), (D(junction), 0), (2, 0)], [".1", ".3"])
        base = component_sources()
        footprint = replace(base, artworks=(*base.artworks, art)).write(
            variant / "package", root / "state"
        )
        board = replace(template, footprints=(m.FootprintDefinition(footprint.id, footprint),))
        path = source.write_source(board, variant / "authored/board.toml")
        native = engine.build(path, variant / "board.brd", root / "state", port)
        observed = port.observe_reopened(native, variant / "independent-reopen")
        engine.audit(observed, port)
        actual = next(d for d in observed.board.footprints if d.id == footprint.id).footprint
        actual_art = next(artwork for _, artwork in actual.artworks if artwork.layer == art.layer)
        assert edges(actual_art) == edges(art)
        paths.append(path)
        natives.append(native)
        observations.append(observed)

    class Replay:
        profile = port.profile

        def __init__(self, index):
            self.index = index

        def preflight(self, board):
            port.preflight(board)

        def materialize(self, plan, staging):
            candidate = staging / "replayed.brd"
            shutil.copyfile(natives[self.index], candidate)
            return candidate

        def observe_reopened(self, native, staging):
            return observations[self.index]

    for expected in range(2):
        for actual in range(2):
            destination = root / f"replay-{expected}-{actual}.brd"
            if expected == actual:
                engine.build(paths[expected], destination, root / "state", Replay(actual))
            else:
                with pytest.raises(PlainEDAError) as caught:
                    engine.build(paths[expected], destination, root / "state", Replay(actual))
                assert caught.value.diagnostic.code == "BOARD_NATIVE_SEMANTIC_MISMATCH"
                assert "footprints" in caught.value.diagnostic.location
                assert not destination.exists()
