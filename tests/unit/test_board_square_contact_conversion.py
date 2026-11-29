"""Exact Board contact certificates for literal square pad geometry."""

from dataclasses import replace
from decimal import Decimal as D
from fractions import Fraction as F
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.conversion_topology import component_contact_items
from plaineda.board.placement import component_pin_position
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.sources import Sources


def point(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


def square_recipe(
    name: str,
    *,
    width: str = ".04",
    offset: Point | None = None,
    usage: str = "SMD",
    drill: Drill | None = None,
    selectors: tuple[str, ...] = ("TOP",),
    span_locked: bool = False,
) -> Padstack:
    return Padstack(
        EntityId(f"padstack:{name.casefold()}"),
        name,
        usage,
        drill or Drill("NONE", D(0), D(0), "NON_PLATED", point(0)),
        tuple(
            Pad(selector, "REGULAR", "SQUARE", D(width), D(width), offset or point(0))
            for selector in selectors
        ),
        span_locked=span_locked,
    )


def footprint(
    root: Path,
    name: str,
    units: Units,
    recipe: Padstack,
    pins: tuple[Pin, ...],
) -> m.FootprintDefinition:
    value = replace(
        Sources.empty(EntityId(name), name, units),
        padstacks=(recipe,),
        pins=pins,
    )
    result = value.write(root / name, root / "state")
    return m.FootprintDefinition(result.id, result)


def pin(
    number: str,
    padstack: str,
    *,
    position: Point | None = None,
    rotation: str = "0",
    mirrored: bool = False,
) -> Pin:
    return Pin(
        EntityId(f"pin:{number}"),
        0,
        "NUMBERED",
        number,
        "",
        PadstackRef(padstack),
        position or point(0),
        D(rotation),
        mirrored,
        PinText(1, point(0), D(0), False, "LEFT"),
    )


def public(board: m.Board, root: Path) -> m.Board:
    path = source.write_source(board, root / "board.toml")
    return source.load(path).value


def smd_board(
    root: Path,
    *,
    owner: str = "inherited",
    side: m.Side = m.Side.TOP,
    rotation: int | str = 0,
    local_rotation: str = "0",
    component_at: Point | None = None,
    pin_position: Point | None = None,
    pad_offset: Point | None = None,
    pad_width: str = ".04",
    route: m.Route | None = None,
) -> m.Board:
    board_units = Units("mm", 4)
    base_units = Units("mil", 4) if owner == "inherited_mil" else Units("mm", 4)
    base_recipe = square_recipe(
        "CONTACT",
        width="5" if owner == "inherited_mil" else pad_width,
        offset=pad_offset or (point(0) if owner == "board" else point(0)),
    )
    placed = footprint(
        root,
        "placed",
        base_units,
        base_recipe,
        (pin("1", "CONTACT", position=pin_position, rotation=local_rotation),),
    )
    definitions = [placed]
    board_padstacks: tuple[Padstack, ...] = ()
    overrides: tuple[m.PinOverride, ...] = ()
    if owner == "board":
        replacement = square_recipe("BOARD_CONTACT", width=pad_width, offset=pad_offset or point(0))
        board_padstacks = (replacement,)
        overrides = (m.PinOverride("1", padstack=replacement.name),)
    elif owner == "remote":
        replacement = square_recipe("REMOTE_CONTACT", width="5", offset=pad_offset or point(0))
        definitions.append(
            footprint(
                root,
                "donor",
                Units("mil", 4),
                replacement,
                (pin("1", replacement.name),),
            )
        )
        overrides = (m.PinOverride("1", padstack=replacement.name),)
    component = m.Component(
        "U1",
        placed.id.value,
        component_at or point(0),
        D(rotation),
        side,
        pin_overrides=overrides,
    )
    return public(
        m.Board(
            EntityId("board:square-contact"),
            "Square contact",
            board_units,
            technology=m.BoardTechnology(
                layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
            ),
            footprints=tuple(definitions),
            padstacks=board_padstacks,
            placement=m.BoardPlacement((component,)),
            logical=m.BoardLogical(
                nets=(
                    m.Net("A", pins=("U1.1",)),
                    *((m.Net(route.net),) if route is not None and route.net != "A" else ()),
                )
            ),
            routing=m.BoardRouting((route,) if route is not None else ()),
        ),
        root / "source",
    )


def start_points(item: tuple[object, ...]) -> set[Point]:
    geometry = item[2]
    assert isinstance(geometry, m.CopperShape)
    assert isinstance(geometry.boundary, GeometryPath)
    return {segment.start for segment in geometry.boundary.segments}


def turned(x: F, y: F, turns: int) -> tuple[F, F]:
    for _ in range(turns % 4):
        x, y = -y, x
    return x, y


@pytest.mark.parametrize("owner", ["inherited", "inherited_mil", "board", "remote"])
def test_square_smd_conversion_uses_declaring_recipe_units(owner: str, tmp_path: Path) -> None:
    board = smd_board(tmp_path, owner=owner)
    contact = component_contact_items(board, 0)[0]
    points = start_points(contact)
    owner_units = Units("mm", 4) if owner in {"inherited", "board"} else Units("mil", 4)
    scale = F(owner_units.millimeters) / F(board.units.millimeters)
    half = F(".04") * scale / 2 if owner in {"inherited", "board"} else F(5) * scale / 2
    assert {F(value.x) for value in points} == {-half, half}
    assert {F(value.y) for value in points} == {-half, half}

    result = convert_board_units(board, Units("um", 2), source_only=True)
    converted = result.board
    assert not any(row.quantized for row in result.report)
    converted_contact = component_contact_items(converted, 0)[0]
    assert {
        (F(value.x) * F(converted.units.millimeters), F(value.y) * F(converted.units.millimeters))
        for value in start_points(converted_contact)
    } == {
        (F(value.x) * F(board.units.millimeters), F(value.y) * F(board.units.millimeters))
        for value in points
    }


@pytest.mark.parametrize("side", [m.Side.TOP, m.Side.BOTTOM])
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("local_rotation", ["0", "90", "180", "270"])
def test_square_smd_exact_quarter_turn_pose(
    side: m.Side, rotation: int, local_rotation: str, tmp_path: Path
) -> None:
    offset = point(".01", ".02")
    local_position = point(".03", "-.01")
    board = smd_board(
        tmp_path,
        side=side,
        rotation=rotation,
        local_rotation=local_rotation,
        component_at=point("10", "20"),
        pin_position=local_position,
        pad_offset=offset,
    )
    contact = component_contact_items(board, 0)[0]
    component = board.placement.components[0]
    footprint_value = board.footprints[0].footprint
    package_pin = Pin.read_all(footprint_value.section("pins"))[0]
    anchor = component_pin_position(board, component, footprint_value, package_pin)
    assert anchor is not None

    local_turns = int(D(local_rotation) / 90)
    x, y = turned(F(offset.x), F(offset.y), local_turns)
    if side == m.Side.BOTTOM:
        x = -x
    x, y = turned(x, y, rotation // 90)
    center = (F(anchor.x) + x, F(anchor.y) + y)
    half = F(".02")
    expected = set()
    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        dx, dy = turned(sx * half, sy * half, local_turns)
        if side == m.Side.BOTTOM:
            dx = -dx
        dx, dy = turned(dx, dy, rotation // 90)
        expected.add((center[0] + dx, center[1] + dy))
    assert {(F(value.x), F(value.y)) for value in start_points(contact)} == expected
    assert contact[0] == ("BOTTOM" if side == m.Side.BOTTOM else "TOP")


@pytest.mark.parametrize(("local_rotation", "component_rotation"), [("37.5", 0), ("0", "37.5")])
def test_centered_square_arbitrary_angle_rotation_is_not_certified(
    local_rotation: str, component_rotation: int | str, tmp_path: Path
) -> None:
    board = smd_board(tmp_path, local_rotation=local_rotation, rotation=component_rotation)
    assert component_contact_items(board, 0) == []


def test_plain_smd_square_with_drill_is_not_certified(tmp_path: Path) -> None:
    board = smd_board(tmp_path)
    replacement = square_recipe(
        "DRILLED_SMD",
        drill=Drill("CIRCLE_DRILL", D(".02"), D(".02"), "PLATED", point(0)),
    )
    component = replace(
        board.placement.components[0],
        pin_overrides=(m.PinOverride("1", padstack=replacement.name),),
    )
    candidate = replace(
        board,
        padstacks=(replacement,),
        placement=m.BoardPlacement((component,)),
    )
    assert component_contact_items(candidate, 0) == []


def test_square_replacement_recipe_owner_conflict_still_refuses(tmp_path: Path) -> None:
    board = smd_board(tmp_path, owner="board")
    duplicate_recipe = square_recipe("BOARD_CONTACT", width="5")
    duplicate = footprint(
        tmp_path,
        "duplicate",
        Units("mil", 4),
        duplicate_recipe,
        (pin("1", duplicate_recipe.name),),
    )
    conflict = public(
        replace(board, footprints=(*board.footprints, duplicate)),
        tmp_path / "conflict",
    )
    with pytest.raises(PlainEDAError, match="conflicting declared recipe owners or units"):
        component_contact_items(conflict, 0)


def via_square_board(root: Path) -> m.Board:
    board_units = Units("mm", 4)
    recipe = Padstack(
        EntityId("padstack:blind-square"),
        "BLIND_SQUARE",
        "BBVIA",
        Drill("CIRCLE_DRILL", D(".205"), D(".205"), "PLATED", point(".005")),
        tuple(
            Pad(layer, "REGULAR", "SQUARE", D(".205"), D(".205"), point(".005"))
            for layer in ("TOP", "INNER1")
        ),
        span_locked=True,
    )
    board = m.Board(
        EntityId("board:via-square"),
        "Via square",
        board_units,
        technology=m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("INNER1"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        ),
        logical=m.BoardLogical(nets=(m.Net("A"),)),
        padstacks=(recipe,),
        routing=m.BoardRouting(
            vias=(m.Via("A", point(".205", ".405"), recipe.name, "TOP", "INNER1"),)
        ),
    )
    return public(board, root / "source")


def test_quantized_square_via_preserves_span_barrel_and_drill(tmp_path: Path) -> None:
    board = via_square_board(tmp_path)
    converted = convert_board_units(board, Units("mm", 1), source_only=True).board
    recipe = converted.padstacks[0]
    via = converted.routing.vias[0]
    assert recipe.usage == "BBVIA"
    assert recipe.span_locked
    assert recipe.drill.kind == "CIRCLE_DRILL"
    assert recipe.drill.plating == "PLATED"
    assert recipe.drill.width == D(".2")
    assert recipe.drill.offset == point(0)
    assert {pad.selector for pad in recipe.pads} == {"TOP", "INNER1"}
    assert all(pad.shape == "SQUARE" and pad.width == pad.height == D(".2") for pad in recipe.pads)
    assert via.from_layer == "TOP" and via.to_layer == "INNER1"
    assert via.at == point(".2", ".4")


def test_square_contact_partition_survives_quantization(tmp_path: Path) -> None:
    route = m.Route(
        "A",
        "TOP",
        D(".02"),
        (m.RouteSegment(Line(point(".02", "-.1"), point(".02", ".1"))),),
    )
    board = smd_board(tmp_path, component_at=point(0, ".004"), route=route)
    converted = convert_board_units(board, Units("mm", 2), source_only=True)
    assert any(row.quantized for row in converted.report)
    assert converted.board.placement.components[0].at == point(0)


def test_square_contact_partition_loss_refuses_quantization(tmp_path: Path) -> None:
    route = m.Route(
        "A",
        "TOP",
        D(".06"),
        (m.RouteSegment(Line(point(".18", -1), point(".18", 1))),),
    )
    board = smd_board(
        tmp_path,
        component_at=point(".04"),
        pin_position=point(".04"),
        pad_offset=point(".04"),
        pad_width=".06",
        route=route,
    )
    assert F(".18") - F(".04") * 3 - F(".03") == F(".03")
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"


@pytest.mark.parametrize("contact", ["corner", "edge", "tangent"])
def test_quantization_cannot_create_foreign_net_square_contact(
    contact: str, tmp_path: Path
) -> None:
    route = None
    copper = m.BoardCopper()
    if contact == "corner":
        route = m.Route(
            "B",
            "TOP",
            D(".02"),
            (m.RouteSegment(Line(point(".025", ".031"), point(".1", ".031"))),),
        )
    elif contact == "edge":
        route = m.Route(
            "B",
            "TOP",
            D(".02"),
            (m.RouteSegment(Line(point(".031", "-.1"), point(".031", ".1"))),),
        )
    else:
        copper = m.BoardCopper((m.CopperShape("B", "TOP", Circle(point(".041"), D(".02"))),))
    board = smd_board(tmp_path, route=route)
    if copper.shapes:
        board = public(
            replace(
                board,
                copper=copper,
                logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1",)), m.Net("B"))),
            ),
            tmp_path / "copper-source",
        )
    else:
        board = public(
            replace(
                board,
                logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1",)), m.Net("B"))),
            ),
            tmp_path / "route-source",
        )
    if contact == "corner":
        source_distance_squared = (F(".025") - F(".02")) ** 2 + (F(".031") - F(".02")) ** 2
        target_distance_squared = (F(".02") - F(".02")) ** 2 + (F(".03") - F(".02")) ** 2
        assert source_distance_squared > F(".01") ** 2
        assert target_distance_squared == F(".01") ** 2
    elif contact == "edge":
        assert F(".031") - F(".01") > F(".02")
        assert F(".03") - F(".01") == F(".02")
    else:
        assert F(".041") - F(".02") > F(".02")
        assert F(".04") - F(".02") == F(".02")
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, Units("mm", 2), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"


def test_uncertified_pin_keeps_the_square_contact_structural_slot(tmp_path: Path) -> None:
    recipe = square_recipe("CONTACT")
    first = pin("1", "CONTACT", mirrored=True)
    second = pin("2", "CONTACT", position=point(".03"))
    placed = footprint(tmp_path, "ordered", Units("mm", 4), recipe, (first, second))
    board = public(
        m.Board(
            EntityId("board:square-slots"),
            "Square slots",
            Units("mm", 4),
            technology=m.BoardTechnology(layers=(m.Layer("TOP"), m.Layer("BOTTOM"))),
            footprints=(placed,),
            placement=m.BoardPlacement((m.Component("U1", placed.id.value, point(0)),)),
            logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.2",)),)),
        ),
        tmp_path / "source",
    )
    assert component_contact_items(board, 0)[0][4] == 1
    converted = convert_board_units(board, Units("um", 2), source_only=True).board
    assert component_contact_items(converted, 0)[0][4] == 1
