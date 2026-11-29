"""Unmirrored centered circular SMD contacts are invariant under local rotation."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import getcontext
from fractions import Fraction as F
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
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.sources import Sources


def point(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


LOCAL_POSES = (("90", False), ("37.5", False), ("123.456789", False))
POSES = (
    (m.Side.TOP, 0, (".049", ".027"), (".098", ".048"), (".158", ".048"), (".158", "1.048")),
    (m.Side.TOP, 90, ("-.027", ".049"), ("-.048", ".098"), ("-.048", ".158"), ("-1.048", ".158")),
    (
        m.Side.TOP,
        180,
        ("-.049", "-.027"),
        ("-.098", "-.048"),
        ("-.158", "-.048"),
        ("-.158", "-1.048"),
    ),
    (m.Side.TOP, 270, (".027", "-.049"), (".048", "-.098"), (".048", "-.158"), ("1.048", "-.158")),
    (m.Side.BOTTOM, 0, ("-.049", ".027"), ("-.098", ".048"), ("-.158", ".048"), ("-.158", "1.048")),
    (
        m.Side.BOTTOM,
        90,
        ("-.027", "-.049"),
        ("-.048", "-.098"),
        ("-.048", "-.158"),
        ("-1.048", "-.158"),
    ),
    (
        m.Side.BOTTOM,
        180,
        (".049", "-.027"),
        (".098", "-.048"),
        (".158", "-.048"),
        (".158", "-1.048"),
    ),
    (m.Side.BOTTOM, 270, (".027", ".049"), (".048", ".098"), (".048", ".158"), ("1.048", ".158")),
)


def recipe(name: str, diameter: str) -> Padstack:
    return Padstack(
        EntityId(name),
        name,
        "SMD",
        Drill("NONE", D(0), D(0), "NON_PLATED", point(0)),
        (Pad("TOP", "REGULAR", "CIRCLE", D(diameter), D(diameter), point(0)),),
    )


def package(
    root: Path, key: str, units: Units, pad: Padstack, rotation: str, mirrored: bool
) -> m.FootprintDefinition:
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
                point(49, 21),
                D(rotation),
                mirrored,
                PinText(1, point(0), D(0), False, "LEFT"),
            ),
        ),
    )
    footprint = sources.write(root / key, root / "state")
    return m.FootprintDefinition(footprint.id, footprint)


def board(
    root: Path, local: tuple[str, bool], *, pose: int = 0, owner: str = "inherited"
) -> m.Board:
    placed = package(root, "placed", Units("um", 2), recipe("CONTACT", "60"), *local)
    footprints = (placed,)
    board_pads = ()
    overrides = ()
    if owner != "inherited":
        units, diameter = {
            "board": (Units("mm", 4), ".06"),
            "remote_mm": (Units("mm", 4), ".06"),
            "remote_um": (Units("um", 1), "60"),
            "remote_mil": (Units("mil", 4), "2"),
        }[owner]
        pad = recipe("REPLACEMENT", diameter)
        overrides = (m.PinOverride("1", padstack=pad.name),)
        if owner == "board":
            board_pads = (pad,)
        else:
            footprints += (package(root, "donor", units, pad, "0", False),)
    side, rotation, at, _, start, end = POSES[pose]
    if owner == "remote_mil":
        assert pose == 0
        start, end = (".1534", ".048"), (".1534", "1.048")
    components = (
        m.Component("U1", "placed", point(*at), D(rotation), side, pin_overrides=overrides),
    )
    if len(footprints) > 1:
        components += (m.Component("U2", "donor", point(10)),)
    return m.Board(
        EntityId("board:circle"),
        "Circular pin poses",
        Units("mm", 4),
        footprints=footprints,
        padstacks=board_pads,
        placement=m.BoardPlacement(components),
        logical=m.BoardLogical(nets=(m.Net("A", pins=("U1.1",)),)),
        routing=m.BoardRouting(
            (
                m.Route(
                    "A",
                    side.value.upper(),
                    D(".06"),
                    (m.RouteSegment(Line(point(*start), point(*end))),),
                ),
            )
        ),
    )


def public(value: m.Board, root: Path) -> m.Board:
    return source.load(source.write_source(value, root / "board.toml")).value


@pytest.mark.parametrize("rotation", ["0", "37.5"])
@pytest.mark.parametrize(
    "pose,owner",
    [(pose, "inherited") for pose in range(8)]
    + [(0, owner) for owner in ("board", "remote_mm", "remote_um", "remote_mil")],
)
def test_mirrored_centered_circle_remains_outside_contact_certificate(
    tmp_path: Path, rotation: str, pose: int, owner: str
) -> None:
    value = public(board(tmp_path, (rotation, True), pose=pose, owner=owner), tmp_path / "authored")
    placed = next(item for item in value.footprints if item.id.value == "placed")
    pin = Pin.read_all(placed.footprint.section("pins"))[0]
    assert pin.mirrored and pin.rotation == D(rotation)
    assert component_contact_items(value, 0) == []
    getcontext().clear_flags()
    exact = convert_board_units(value, Units("um", 2), source_only=True)
    assert not any(row.quantized for row in exact.report)
    # Accepted conversion retains the old exclusion; it is not a connectivity proof.
    converted = convert_board_units(value, Units("mm", 1), source_only=True)
    assert any(row.quantized for row in converted.report)
    reloaded = public(converted.board, tmp_path / "target")
    placed = next(item for item in reloaded.footprints if item.id.value == "placed")
    pin = Pin.read_all(placed.footprint.section("pins"))[0]
    assert pin.mirrored and pin.rotation == D(rotation)
    assert component_contact_items(reloaded, 0) == []
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("local", LOCAL_POSES)
@pytest.mark.parametrize("pose", range(8))
def test_literal_shared_anchor_and_contact_open(
    tmp_path: Path, local: tuple[str, bool], pose: int
) -> None:
    value = public(board(tmp_path, local, pose=pose), tmp_path / "authored")
    footprint = value.footprints[0].footprint
    pin = Pin.read_all(footprint.section("pins"))[0]
    expected = point(*POSES[pose][3])
    assert component_pin_position(value, value.placement.components[0], footprint, pin) == expected
    assert component_contact_items(value, 0) == [
        (POSES[pose][0].value.upper(), "A", Circle(expected, D(".03")), D(0), 0)
    ]
    # Literal tangent disks/strokes separate after independent half-even rounding.
    assert F(".158") - F(".098") == F(".03") + F(".03")
    assert F(".2") > F(".05") + F(".05")
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(value, Units("mm", 1), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("local", LOCAL_POSES)
@pytest.mark.parametrize("owner", ["inherited", "board", "remote_mm", "remote_um", "remote_mil"])
def test_owner_units_exact_and_safe_quantized_relocated_reload(
    tmp_path: Path, local: tuple[str, bool], owner: str
) -> None:
    value = public(board(tmp_path, local, owner=owner), tmp_path / "authored")
    radius = D(".0254") if owner == "remote_mil" else D(".03")
    assert component_contact_items(value, 0)[0][2] == Circle(point(".098", ".048"), radius)
    getcontext().clear_flags()
    exact = convert_board_units(value, Units("um", 2), source_only=True)
    assert exact.report and not any(row.quantized for row in exact.report)
    if owner.startswith("remote_"):
        rows = [r for r in exact.report if r.owner.startswith("footprints[id=donor].")]
        donor = next(item for item in value.footprints if item.id.value == "donor")
        assert rows and all(r.observed_units == donor.footprint.units for r in rows)
    path = source.write_source(exact.board, tmp_path / "converted" / "board.toml")
    shutil.copytree(path.parent, tmp_path / "relocated")
    shutil.rmtree(path.parent)
    shutil.rmtree(tmp_path / "authored")
    shutil.rmtree(tmp_path / "placed")
    if (tmp_path / "donor").exists():
        shutil.rmtree(tmp_path / "donor")
    reloaded = source.load(tmp_path / "relocated" / path.name).value
    assert component_contact_items(reloaded, 0)[0][2] == Circle(
        point(98, 48), D("25.4") if owner == "remote_mil" else D(30)
    )
    assert reloaded.routing == exact.board.routing
    assert reloaded.logical == exact.board.logical
    placed = next(item for item in reloaded.footprints if item.id.value == "placed")
    pin = Pin.read_all(placed.footprint.section("pins"))[0]
    assert (pin.rotation, pin.mirrored) == (D(local[0]), local[1])
    assert source.data(public(reloaded, tmp_path / "fixed")) == source.data(reloaded)
    safe = replace(
        reloaded, routing=m.BoardRouting((replace(reloaded.routing.routes[0], width=D(600)),))
    )
    quantized = convert_board_units(safe, Units("mm", 1), source_only=True)
    assert any(row.quantized for row in quantized.report)
    target = public(quantized.board, tmp_path / "safe")
    assert component_contact_items(target, 0)[0][2] == Circle(point(0), D(".05"))
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("local", LOCAL_POSES)
@pytest.mark.parametrize("owner", ["board", "remote_mm", "remote_um", "remote_mil"])
def test_replacement_contact_open_is_refused(
    tmp_path: Path, local: tuple[str, bool], owner: str
) -> None:
    value = public(board(tmp_path, local, owner=owner), tmp_path / "authored")
    assert F(".1534") - F(".098") == F(".0254") + F(".03")
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="physical same-net partition"):
        convert_board_units(value, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("local", LOCAL_POSES)
@pytest.mark.parametrize("bridge", ["line", "circle"])
def test_same_net_alternate_path_survives(
    tmp_path: Path, local: tuple[str, bool], bridge: str
) -> None:
    value = board(tmp_path, local)
    if bridge == "line":
        route = m.Route("A", "TOP", D(".2"), (m.RouteSegment(Line(point(0), point(1))),))
        value = replace(value, routing=m.BoardRouting((*value.routing.routes, route)))
    else:
        value = replace(
            value, copper=m.BoardCopper((m.CopperShape("A", "TOP", Circle(point(0), D(1))),))
        )
    value = public(value, tmp_path / "authored")
    getcontext().clear_flags()
    result = convert_board_units(value, Units("mm", 1), source_only=True)
    public(result.board, tmp_path / "target")
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("local", LOCAL_POSES)
@pytest.mark.parametrize(
    "excluded", ["offset_x", "offset_y", "rectangle", "multi", "through", "flash"]
)
def test_local_pose_recipe_certificate(
    tmp_path: Path, local: tuple[str, bool], excluded: str
) -> None:
    value = board(tmp_path, local)
    sources = Sources.resolved(value.footprints[0].footprint)
    padstack = sources.padstacks[0]
    pad = padstack.pads[0]
    if excluded.startswith("offset_"):
        pad = replace(pad, offset=point(10, 0) if excluded == "offset_x" else point(0, 10))
    elif excluded == "rectangle":
        pad = replace(pad, shape="RECTANGLE", height=D(120))
    elif excluded == "flash":
        pad = replace(pad, flash="APERTURE")
    pads = (pad, replace(pad, selector="BOTTOM")) if excluded == "multi" else (pad,)
    padstack = replace(padstack, pads=pads)
    if excluded == "through":
        padstack = replace(
            padstack,
            usage="THROUGH_PIN",
            drill=Drill("CIRCLE_DRILL", D(20), D(20), "PLATED", point(0)),
        )
    sources = replace(sources, padstacks=(padstack,))
    fp = sources.write(tmp_path / "excluded", tmp_path / "state")
    value = public(
        replace(value, footprints=(m.FootprintDefinition(fp.id, fp),)), tmp_path / "authored"
    )
    contacts = component_contact_items(value, 0)
    supported = local == ("90", False) and excluded in {"offset_x", "offset_y", "rectangle"}
    assert len(contacts) == int(supported)
    if supported:
        geometry = contacts[0][2]
        if excluded == "rectangle":
            assert isinstance(geometry, m.CopperShape)
            assert {segment.start for segment in geometry.boundary.segments} == {
                point(".038", ".018"),
                point(".158", ".018"),
                point(".158", ".078"),
                point(".038", ".078"),
            }
        else:
            center = point(".098", ".058") if excluded == "offset_x" else point(".088", ".048")
            assert geometry == Circle(center, D(".03"))
    getcontext().clear_flags()
    if supported and excluded in {"offset_x", "rectangle"}:
        with pytest.raises(PlainEDAError, match="physical same-net partition"):
            convert_board_units(value, Units("mm", 1), source_only=True)
    else:
        convert_board_units(value, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("local", LOCAL_POSES)
def test_nonquarter_component_has_no_contact_certificate(
    tmp_path: Path, local: tuple[str, bool]
) -> None:
    value = board(tmp_path, local)
    component = replace(value.placement.components[0], rotation=D("37.5"))
    value = public(replace(value, placement=m.BoardPlacement((component,))), tmp_path / "authored")
    assert component_contact_items(value, 0) == []


@pytest.mark.parametrize("local", LOCAL_POSES)
@pytest.mark.parametrize("conflict", ["dimensions", "accuracy", "units"])
def test_remote_conflicts_still_refuse(
    tmp_path: Path, local: tuple[str, bool], conflict: str
) -> None:
    value = board(tmp_path, local, owner="remote_mm")
    units = Units("mm", 3) if conflict == "accuracy" else Units("mm", 4)
    diameter = ".6" if conflict == "dimensions" else ".06"
    if conflict == "units":
        units, diameter = Units("um", 1), "60"
    duplicate = package(tmp_path, "duplicate", units, recipe("REPLACEMENT", diameter), "0", False)
    value = public(replace(value, footprints=(*value.footprints, duplicate)), tmp_path / "authored")
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError, match="conflicting declared recipe owners or units"):
        convert_board_units(value, Units("mm", 1), source_only=True)
    assert not any(getcontext().flags.values())
