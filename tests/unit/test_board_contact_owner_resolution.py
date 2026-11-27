"""Replacement contact certificates use declared recipe owners and their units."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import getcontext
from fractions import Fraction
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, sequence, table
from plaineda.core.geometry import Line, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.sources import Sources


def point(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


def recipe(name: str, shape: str, width: str, offset: str) -> Padstack:
    return Padstack(
        EntityId(name),
        name,
        "SMD",
        Drill("NONE", D(0), D(0), "NON_PLATED", point(0)),
        (
            Pad(
                "TOP",
                "REGULAR",
                shape,
                D(width),
                D(width) * 2 if shape == "RECTANGLE" else D(width),
                point(offset),
            ),
        ),
    )


def package(root: Path, key: str, units: Units, pad: Padstack, x: str) -> m.FootprintDefinition:
    sources = Sources.empty(EntityId(key), key, units)
    sources = replace(
        sources,
        design=sources.design.with_field(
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
        padstacks=(pad,),
        pins=(
            Pin(
                EntityId("pin:1"),
                0,
                "NUMBERED",
                "1",
                "",
                PadstackRef(pad.name),
                point(x),
                D(0),
                False,
                PinText(1, point(0), D(0), False, "LEFT"),
            ),
        ),
    )
    footprint = sources.write(root / key, root / "state")
    return m.FootprintDefinition(footprint.id, footprint)


def contact_board(root: Path, shape: str, *, donor_um: bool = False) -> m.Board:
    placed = package(root, "placed", Units("um", 2), recipe("ORIGINAL", shape, "600", "0"), "40")
    donor = package(
        root,
        "donor",
        Units("um", 1) if donor_um else Units("mm", 4),
        recipe("REPLACEMENT", shape, "60" if donor_um else ".06", "40" if donor_um else ".04"),
        "0",
    )
    return m.Board(
        EntityId("board:owners"),
        "Contact owners",
        Units("mm", 4),
        footprints=(placed, donor),
        placement=m.BoardPlacement(
            (
                m.Component(
                    "U1",
                    placed.id.value,
                    point(".04"),
                    pin_overrides=(m.PinOverride("1", padstack="REPLACEMENT"),),
                ),
                m.Component("U2", donor.id.value, point(10)),
            )
        ),
        logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1",)),)),
        routing=m.BoardRouting(
            (m.Route("A", "TOP", D(".06"), (m.RouteSegment(Line(point(".18"), point(".18", 1))),)),)
        ),
    )


def public(board: m.Board, root: Path) -> m.Board:
    return source.load(source.write_source(board, root / "board.toml")).value


POSES = (
    (m.Side.TOP, 0, (".04", "0"), (".18", "0"), (".18", "1")),
    (m.Side.TOP, 90, ("0", ".04"), ("0", ".18"), ("-1", ".18")),
    (m.Side.TOP, 180, ("-.04", "0"), ("-.18", "0"), ("-.18", "-1")),
    (m.Side.TOP, 270, ("0", "-.04"), ("0", "-.18"), ("1", "-.18")),
    (m.Side.BOTTOM, 0, ("-.04", "0"), ("-.18", "0"), ("-.18", "1")),
    (m.Side.BOTTOM, 90, ("0", "-.04"), ("0", "-.18"), ("-1", "-.18")),
    (m.Side.BOTTOM, 180, (".04", "0"), (".18", "0"), (".18", "-1")),
    (m.Side.BOTTOM, 270, ("0", ".04"), ("0", ".18"), ("1", ".18")),
)


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("donor_um", [False, True])
@pytest.mark.parametrize("side,rotation,at,start,end", POSES)
def test_distinct_footprint_replacement_open_is_refused(
    tmp_path: Path,
    shape: str,
    donor_um: bool,
    side: m.Side,
    rotation: int,
    at: tuple[str, str],
    start: tuple[str, str],
    end: tuple[str, str],
) -> None:
    board = contact_board(tmp_path, shape, donor_um=donor_um)
    component, sibling = board.placement.components
    route = replace(
        board.routing.routes[0],
        layer=side.value.upper(),
        segments=(m.RouteSegment(Line(point(*start), point(*end))),),
    )
    board = public(
        replace(
            board,
            placement=m.BoardPlacement(
                (replace(component, at=point(*at), rotation=D(rotation), side=side), sibling)
            ),
            routing=m.BoardRouting((route,)),
        ),
        tmp_path / "authored",
    )
    assert Fraction(".18") - (Fraction(".04") + Fraction(40, 1000) + Fraction(".04")) == Fraction(
        ".06"
    )
    assert Fraction(".2") > (Fraction(".1") + Fraction(".1")) / 2
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
def test_exact_conversion_relocated_reload_keeps_owner_reports(tmp_path: Path, shape: str) -> None:
    board = public(contact_board(tmp_path, shape), tmp_path / "authored")
    getcontext().clear_flags()
    converted = convert_board_units(board, Units("um", 2), source_only=True)
    rows = [row for row in converted.report if row.owner.startswith("footprints[id=donor].")]
    assert rows and all(row.observed_units == Units("mm", 4) for row in rows)
    assert not any(row.quantized for row in converted.report)
    assert not any(row.owner.startswith("padstacks.") for row in converted.report)
    path = source.write_source(converted.board, tmp_path / "converted" / "board.toml")
    shutil.copytree(path.parent, tmp_path / "relocated")
    reloaded = source.load(tmp_path / "relocated" / path.name).value
    assert source.data(reloaded) == source.data(source.load(path).value)
    assert {item.refdes: item for item in reloaded.placement.components} == {
        item.refdes: item for item in converted.board.placement.components
    }
    assert reloaded.routing == converted.board.routing
    assert reloaded.logical == converted.board.logical
    fixed = public(reloaded, tmp_path / "fixed")
    assert source.data(fixed) == source.data(reloaded)
    donor = next(item for item in reloaded.footprints if item.id.value == "donor")
    pad = Sources.resolved(donor.footprint).padstacks[0].pads[0]
    assert pad.offset == point(40) and pad.width == D(60)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
def test_replacement_owner_losses_trigger_guard_with_exact_route(
    tmp_path: Path, shape: str
) -> None:
    board = contact_board(tmp_path, shape)
    route = replace(
        board.routing.routes[0],
        width=D(".1"),
        segments=(m.RouteSegment(Line(point(".2"), point(".2", 1))),),
    )
    board = public(replace(board, routing=m.BoardRouting((route,))), tmp_path / "authored")
    assert Fraction(".2") - Fraction(".12") == (Fraction(".1") + Fraction(".06")) / 2
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("conflict", ["equal", "dimensions", "accuracy", "physical-equal-units"])
@pytest.mark.parametrize("reverse", [False, True])
def test_repeated_replacement_names_require_equal_declared_contracts(
    tmp_path: Path, conflict: str, reverse: bool
) -> None:
    board = contact_board(tmp_path, "CIRCLE")
    pad = recipe("REPLACEMENT", "CIRCLE", ".06", ".04")
    units = Units("mm", 4)
    if conflict == "dimensions":
        pad = recipe("REPLACEMENT", "CIRCLE", ".6", ".04")
    elif conflict == "accuracy":
        units = Units("mm", 3)
    elif conflict == "physical-equal-units":
        units = Units("um", 1)
        pad = recipe("REPLACEMENT", "CIRCLE", "60", "40")
    duplicate = package(tmp_path, "duplicate", units, pad, "0")
    footprints = (*board.footprints, duplicate)
    board = replace(board, footprints=tuple(reversed(footprints)) if reverse else footprints)
    board = public(board, tmp_path / "authored")
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
    if conflict == "equal":
        assert "physical same-net partition" in caught.value.diagnostic.message
    else:
        assert "conflicting declared recipe owners or units" in caught.value.diagnostic.message


def test_board_and_footprint_replacement_conflict_is_not_silently_shadowed(tmp_path: Path) -> None:
    board = contact_board(tmp_path, "CIRCLE")
    board = public(
        replace(board, padstacks=(recipe("REPLACEMENT", "CIRCLE", ".6", ".04"),)),
        tmp_path / "authored",
    )
    with pytest.raises(PlainEDAError, match="conflicting declared recipe owners or units"):
        convert_board_units(board, Units("mm", 1), source_only=True)


@pytest.mark.parametrize("board_owner", [False, True])
def test_equal_replacement_owners_retain_safe_conversion(tmp_path: Path, board_owner: bool) -> None:
    board = contact_board(tmp_path, "CIRCLE")
    pad = recipe("REPLACEMENT", "CIRCLE", ".06", ".04")
    if board_owner:
        board = replace(board, padstacks=(pad,))
    else:
        duplicate = package(tmp_path, "duplicate", Units("mm", 4), pad, "0")
        board = replace(board, footprints=(*board.footprints, duplicate))
    route = replace(board.routing.routes[0], width=D(".6"))
    board = public(replace(board, routing=m.BoardRouting((route,))), tmp_path / "authored")
    getcontext().clear_flags()
    converted = convert_board_units(board, Units("mm", 1), source_only=True)
    public(converted.board, tmp_path / "converted")
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("reference", ["ORIGINAL", "original", "LegacyContact", "legacycontact"])
def test_inherited_pin_alias_stays_with_its_own_footprint(tmp_path: Path, reference: str) -> None:
    board = contact_board(tmp_path, "RECTANGLE")
    narrow = package(
        tmp_path / "narrow",
        "placed",
        Units("um", 2),
        recipe("ORIGINAL", "RECTANGLE", "60", "40"),
        "40",
    )
    unrelated = package(
        tmp_path, "unrelated", Units("mm", 4), recipe("ORIGINAL", "CIRCLE", "1", "0"), "0"
    )
    board = replace(board, footprints=(narrow, board.footprints[1], unrelated))
    component, sibling = board.placement.components
    board = public(
        replace(
            board,
            placement=m.BoardPlacement((replace(component, pin_overrides=()), sibling)),
        ),
        tmp_path / "authored",
    )
    own = next(item.footprint for item in board.footprints if item.id.value == "placed")
    pad_path = own.padstacks[0].path
    pin_path = next(section.path for section in own.sections if section.name == "pins")
    assert pad_path is not None and pin_path is not None
    pad_path.write_text(dumps(load(pad_path).with_field("id", "LegacyContact")), encoding="utf-8")
    document = load(pin_path)
    pin_path.write_text(
        dumps(
            document.with_field(
                "pins",
                tuple(
                    table(row).with_field("padstack", reference)
                    for row in sequence(document.require("pins"))
                ),
            )
        ),
        encoding="utf-8",
    )
    board = source.load(tmp_path / "authored" / "board.toml").value
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(board, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())
