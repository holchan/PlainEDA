"""Exact local pad poses participate in Board contact partition preservation."""

# pyright: reportPrivateUsage=false

from dataclasses import replace
from decimal import Decimal as D
from decimal import Inexact, Rounded, getcontext, localcontext
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.conversion_topology import component_contact_items
from plaineda.board.placement import component_pin_position
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.values import EntityId, Units, decimal_from_fraction
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.sources import Sources


def p(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


def transform(point: Point, pose: int) -> Point:
    x, y = F(point.x), F(point.y)
    if pose >= 4:
        x = -x
    for _ in range(pose % 4):
        x, y = -y, x
    return Point(decimal_from_fraction(x), decimal_from_fraction(y))


def public(value: m.Board, root: Path) -> m.Board:
    return source.load(source.write_source(value, root / "board.toml")).value


def board(
    root: Path,
    shape: str,
    rotation: str,
    *,
    pose: int = 0,
    copper: bool = False,
    owner: str = "inherited",
    mirrored: bool = False,
) -> m.Board:
    # Each circular offset turns to (+40, 0); the rectangle is deliberately unequal.
    offset = (
        {"0": p(40), "90": p(0, -40), "180": p(-40), "270": p(0, 40)}.get(rotation, p(40))
        if shape == "CIRCLE"
        else p(0)
    )
    recipe = Padstack(
        EntityId("contact"),
        "CONTACT",
        "SMD",
        Drill("NONE", D(0), D(0), "NON_PLATED", p(0)),
        (Pad("TOP", "REGULAR", shape, D(60), D(60 if shape == "CIRCLE" else 120), offset),),
    )
    empty = Sources.empty(EntityId("placed"), "Placed", Units("um", 2))
    package = replace(
        empty,
        design=empty.design.with_field(
            "extents",
            Table(
                (
                    ("max_x", D(10000)),
                    ("max_y", D(10000)),
                    ("min_x", D(-10000)),
                    ("min_y", D(-10000)),
                )
            ),
        ),
        padstacks=(recipe,),
        pins=(
            Pin(
                EntityId("pin:1"),
                0,
                "NUMBERED",
                "1",
                "",
                PadstackRef("CONTACT"),
                p(49, 21),
                D(rotation),
                mirrored,
                PinText(1, p(0), D(0), False, "LEFT"),
            ),
        ),
    )
    footprint = package.write(root / "package", root / "state")
    footprints = (m.FootprintDefinition(footprint.id, footprint),)
    replacements: tuple[Padstack, ...] = ()
    overrides: tuple[m.PinOverride, ...] = ()
    if owner != "inherited":
        units = Units("mm", 4) if owner == "board" else Units("mil", 4)
        scale = F(".001") / F(units.millimeters)

        def length(value: D) -> D:
            return decimal_from_fraction(F(value) * scale)

        # The mil replacement has its own exact, finite geometry.
        if owner == "remote":
            replacement = replace(
                recipe,
                name="REPLACEMENT",
                pads=(Pad("TOP", "REGULAR", shape, D(2), D(2 if shape == "CIRCLE" else 4), p(0)),),
            )
        else:
            replacement = replace(
                recipe,
                name="REPLACEMENT",
                pads=tuple(
                    replace(
                        pad,
                        width=length(pad.width),
                        height=length(pad.height),
                        offset=Point(length(pad.offset.x), length(pad.offset.y)),
                    )
                    for pad in recipe.pads
                ),
            )
        overrides = (m.PinOverride("1", padstack="REPLACEMENT"),)
        if owner == "board":
            replacements = (replacement,)
        else:
            donor = replace(
                Sources.empty(EntityId("donor"), "Donor", units), padstacks=(replacement,)
            )
            fp = donor.write(root / "donor", root / "state")
            footprints += (m.FootprintDefinition(fp.id, fp),)
    x = ".198" if shape == "CIRCLE" else (".188" if rotation in {"90", "270"} else ".158")
    if copper:
        x = str(decimal_from_fraction(F(x) + F(".03")))
    start, end = transform(p(x, ".048"), pose), transform(p(x, "1.048"), pose)
    side = m.Side.BOTTOM if pose >= 4 else m.Side.TOP
    layer = side.value.upper()
    authored = m.Board(
        EntityId("board:pose"),
        "Local pad pose",
        Units("mm", 4),
        footprints=footprints,
        padstacks=replacements,
        placement=m.BoardPlacement(
            (
                m.Component(
                    "U1",
                    "placed",
                    transform(p(".049", ".027"), pose),
                    D((pose % 4) * 90),
                    side,
                    pin_overrides=overrides,
                ),
            )
        ),
        logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1",)),)),
        routing=m.BoardRouting(())
        if copper
        else m.BoardRouting(
            (
                m.Route(
                    "A",
                    layer,
                    D(".06"),
                    (m.RouteSegment(Line(start, end)),),
                ),
            )
        ),
        copper=m.BoardCopper((m.CopperShape("A", layer, Circle(start, D(".06"))),))
        if copper
        else m.BoardCopper(),
    )
    return public(authored, root / "authored")


@pytest.mark.parametrize("rotation", ["90", "180", "270"])
@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("pose", range(8))
@pytest.mark.parametrize("copper", [False, True])
def test_literal_pose_contact_open(
    shape: str,
    rotation: str,
    pose: int,
    copper: bool,
    tmp_path: Path,
) -> None:
    value = board(tmp_path, shape, rotation, pose=pose, copper=copper)
    footprint = value.footprints[0].footprint
    pin = Pin.read_all(footprint.section("pins"))[0]
    assert component_pin_position(
        value, value.placement.components[0], footprint, pin
    ) == transform(p(".098", ".048"), pose)
    contact = component_contact_items(value, 0)[0][2]
    if shape == "CIRCLE":
        assert contact == Circle(transform(p(".138", ".048"), pose), D(".03"))
        assert F(".198") - F(".138") == F(".03") + F(".03")
    else:
        assert isinstance(contact, m.CopperShape)
        assert isinstance(contact.boundary, GeometryPath)
        dx, dy = (".06", ".03") if rotation in {"90", "270"} else (".03", ".06")
        expected = {
            transform(
                Point(
                    decimal_from_fraction(F(".098") + a * F(dx)),
                    decimal_from_fraction(F(".048") + b * F(dy)),
                ),
                pose,
            )
            for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        }
        assert {segment.start for segment in contact.boundary.segments} == expected
    # Target contact center is zero; the independently rounded route/copper is at .2.
    assert F(".2") > F(".05") + F(".1" if copper else ".05")
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(value, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("owner", ["inherited", "board", "remote"])
def test_exact_and_safe_quantization_reload(shape: str, owner: str, tmp_path: Path) -> None:
    value = board(tmp_path, shape, "90", owner=owner)
    raw = {path: sha256(path.read_bytes()).digest() for path in tmp_path.rglob("*.toml")}
    getcontext().clear_flags()
    exact = convert_board_units(value, Units("um", 4), source_only=True)
    assert all(sha256(path.read_bytes()).digest() == digest for path, digest in raw.items())
    assert not any(row.quantized for row in exact.report)
    reloaded = public(exact.board, tmp_path / "exact")
    assert source.data(public(reloaded, tmp_path / "fixed")) == source.data(reloaded)
    safe = replace(value, copper=m.BoardCopper((m.CopperShape("A", "TOP", Circle(p(0), D(1))),)))
    converted = convert_board_units(safe, Units("mm", 1), source_only=True)
    assert any(row.quantized for row in converted.report)
    public(converted.board, tmp_path / "safe")
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("rotation,mirrored", [("37.5", False), ("90", True)])
def test_unsupported_controls(shape: str, rotation: str, mirrored: bool, tmp_path: Path) -> None:
    value = board(tmp_path, shape, rotation, mirrored=mirrored)
    assert component_contact_items(value, 0) == []
    getcontext().clear_flags()
    convert_board_units(value, Units("um", 2), source_only=True)
    assert not any(getcontext().flags.values())


def test_decimal_context_independence(tmp_path: Path) -> None:
    value = board(tmp_path, "CIRCLE", "270")
    expected = component_contact_items(value, 0)
    for precision in (3, 9, 28):
        with localcontext() as ctx:
            ctx.prec = precision
            ctx.traps[Inexact] = ctx.traps[Rounded] = True
            ctx.clear_flags()
            assert component_contact_items(value, 0) == expected
            with pytest.raises(PlainEDAError, match="physical same-net partition"):
                convert_board_units(value, Units("mm", 1), source_only=True)
            assert not any(ctx.flags.values())


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
def test_board_replacement_open_and_owner_conflict(shape: str, tmp_path: Path) -> None:
    value = board(tmp_path, shape, "90", owner="board")
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(value, Units("mm", 1), source_only=True)
    donor = replace(
        Sources.empty(EntityId("duplicate"), "Duplicate", Units("mm", 3)),
        padstacks=value.padstacks,
    ).write(tmp_path / "duplicate", tmp_path / "state")
    conflict = public(
        replace(
            value,
            footprints=(
                *value.footprints,
                m.FootprintDefinition(donor.id, donor),
            ),
        ),
        tmp_path / "conflict",
    )
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="conflicting declared recipe owners or units"):
        convert_board_units(conflict, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())


def test_cross_net_collision_refusal(tmp_path: Path) -> None:
    value = board(tmp_path, "CIRCLE", "90")
    routes = tuple(
        m.Route(net, "TOP", D(".06"), (m.RouteSegment(Line(p(x, 2), p(x, 3))),))
        for net, x in (("A", ".049"), ("B", ".149"))
    )
    value = public(
        replace(
            value,
            logical=m.BoardLogical(nets=(*value.logical.nets, m.Net("B"))),
            routing=m.BoardRouting(routes),
        ),
        tmp_path / "cross-net",
    )
    assert F(".149") - F(".049") > F(".03") + F(".03")
    assert F(".1") == F(".05") + F(".05")
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="distinct-net"):
        convert_board_units(value, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())
