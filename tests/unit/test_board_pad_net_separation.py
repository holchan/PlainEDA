"""Literal source-only oracles for distinct-Net certified component contacts."""

import hashlib
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction as F
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.conversion_topology import component_contact_items
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.sources import Sources


def point(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


def recipe(name: str, shape: str, size: str) -> Padstack:
    return Padstack(
        EntityId(name),
        name,
        "SMD",
        Drill("NONE", D(0), D(0), "NON_PLATED", point(0)),
        (Pad("TOP", "REGULAR", shape, D(size), D(size), point(0)),),
    )


def package(root: Path, key: str, units: Units, pad: Padstack, local: str) -> m.FootprintDefinition:
    value = replace(
        Sources.empty(EntityId(key), key, units),
        padstacks=(pad,),
        pins=(
            Pin(
                EntityId("pin:1"),
                0,
                "NUMBERED",
                "1",
                "",
                PadstackRef(pad.name),
                point(0),
                D(local),
                False,
                PinText(1, point(0), D(0), False, "LEFT"),
            ),
        ),
    )
    footprint = value.write(root / key, root / "state")
    return m.FootprintDefinition(footprint.id, footprint)


def public(value: m.Board, root: Path) -> m.Board:
    return source.load(source.write_source(value, root / "board.toml")).value


def fixture(
    root: Path,
    shape: str = "CIRCLE",
    owner: str = "inherited",
    kind: str = "route",
    side: m.Side = m.Side.TOP,
    rotation: int = 0,
    local: str = "0",
    x: str = ".149",
    net: str = "B",
) -> m.Board:
    def pose(p: Point) -> Point:
        a, b = F(p.x), F(p.y)
        if side == m.Side.BOTTOM:
            a = -a
        for _ in range(rotation // 90):
            a, b = -b, a
        return point(str(D(a.numerator) / D(a.denominator)), str(D(b.numerator) / D(b.denominator)))

    placed = package(root, "placed", Units("mm", 4), recipe("CONTACT", shape, ".06"), local)
    definitions = (placed,)
    pads = ()
    overrides = ()
    if owner != "inherited":
        units = Units("um", 2) if owner == "remote_um" else Units("mm", 4)
        pad = recipe("REPLACEMENT", shape, "60" if owner == "remote_um" else ".06")
        overrides = (m.PinOverride("1", padstack=pad.name),)
        if owner == "board":
            pads = (pad,)
        else:
            definitions += (package(root, "donor", units, pad, "0"),)
    components = (
        m.Component(
            "U1",
            "placed",
            pose(point("0" if kind == "via" else ".049", ".049")),
            D(rotation),
            side,
            pin_overrides=overrides,
        ),
    )
    layer = side.value.upper()
    routing = m.BoardRouting()
    copper = m.BoardCopper()
    pins = ()
    if kind == "route":
        routing = m.BoardRouting(
            (
                m.Route(
                    net,
                    layer,
                    D(".06"),
                    (m.RouteSegment(Line(pose(point(x, -1)), pose(point(x, 1)))),),
                ),
            )
        )
    elif kind == "disk":
        copper = m.BoardCopper(
            (m.CopperShape(net, layer, Circle(pose(point(x, ".049")), D(".06"))),)
        )
    elif kind == "component":
        definitions += (
            package(root, "other", Units("mm", 4), recipe("OTHER", "CIRCLE", ".06"), "0"),
        )
        components += (m.Component("U2", "other", pose(point(x, ".049")), D(rotation), side),)
        pins = ("U2.1",)
    else:
        via_pad = replace(
            # Keep barrel attachment definite across the coarse-grid conversion.
            recipe("VIA", "CIRCLE", ".16"),
            usage="THROUGH_VIA",
            drill=Drill("CIRCLE_DRILL", D(".06"), D(".06"), "PLATED", point(0)),
            pads=tuple(
                replace(p, selector=s)
                for p in recipe("VIA", "CIRCLE", ".16").pads
                for s in ("TOP", "BOTTOM")
            ),
        )
        pads += (via_pad,)
        routing = m.BoardRouting(vias=(m.Via(net, pose(point(x, ".049")), "VIA"),))
    nets = (
        (m.Net("A", pins=("U1.1", *pins)),)
        if net == "A"
        else (
            m.Net("A", pins=("U1.1",)),
            m.Net(net, pins=pins),
        )
    )
    return public(
        m.Board(
            EntityId("board:separation"),
            "Separation",
            Units("mm", 4),
            footprints=definitions,
            padstacks=pads,
            placement=m.BoardPlacement(components),
            logical=m.BoardLogical(nets),
            routing=routing,
            copper=copper,
        ),
        root / "authored",
    )


def hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*.toml")
    }


@pytest.mark.parametrize("shape,local", [("CIRCLE", "37.5"), ("RECTANGLE", "90")])
@pytest.mark.parametrize("kind", ["route", "disk", "component", "via"])
@pytest.mark.parametrize("owner", ["inherited", "board", "remote_mm", "remote_um"])
@pytest.mark.parametrize("side,rotation", [(s, r) for s in m.Side for r in (0, 90, 180, 270)])
def test_new_distinct_net_tangency_refused(
    tmp_path: Path,
    shape: str,
    local: str,
    kind: str,
    owner: str,
    side: m.Side,
    rotation: int,
) -> None:
    value = fixture(tmp_path, shape, owner, kind, side, rotation, local)
    before = hashes(tmp_path)
    # Independent literal oracle: source separation and target exact tangency.
    assert F(".149") - F(".049") == F(".100") > F(".03") + F(".03")
    assert F(".1") - F(0) == F(".05") + F(".05")
    if kind == "disk":
        assert F(".100") > F(".03") + F(".06")
        assert F(".1") < F(".05") + F(".1")
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.clear_flags()
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(value, Units("mm", 1), source_only=True)
        assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_ROUTE_COLLISION"
        assert not any(ctx.flags.values())
    assert hashes(tmp_path) == before


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
@pytest.mark.parametrize("kind", ["route", "disk", "component", "via"])
@pytest.mark.parametrize("control", ["safe", "preexisting", "same_net", "no_op", "exact"])
def test_relation_controls(tmp_path: Path, shape: str, kind: str, control: str) -> None:
    x = ".249" if control == "safe" else ".109" if control == "preexisting" else ".149"
    net = "A" if control == "same_net" else "B"
    value = fixture(tmp_path, shape=shape, kind=kind, x=x, net=net)
    before = hashes(tmp_path)
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.clear_flags()
        target = (
            Units("um", 2) if control == "exact" else Units("mm", 4 if control == "no_op" else 1)
        )
        converted = convert_board_units(value, target, source_only=True)
        assert not any(ctx.flags.values())
    assert hashes(tmp_path) == before
    reloaded = public(converted.board, tmp_path / "target")
    assert reloaded.logical == value.logical
    if control in {"exact", "no_op"}:
        assert not any(row.quantized for row in converted.report)
    else:
        assert any(row.quantized for row in converted.report)
        contact = component_contact_items(reloaded, 0)[0][2]
        if shape == "CIRCLE":
            assert contact == Circle(point(0), D(".05"))
        else:
            assert isinstance(contact, m.CopperShape)
            assert {edge.start for edge in contact.boundary.segments} == {
                point("-.05", "-.05"),
                point(".05", "-.05"),
                point(".05", ".05"),
                point("-.05", ".05"),
            }
        assert F(".249") - F(".049") > F(".06")
        assert F(".109") - F(".049") == F(".06")


def test_same_net_open_still_refused(tmp_path: Path) -> None:
    value = fixture(tmp_path, x=".109", net="A")
    # Independently rounded placement and local pin coordinates move .098 to zero.
    sources = Sources.resolved(value.footprints[0].footprint)
    sources = replace(sources, pins=(replace(sources.pins[0], position=point(".049")),))
    footprint = sources.write(tmp_path / "open-package", tmp_path / "state")
    component = replace(value.placement.components[0], at=point(".049"))
    route = replace(
        value.routing.routes[0],
        segments=(m.RouteSegment(Line(point(".158", -1), point(".158", 1))),),
    )
    value = public(
        replace(
            value,
            footprints=(m.FootprintDefinition(footprint.id, footprint),),
            placement=m.BoardPlacement((component,)),
            routing=m.BoardRouting((route,)),
        ),
        tmp_path / "open",
    )
    assert F(".158") - F(".098") == F(".03") + F(".03")
    assert F(".2") > F(".05") + F(".05")
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.clear_flags()
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(value, Units("mm", 1), source_only=True)
        assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
        assert not any(ctx.flags.values())


@pytest.mark.parametrize("shape", ["CIRCLE", "RECTANGLE"])
def test_opposite_layer_is_not_a_contact(tmp_path: Path, shape: str) -> None:
    value = fixture(tmp_path, shape=shape)
    route = replace(value.routing.routes[0], layer="BOTTOM")
    value = public(replace(value, routing=m.BoardRouting((route,))), tmp_path / "opposite")
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.clear_flags()
        converted = convert_board_units(value, Units("mm", 1), source_only=True)
        assert converted.board.routing.routes[0].layer == "BOTTOM"
        assert not any(ctx.flags.values())


def test_uncertified_pin_does_not_shift_contact_correspondence(tmp_path: Path) -> None:
    value = fixture(tmp_path, x=".249")
    definition = value.footprints[0]
    sources = Sources.resolved(definition.footprint)
    original = sources.pins[0]
    offset = recipe("OFFSET", "CIRCLE", ".06")
    offset = replace(offset, pads=(replace(offset.pads[0], offset=point(".01")),))
    extra = replace(
        original,
        id=EntityId("pin:0"),
        number="0",
        position=point(10),
        padstack=PadstackRef("OFFSET"),
        rotation=D("37.5"),
    )
    sources = replace(sources, pins=(extra, original), padstacks=(*sources.padstacks, offset))
    footprint = sources.write(tmp_path / "extra", tmp_path / "state")
    value = public(
        replace(
            value,
            footprints=(m.FootprintDefinition(footprint.id, footprint),),
            logical=m.BoardLogical((*value.logical.nets, m.Net("C", pins=("U1.0",)))),
        ),
        tmp_path / "extra-authored",
    )
    contacts = component_contact_items(value, 0)
    assert [(item[1], item[4]) for item in contacts] == [("A", 1)]
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.clear_flags()
        converted = convert_board_units(value, Units("mm", 1), source_only=True)
        assert not any(ctx.flags.values())
    # The rounded-away offset can certify an additional target pin; it must not
    # acquire the original pin's source correspondence or broaden the source proof.
    assert [(item[1], item[4]) for item in component_contact_items(converted.board, 0)] == [
        ("C", 0),
        ("A", 1),
    ]
