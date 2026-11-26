"""Independent affine checks of physical package anchors and exact unit conversion."""

from dataclasses import replace
from decimal import Decimal as D
from decimal import Inexact, Rounded, localcontext
from fractions import Fraction
from pathlib import Path
from shutil import copytree

import pytest

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.placement import component_pin_position
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.geometry import Line, Point
from plaineda.core.values import Units
from plaineda.footprint.contacts import Pin
from plaineda.footprint.package import Footprint
from plaineda.footprint.sources import Sources
from tests.fixtures.board_component import component_sources

MM = {
    "mm": Fraction(1),
    "mil": Fraction(127, 5000),
    "in": Fraction(127, 5),
    "um": Fraction(1, 1000),
}
MATRICES = ((1, 0, 0, 1), (0, -1, 1, 0), (-1, 0, 0, -1), (0, 1, -1, 0))


def oracle(
    board: m.Board, component: m.Component, footprint: Footprint, pin: Pin
) -> tuple[Fraction, Fraction]:
    scale = MM[footprint.units.name] / MM[board.units.name]
    a, b, c, d = MATRICES[int(component.rotation) // 90]
    mirror = -1 if component.side == m.Side.BOTTOM else 1
    px, py = Fraction(pin.position.x), Fraction(pin.position.y)
    return (
        Fraction(component.at.x) + scale * (a * mirror * px + b * py),
        Fraction(component.at.y) + scale * (c * mirror * px + d * py),
    )


def frame(root: Path, units: Units, x: D = D(127), y: D = D(-254)) -> Footprint:
    sources: Sources = component_sources()
    extents = table(freeze({"min_x": -17, "min_y": 11, "max_x": 43, "max_y": 59}))
    design = sources.design.with_field("units", units.name).with_field("accuracy", units.accuracy)
    sources = replace(
        sources,
        design=design.with_field("extents", extents),
        artworks=tuple(replace(art, units=units) for art in sources.artworks),
        pins=tuple(
            replace(
                pin,
                position=Point(x if i == 0 else D(-381), y),
                rotation=D(90 if i == 0 else 270),
                mirrored=bool(i),
            )
            for i, pin in enumerate(sources.pins)
        ),
    )
    return sources.write(root / "definition", root / "state")


def board_with(footprint: Footprint, units: Units) -> m.Board:
    components = tuple(
        m.Component(
            f"U{i + 1}", footprint.id.value, Point(D(20 + i * 7), D(-30 + i)), D(angle), side
        )
        for i, (side, angle) in enumerate(
            (side, angle) for side in m.Side for angle in (0, 90, 180, 270)
        )
    )
    return replace(
        from_data(blank("Physical frames", "physical-frames")),
        units=units,
        design=m.BoardDesign(origin=Point(D(31), D(-47))),
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement(components),
    )


@pytest.mark.parametrize("footprint_unit", tuple(MM))
@pytest.mark.parametrize("board_unit", tuple(MM))
def test_affine_oracle_all_units_poses_and_hostile_contexts(
    tmp_path: Path,
    footprint_unit: str,
    board_unit: str,
) -> None:
    footprint = frame(tmp_path, Units(footprint_unit, 0))
    board = board_with(footprint, Units(board_unit, 6))
    pins = Sources.resolved(footprint).pins
    original = footprint.semantic_state
    for component in board.placement.components:
        for pin in pins:
            expected = oracle(board, component, footprint, pin)
            for precision, emin, emax in ((1, 0, 1), (2, -9, 9), (500, -999, 999)):
                with localcontext() as context:
                    context.prec, context.Emin, context.Emax = precision, emin, emax
                    context.clamp = 1
                    for signal in context.traps:
                        context.traps[signal] = True
                    context.clear_flags()
                    before = context.copy()
                    actual = component_pin_position(board, component, footprint, pin)
                    assert actual is not None
                    assert (Fraction(actual.x), Fraction(actual.y)) == expected
                    assert context.flags == before.flags
                    assert context.traps == before.traps
                    assert (context.prec, context.Emin, context.Emax) == (precision, emin, emax)
    assert footprint.semantic_state == original


def test_caller_flags_are_preserved_after_deliberate_seeding(tmp_path: Path) -> None:
    footprint = frame(tmp_path, Units("mil", 4), D(".5"), D("-.2"))
    board = board_with(footprint, Units("mm", 4))
    pin = Sources.resolved(footprint).pins[0]
    component = board.placement.components[-1]
    expected = oracle(board, component, footprint, pin)
    with localcontext() as context:
        context.prec, context.Emin, context.Emax = 1, 0, 1
        for signal in context.traps:
            context.traps[signal] = True
        context.clear_flags()
        context.flags[Inexact] = context.flags[Rounded] = True
        before = context.copy()
        actual = component_pin_position(board, component, footprint, pin)
        assert actual is not None
        assert (Fraction(actual.x), Fraction(actual.y)) == expected
        assert context.flags == before.flags
        assert context.traps == before.traps


def test_exact_conversion_cancels_before_decimal_boundary(tmp_path: Path) -> None:
    footprint = frame(tmp_path, Units("in", 6), D("1" + "0" * 126 + "1e-97"), D(0))
    base = from_data(blank("Exact cancellation", "exact-cancellation"))
    component = m.Component("U1", footprint.id.value, Point(D("-2.54e31"), D(0)))
    board = replace(
        base,
        footprints=(m.FootprintDefinition(footprint.id, footprint),),
        placement=m.BoardPlacement((component,)),
    )
    pin = Sources.resolved(footprint).pins[0]
    assert oracle(board, component, footprint, pin) == (Fraction(D("2.54e-96")), 0)
    for precision in (1, 28, 500):
        with localcontext() as context:
            context.prec, context.Emin, context.Emax = precision, 0, 1
            for signal in context.traps:
                context.traps[signal] = True
            context.clear_flags()
            assert component_pin_position(board, component, footprint, pin) == Point(
                D("2.54e-96"), D(0)
            )
            assert not any(context.flags.values())


@pytest.mark.parametrize("coordinate", ("1e100", "1e-100", "9" * 128 + "e-127"))
def test_accepted_numeric_boundaries_keep_exact_distinctions(
    tmp_path: Path, coordinate: str
) -> None:
    footprint = frame(tmp_path, Units("mm", 4), D(coordinate), D(0))
    base = from_data(blank("Numeric boundaries", "numeric-boundaries"))
    pin = Sources.resolved(footprint).pins[0]
    for side in m.Side:
        for angle in (0, 90, 180, 270):
            component = m.Component(
                "U1", footprint.id.value, Point(D(0), D(0)), side=side, rotation=D(angle)
            )
            accepted = replace(
                base,
                footprints=(m.FootprintDefinition(footprint.id, footprint),),
                placement=m.BoardPlacement((component,)),
            )
            with localcontext() as context:
                context.prec, context.Emin, context.Emax = 1, 0, 1
                for signal in context.traps:
                    context.traps[signal] = True
                context.clear_flags()
                actual = component_pin_position(accepted, component, footprint, pin)
                assert actual is not None
                assert (Fraction(actual.x), Fraction(actual.y)) == oracle(
                    base, component, footprint, pin
                )
                assert not any(context.flags.values())


def test_unrepresentable_exact_positions_refuse_instead_of_rounding(tmp_path: Path) -> None:
    footprint = frame(tmp_path, Units("mm", 4), D("1e-100"), D(0))
    base = board_with(footprint, Units("mm", 4))
    pin = Sources.resolved(footprint).pins[0]
    component = replace(base.placement.components[0], at=Point(D("1e100"), D(0)))
    with pytest.raises(PlainEDAError, match="bounded decimal"):
        component_pin_position(base, component, footprint, pin)
    inches = from_data(blank("Nonterminating conversion", "nonterminating", "in", 4))
    with pytest.raises(PlainEDAError, match="not decimal"):
        component_pin_position(inches, base.placement.components[0], footprint, pin)
    for value in (D("1e101"), D("1e-101"), D("1." + "1" * 128)):
        with pytest.raises(PlainEDAError, match="bounded decimal"):
            Point(value, D(0))


def test_public_route_endpoints_source_rebuild_and_mutation_sensitivity(tmp_path: Path) -> None:
    footprint = frame(tmp_path, Units("mil", 2), D(10), D(-20))
    base = board_with(footprint, Units("mm", 4))
    pins = Sources.resolved(footprint).pins
    routes: list[m.Route] = []
    for component in base.placement.components:
        x, y = oracle(base, component, footprint, pins[0])
        # These fixtures use finite millimeter coordinates with four decimal places.
        start = Point(D(x.numerator) / D(x.denominator), D(y.numerator) / D(y.denominator))
        end = Point(start.x + D(1), start.y)
        routes.append(
            m.Route(
                "SIGNAL",
                component.side.value.upper(),
                D(".2"),
                (m.RouteSegment(Line(start, end)),),
                start_pin=component.refdes + ".1",
            )
        )
    board = replace(
        base,
        logical=m.BoardLogical(
            (
                m.Net(
                    "SIGNAL",
                    tuple(component.refdes + ".1" for component in base.placement.components),
                ),
            )
        ),
        routing=m.BoardRouting(routes=tuple(routes)),
    )
    for precision in (1, 9, 100):
        with localcontext() as context:
            context.prec, context.Emin, context.Emax = precision, -9, 9
            for signal in context.traps:
                context.traps[signal] = True
            context.clear_flags()
            assert replace(board) == board
            assert not any(context.flags.values())
    path = write_source(board, tmp_path / "portable" / "board.toml")
    relocated = tmp_path / "relocated"
    copytree(path.parent, relocated)
    rebuilt = load(relocated / path.name).value
    assert not compare(board, rebuilt)
    first, *siblings = board.placement.components
    for changed in (
        replace(first, side=m.Side.BOTTOM),
        replace(first, rotation=D(90)),
        replace(first, at=Point(D(21), D(-30))),
    ):
        with pytest.raises(PlainEDAError, match="Route endpoint differs"):
            replace(board, placement=m.BoardPlacement((changed, *siblings)))
    assert board.footprints[0].footprint.semantic_state == footprint.semantic_state
    for pin in pins:
        moved = replace(pin, position=Point(pin.position.x + D(1), pin.position.y))
        for component in board.placement.components:
            assert component_pin_position(
                board, component, footprint, moved
            ) != component_pin_position(board, component, footprint, pin)
            assert component_pin_position(
                board, component, footprint, replace(pin, rotation=D(37))
            ) == component_pin_position(board, component, footprint, pin)
