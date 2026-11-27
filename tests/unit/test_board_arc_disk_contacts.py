"""Exact Arc/disk interiors preserve bounded same-net contact partitions."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext

import pytest

from plaineda.board import model as m
from plaineda.board import source, unit_conversion
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack
from tests.fixtures.board_component import component_sources


def point(x, y=0):
    return Point(D(x), D(y))


def contact_board(root, kind="copper", *, clockwise=False, reverse=False, y=None):
    start, end = point(1), point(-1)
    if reverse:
        start, end = end, start
        clockwise = not clockwise
    arc = Arc(start, end, point(0), clockwise)
    at = point(0, y if y is not None else (-1 if clockwise != reverse else 1))
    route = m.Route("A", "TOP", D(".104"), (m.RouteSegment(arc),))
    value = m.Board(
        EntityId("board:arc-disk"),
        "Arc disk",
        Units("mm", 4),
        logical=m.BoardLogical((m.Net("A"), m.Net("B"))),
        routing=m.BoardRouting((route,)),
    )
    if kind == "copper":
        value = replace(
            value,
            copper=m.BoardCopper((m.CopperShape("A", "TOP", Circle(at, D(".103"))),)),
        )
    elif kind == "via":
        recipe = Padstack(
            EntityId("padstack:disk"),
            "DISK",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D(".04"), D(".04"), "PLATED", point(0)),
            (Pad("TOP", "REGULAR", "CIRCLE", D(".206"), D(".206"), point(0)),),
        )
        value = replace(
            value,
            padstacks=(recipe,),
            routing=replace(value.routing, vias=(m.Via("A", at, recipe.name, "TOP", "TOP"),)),
        )
    else:
        base = component_sources()
        recipe = replace(
            base.padstacks[0],
            pads=(Pad("TOP", "REGULAR", "CIRCLE", D(".206"), D(".206"), point(0)),),
        )
        package = replace(
            base,
            padstacks=(recipe,),
            pins=(replace(base.pins[0], position=point(0), rotation=D("37.5")),),
        ).write(root / "definition", root / "state")
        value = replace(
            value,
            footprints=(m.FootprintDefinition(package.id, package),),
            placement=m.BoardPlacement((m.Component("U1", package.id.value, at),)),
            logical=m.BoardLogical((m.Net("A", ("U1.1",)), m.Net("B"))),
        )
    if kind == "component":
        return source.load(source.write_source(value, root / "owned" / "board.toml")).value
    return source.from_data(source.data(value))


@pytest.mark.parametrize(
    "center,radius,expected",
    [
        ((3, 4), ".0001", True),
        (("3.3", "4.4"), ".5", True),
        (("3.30006", "4.40008"), ".5", False),
        (("2.7", "3.6"), ".5", True),
        (("2.69994", "3.59992"), ".5", False),
        ((0, 0), "5", True),
        ((0, 0), "4.9999", False),
        ((3, -4), ".0001", False),
        (("5.1", "-.1"), ".15", True),
        (("5.1", "-.1"), ".14", False),
    ],
)
def test_exact_radial_inner_outer_sector_and_endpoint_contacts(center, radius, expected):
    arc = Arc(point(5), point(0, 5), point(0))
    disk = Circle(point(*center), D(radius))
    with localcontext() as context:
        context.prec = 3
        for signal in context.traps:
            context.traps[signal] = True
        context.clear_flags()
        assert unit_conversion._exact_arc_disk_contact(arc, D(0), disk, D(0)) is expected
        assert not any(context.flags.values())


@pytest.mark.parametrize("clockwise,expected", [(False, False), (True, True)])
def test_major_sweeps_and_reversed_endpoints(clockwise, expected):
    arc = Arc(point(5), point(0, 5), point(0), clockwise)
    disk = Circle(point(3, -4), D(".0001"))
    assert unit_conversion._exact_arc_disk_contact(arc, D(0), disk, D(0)) is expected
    assert (
        unit_conversion._exact_arc_disk_contact(
            Arc(arc.end, arc.start, arc.center, not clockwise), D(0), disk, D(0)
        )
        is expected
    )


def test_sector_membership_near_sweep_boundary_controls_radial_contact():
    arc = Arc(point(1), point(0, 1), point(0))
    radius = D("999.0005002")
    assert (
        unit_conversion._exact_arc_disk_contact(arc, D(0), Circle(point(1000, 1), radius), D(0))
        is True
    )
    assert (
        unit_conversion._exact_arc_disk_contact(arc, D(0), Circle(point(1000, -1), radius), D(0))
        is False
    )


@pytest.mark.parametrize(
    "y,radius,expected",
    [("1.5", ".08", False), ("1.5", ".09", True), ("0", "1.4142", False), ("0", "1.4143", True)],
)
def test_irrational_radius_is_not_rounded(y, radius, expected):
    arc = Arc(point(1, 1), point(-1, 1), point(0))
    assert (
        unit_conversion._exact_arc_disk_contact(arc, D(0), Circle(point(0, y), D(radius)), D(0))
        is expected
    )


@pytest.mark.parametrize("kind", ["copper", "via", "component"])
@pytest.mark.parametrize("clockwise", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_preserved_interior_contacts_convert_after_public_reload(
    tmp_path, kind, clockwise, reverse
):
    value = contact_board(tmp_path, kind, clockwise=clockwise, reverse=reverse)
    path = source.write_source(value, tmp_path / "authored" / "board.toml")
    loaded = source.load(path).value
    converted = unit_conversion.convert_board_units(loaded, Units("mm", 2), source_only=True)
    assert converted.board.units == Units("mm", 2)
    assert converted.board.routing.routes[0].width == D(".10")
    assert any(row.quantized for row in converted.report)


@pytest.mark.parametrize("kind", ["copper", "via", "component"])
def test_real_one_grid_interior_open_still_refuses(tmp_path, kind):
    value = contact_board(tmp_path, kind, y="1.155")
    with pytest.raises(PlainEDAError) as caught:
        unit_conversion.convert_board_units(value, Units("mm", 2), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"


def test_noncontacts_inside_arc_bounds_are_not_invented_as_source_contacts(tmp_path):
    value = contact_board(tmp_path)
    shape = replace(value.copper.shapes[0], boundary=Circle(point(".4", ".4"), D(".103")))
    value = replace(value, copper=m.BoardCopper((shape,)))
    assert unit_conversion.convert_board_units(value, Units("mm", 2)).board.units == Units("mm", 2)


def test_relocated_source_only_fixed_point_and_independent_cross_net_refusal(tmp_path):
    value = contact_board(tmp_path)
    path = source.write_source(value, tmp_path / "original" / "board.toml")
    before = {p.name: p.read_bytes() for p in path.parent.rglob("*.toml")}
    converted = unit_conversion.convert_board_units(
        source.load(path).value, Units("um", 2), source_only=True
    )
    emitted = source.write_source(converted.board, tmp_path / "emitted" / "board.toml")
    shutil.copytree(emitted.parent, tmp_path / "relocated")
    assert before == {p.name: p.read_bytes() for p in path.parent.rglob("*.toml")}
    shutil.rmtree(path.parent)
    shutil.rmtree(emitted.parent)
    loaded = source.load(tmp_path / "relocated" / emitted.name)
    loaded.snapshot.verify()
    assert all(item.path.is_relative_to(tmp_path / "relocated") for item in loaded.snapshot.inputs)
    again = unit_conversion.convert_board_units(loaded.value, Units("um", 2), source_only=True)
    assert source.data(again.board) == source.data(loaded.value)
    wrong = replace(value.copper.shapes[0], net="B", boundary=Circle(point(0, "1.1599"), D(".106")))
    with pytest.raises(PlainEDAError) as caught:
        unit_conversion.convert_board_units(
            replace(value, copper=m.BoardCopper((wrong,))), Units("mm", 2)
        )
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"


def test_invalid_radius_contract_has_no_exact_contact_witness():
    arc = Arc(point(1), point(0, 2), point(0))
    assert unit_conversion._exact_arc_disk_contact(arc, D(0), Circle(point(0), D(1)), D(0)) is None


def test_enclosing_disk_and_irrational_arc_radius_convert_without_rounded_geometry(tmp_path):
    value = contact_board(tmp_path)
    enclosing = replace(value.copper.shapes[0], boundary=Circle(point(0), D(2)))
    assert unit_conversion.convert_board_units(
        replace(value, copper=m.BoardCopper((enclosing,))), Units("mm", 2)
    ).board.units == Units("mm", 2)
    route = replace(
        value.routing.routes[0],
        segments=(m.RouteSegment(Arc(point(1, 1), point(-1, 1), point(0))),),
    )
    interior = replace(value.copper.shapes[0], boundary=Circle(point(0, "1.5"), D(".103")))
    value = replace(value, routing=m.BoardRouting((route,)), copper=m.BoardCopper((interior,)))
    with localcontext() as context:
        context.prec = 4
        for signal in context.traps:
            context.traps[signal] = True
        context.clear_flags()
        assert unit_conversion.convert_board_units(value, Units("mm", 2)).board.units == Units(
            "mm", 2
        )
        assert not any(context.flags.values())
