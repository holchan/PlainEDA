"""Public source conversion preserves bounded physical SMD contact partitions."""

from dataclasses import replace
from decimal import Decimal as D
from decimal import getcontext
from fractions import Fraction
from pathlib import Path as FilePath

import pytest

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.board.source import data, from_data
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.geometry import Circle, Line, Path, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.package import read as read_footprint
from plaineda.footprint.sources import Sources
from tests.fixtures.board_component import component_board


def point(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


def accepted(board: m.Board) -> m.Board:
    return from_data(data(board), footprints=board.footprints)


def test_mixed_unit_land_requires_located_conversion_proof(tmp_path: FilePath) -> None:
    board = component_board(tmp_path)
    board = accepted(
        replace(
            board,
            units=Units("mil", 4),
            logical=m.BoardLogical(nets=(m.Net("A", pins=("R1.1",)), m.Net("B"))),
        )
    )
    converted = convert_board_units(board, Units("mm", 4), source_only=True).board
    footprint = converted.footprints[0].footprint
    assert component_pin_position(
        converted,
        converted.placement.components[0],
        footprint,
        Sources.resolved(footprint).pins[0],
    ) == point(".008", ".508")
    assert Fraction("32.312") * Fraction(".0254") - Fraction(".0254") / 2 == Fraction(".8080248")
    route = m.Route(
        "B",
        "TOP",
        D(1),
        (m.RouteSegment(Line(point(0, "32.312"), point(1, "32.312"))),),
    )
    board = accepted(replace(board, routing=m.BoardRouting((route,))))
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, Units("mm", 4), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
    assert caught.value.diagnostic.location == "placement.components[R1].pins[1]"


def contact_board(root: FilePath, shape: str, *, override: bool = False) -> m.Board:
    recipe = Padstack(
        EntityId("padstack:contact"),
        "CONTACT",
        "SMD",
        Drill("NONE", D(0), D(0), "NON_PLATED", point(0)),
        (Pad("TOP", "REGULAR", shape, D(".06"), D(".06"), point(".04")),),
    )
    pin = Pin(
        EntityId("pin:1"),
        0,
        "NUMBERED",
        "1",
        "",
        PadstackRef(recipe.name),
        point(".04"),
        D(0),
        False,
        PinText(1, point(0), D(0), False, "LEFT"),
    )
    sources = replace(
        Sources.empty(EntityId("contact-package"), "Contact", Units("mm", 4)),
        padstacks=(recipe,),
        pins=(pin,),
    )
    footprint = sources.write(root / "package", root / "state")
    return accepted(
        m.Board(
            EntityId("board:contacts"),
            "Contacts",
            Units("mm", 4),
            footprints=(m.FootprintDefinition(footprint.id, footprint),),
            padstacks=(replace(recipe, id=EntityId("padstack:replacement"), name="REPLACEMENT"),)
            if override
            else (),
            placement=m.BoardPlacement(
                (
                    m.Component(
                        "U1",
                        footprint.id.value,
                        point(".04"),
                        pin_overrides=(m.PinOverride("1", padstack="REPLACEMENT"),)
                        if override
                        else (),
                    ),
                )
            ),
            logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1",)),)),
            routing=m.BoardRouting(
                (
                    m.Route(
                        "A",
                        "TOP",
                        D(".06"),
                        (m.RouteSegment(Line(point(".18"), point(".18", 1))),),
                    ),
                )
            ),
        )
    )


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("override", [False, True])
@pytest.mark.parametrize("side", [m.Side.TOP, m.Side.BOTTOM])
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_implicit_smd_contact_open_is_refused(
    tmp_path: FilePath,
    shape: str,
    override: bool,
    side: m.Side,
    rotation: int,
) -> None:
    board = contact_board(tmp_path, shape, override=override)

    def transform(p: Point) -> Point:
        x, y = p.x, p.y
        if side == m.Side.BOTTOM:
            x = -x
        for _ in range(rotation // 90):
            x, y = -y, x
        return Point(x, y)

    component = replace(
        board.placement.components[0], at=transform(point(".04")), side=side, rotation=D(rotation)
    )
    route = replace(
        board.routing.routes[0],
        layer=side.value.upper(),
        segments=(m.RouteSegment(Line(transform(point(".18")), transform(point(".18", 1)))),),
    )
    board = accepted(
        replace(board, placement=m.BoardPlacement((component,)), routing=m.BoardRouting((route,)))
    )
    assert Fraction(".18") - sum((Fraction(".04"),) * 3) == Fraction(".06")
    assert Fraction(".2") > Fraction(".1")
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("bridge", ["line", "circle", "rectangle"])
def test_smd_contact_alternate_paths_survive(tmp_path: FilePath, shape: str, bridge: str) -> None:
    board = contact_board(tmp_path, shape)
    if bridge == "line":
        route = m.Route("A", "TOP", D(".2"), (m.RouteSegment(Line(point(0), point(1))),))
        board = replace(board, routing=m.BoardRouting((*board.routing.routes, route)))
    else:
        boundary = Circle(point(0), D(1))
        if bridge == "rectangle":
            corners = (point(-1, -1), point(1, -1), point(1, 1), point(-1, 1))
            boundary = Path(
                tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)), closed=True
            )
        board = replace(board, copper=m.BoardCopper((m.CopperShape("A", "TOP", boundary),)))
    converted = convert_board_units(accepted(board), Units("mm", 1), source_only=True)
    accepted(converted.board)


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
def test_pin_conversion_reports_and_exact_source_reconstruction(
    tmp_path: FilePath, shape: str
) -> None:
    board = contact_board(tmp_path, shape)
    converted = convert_board_units(board, Units("um", 2), source_only=True)
    assert converted.report
    assert not any(row.quantized for row in converted.report)
    restored = convert_board_units(accepted(converted.board), board.units, source_only=True).board
    assert restored.placement == board.placement
    assert restored.routing == board.routing
    source_pins = Pin.read_all(board.footprints[0].footprint.section("pins"))
    restored_pins = Pin.read_all(restored.footprints[0].footprint.section("pins"))
    assert tuple(pin.document() for pin in restored_pins) == tuple(
        pin.document() for pin in source_pins
    )
    assert (
        Sources.resolved(restored.footprints[0].footprint).padstacks[0].pads
        == Sources.resolved(board.footprints[0].footprint).padstacks[0].pads
    )


def test_explicit_pin_anchor_retains_existing_diagnostic(tmp_path: FilePath) -> None:
    board = contact_board(tmp_path, "CIRCLE")
    route = replace(
        board.routing.routes[0],
        start_pin="U1.1",
        segments=(m.RouteSegment(Line(point(".08"), point(".08", 1))),),
    )
    board = accepted(replace(board, routing=m.BoardRouting((route,))))
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_INVALID_ROUTE_ENDPOINT"


def test_occurrence_override_does_not_reuse_sibling_recipe(tmp_path: FilePath) -> None:
    board = contact_board(tmp_path, "CIRCLE", override=True)
    small = board.padstacks[0]
    large = replace(
        small, pads=tuple(replace(pad, width=D(".6"), height=D(".6")) for pad in small.pads)
    )
    sibling = replace(board.placement.components[0], refdes="U2", at=point(10), pin_overrides=())
    board = accepted(
        replace(
            board,
            padstacks=(large,),
            placement=m.BoardPlacement((*board.placement.components, sibling)),
            logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1", "U2.1")),)),
        )
    )
    convert_board_units(board, Units("mm", 1), source_only=True)


def test_footprint_and_placement_losses_trigger_contact_guard(tmp_path: FilePath) -> None:
    board = contact_board(tmp_path, "CIRCLE")
    route = replace(
        board.routing.routes[0],
        width=D(".1"),
        segments=(m.RouteSegment(Line(point(".2"), point(".2", 1))),),
    )
    board = accepted(replace(board, routing=m.BoardRouting((route,))))
    assert Fraction(".2") - Fraction(".12") == (Fraction(".1") + Fraction(".06")) / 2
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(board, Units("mm", 1), source_only=True)


def test_explicit_package_recipe_override_is_checked(tmp_path: FilePath) -> None:
    board = contact_board(tmp_path, "CIRCLE")
    component = replace(
        board.placement.components[0], pin_overrides=(m.PinOverride("1", padstack="CONTACT"),)
    )
    board = accepted(replace(board, placement=m.BoardPlacement((component,))))
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(board, Units("mm", 1), source_only=True)


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
def test_pin_via_bridge_respects_layer_span(tmp_path: FilePath, shape: str) -> None:
    board = contact_board(tmp_path, shape)
    recipe = Padstack(
        EntityId("padstack:bridge"),
        "BRIDGE",
        "THROUGH_VIA",
        Drill("CIRCLE_DRILL", D(".1"), D(".1"), "PLATED", point(0)),
        tuple(
            Pad(layer, "REGULAR", shape, D(".6"), D(".6"), point(0)) for layer in ("TOP", "BOTTOM")
        ),
    )
    # Only the via spans layers. The SMD pin remains a single TOP conductor.
    bottom = replace(board.routing.routes[0], layer="BOTTOM")
    board = accepted(
        replace(
            board,
            padstacks=(recipe,),
            routing=m.BoardRouting((bottom,), (m.Via("A", point(0), "BRIDGE", "TOP", "BOTTOM"),)),
        )
    )
    convert_board_units(board, Units("mm", 1), source_only=True)
    # No via: physically disjoint layers must not create a required contact.
    isolated = accepted(replace(board, routing=m.BoardRouting((bottom,), ())))
    convert_board_units(isolated, Units("mm", 1), source_only=True)


@pytest.mark.parametrize("kind", ["circle", "rectangle"])
def test_rectangle_copper_tangent_witness_survives(kind: str) -> None:
    corners = (point(0, -1), point(1, -1), point(1, 1), point(0, 1))
    boundary = Path(tuple(Line(corners[i], corners[(i + 1) % 4]) for i in range(4)), closed=True)
    route = m.Route("A", "TOP", D(".2"), (m.RouteSegment(Line(point("-.1", -2), point("-.1", 2))),))
    shape = m.CopperShape("A", "TOP", boundary)
    shapes = (shape,)
    if kind == "circle":
        shapes += (m.CopperShape("A", "TOP", Circle(point("1.1"), D(".1"))),)
    else:
        shifted = tuple(Point(p.x + D(1), p.y) for p in corners)
        shapes += (
            m.CopperShape(
                "A",
                "TOP",
                Path(tuple(Line(shifted[i], shifted[(i + 1) % 4]) for i in range(4)), closed=True),
            ),
        )
    board = accepted(
        m.Board(
            EntityId("board:rectangle"),
            "Rectangle contacts",
            Units("mm", 4),
            logical=m.BoardLogical(nets=(m.Net("A"),)),
            routing=m.BoardRouting((route,)),
            copper=m.BoardCopper(shapes),
        )
    )
    # Width quantization retains the exact rectangular edge contact.
    route = replace(route, width=D(".21"))
    board = accepted(replace(board, routing=m.BoardRouting((route,))))
    convert_board_units(board, Units("mm", 1))


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
def test_metric_replacement_on_imperial_footprint_keeps_exact_contact(
    tmp_path: FilePath, shape: str
) -> None:
    getcontext().clear_flags()
    board = contact_board(tmp_path, shape, override=True)
    local = Sources.resolved(board.footprints[0].footprint)
    recipe = local.padstacks[0]
    local = replace(
        local,
        design=local.design.with_field("units", "mil"),
        padstacks=(replace(recipe, pads=(replace(recipe.pads[0], width=D(60), height=D(60)),)),),
    )
    footprint = local.write(tmp_path / "imperial", tmp_path / "state")
    shared = board.padstacks[0]
    board = accepted(
        replace(
            board,
            footprints=(m.FootprintDefinition(footprint.id, footprint),),
            padstacks=(
                replace(
                    shared,
                    pads=(replace(shared.pads[0], width=D(".6"), height=D(".6")),),
                ),
            ),
            routing=m.BoardRouting(
                (
                    replace(
                        board.routing.routes[0],
                        segments=(m.RouteSegment(Line(point(".1"), point(".1", 1))),),
                    ),
                )
            ),
        )
    )
    # The source center is .04 mm + .04 mil + .04 mm = .081016 mm.
    # The x=.1 mm track stays inside the .6 mm replacement before and after rounding.
    result = convert_board_units(board, Units("mm", 1), source_only=True).board
    assert accepted(result) == result
    assert result.padstacks[0].pads[0].width == D(".6")


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("reference", ["contact", "LegacyContact", "legacycontact"])
def test_accepted_pin_recipe_alias_does_not_skip_contact_certificate(
    tmp_path: FilePath, shape: str, reference: str
) -> None:
    board = contact_board(tmp_path, shape)
    footprint = board.footprints[0].footprint
    recipe = footprint.padstacks[0].path
    assert recipe is not None
    recipe.write_text(dumps(load(recipe).with_field("id", "LegacyContact")), encoding="utf-8")
    pins = next(section.path for section in footprint.sections if section.name == "pins")
    assert pins is not None
    document = load(pins)
    document = document.with_field(
        "pins",
        tuple(
            table(row).with_field("padstack", reference)
            for row in sequence(document.require("pins"))
        ),
    )
    pins.write_text(dumps(document), encoding="utf-8")
    footprint = read_footprint(footprint.root)
    board = accepted(replace(board, footprints=(m.FootprintDefinition(footprint.id, footprint),)))
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
