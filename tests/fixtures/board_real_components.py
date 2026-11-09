"""Board integration fixture built from previously proven native Footprints."""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.geometry import Circle, Line, Path, Point
from plaineda.core.values import EntityId
from plaineda.footprint.package import read as read_footprint
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board.components import definition_sources
from tests.fixtures.board_vias import via_board

ROOT = FilePath(__file__).resolve().parents[2]
_REGION_LAYER = "CONSTRAINT REGION/OUTER_LAYERS"


def _rectangle(left: D, bottom: D, right: D, top: D) -> Path:
    points = (
        Point(left, bottom),
        Point(right, bottom),
        Point(right, top),
        Point(left, top),
    )
    return Path(
        tuple(
            Line(start, end)
            for start, end in zip(points, (*points[1:], points[0]), strict=True)
        ),
        closed=True,
    )


def _real_definition(name: str, root: FilePath) -> m.FootprintDefinition:
    original = read_footprint(ROOT / "tests" / "fixtures" / "board-real-footprints" / name)
    source = definition_sources(Sources.resolved(original))
    source = replace(source, id=EntityId(name.upper()), name=name.upper())
    footprint = source.write(root / "definitions" / name, root / "state")
    return m.FootprintDefinition(EntityId(name.upper()), footprint)


def real_component_region_board(root: FilePath, *, routed: bool = False) -> m.Board:
    """Two different real package masters in mm, retaining SMC0402's mil source."""
    definitions = (
        _real_definition("r0402", root),
        _real_definition("smc0402", root),
    )
    board = from_data(blank("Real package integration", "real-package-integration"))
    csets = (
        CSet("REGION_PHYSICAL_A", "physical", (ConstraintRule("width_min", D("0.20")),)),
        CSet("REGION_PHYSICAL_B", "physical", (ConstraintRule("width_min", D("0.20")),)),
    )
    classes = (
        m.NetClass("POWER_A", m.NetClassDomain.PHYSICAL),
        m.NetClass("POWER_B", m.NetClassDomain.PHYSICAL),
    )
    regions = (
        m.Region(
            "REGION_A",
            _rectangle(D("14"), D("17"), D("22"), D("23")),
            (_REGION_LAYER,),
            (m.RegionClassRule(m.NetClassDomain.PHYSICAL, "POWER_A", "REGION_PHYSICAL_A"),),
        ),
        m.Region(
            "REGION_B",
            _rectangle(D("400"), D("400"), D("500"), D("500")),
            (_REGION_LAYER,),
            (m.RegionClassRule(m.NetClassDomain.PHYSICAL, "POWER_B", "REGION_PHYSICAL_B"),),
        ),
    )
    components = (
        m.Component("R1", "R0402", Point(D("20"), D("20"))),
        m.Component(
            "C1",
            "SMC0402",
            Point(D("30"), D("20")),
            rotation=D("90"),
            properties=(m.Property("PLACEMENT_NOTE", "real source master"),),
        ),
    )
    nets = (
        m.Net(
            "NET_A",
            ("R1.1", "C1.1"),
            classes=m.NetClassMemberships(physical="POWER_A"),
        ),
        m.Net(
            "NET_B",
            ("R1.2", "C1.2"),
            classes=m.NetClassMemberships(physical="POWER_B"),
        ),
    )
    board = replace(
        board,
        footprints=definitions,
        placement=m.BoardPlacement(components=components),
        properties=m.BoardProperties(
            definitions=(m.PropertyDefinition("PLACEMENT_NOTE", "STRING", ("symbols",)),)
        ),
        logical=m.BoardLogical(nets=nets),
        constraints=m.BoardConstraints(csets=csets, net_classes=classes, regions=regions),
    )
    if not routed:
        return board

    from plaineda.board.placement import component_pin_position
    from plaineda.footprint.contacts import Pin

    definitions_by_name = {item.id.value: item.footprint for item in definitions}
    pin_points: dict[str, Point] = {}
    for component in components:
        footprint = definitions_by_name[component.footprint]
        for pin in Pin.read_all(footprint.section("pins")):
            if pin.kind == "NUMBERED":
                point = component_pin_position(board, component, footprint, pin)
                if point is None:
                    selector = f"{component.refdes}.{pin.number}"
                    raise AssertionError(f"Fixture pin position is not representable: {selector}")
                pin_points[f"{component.refdes}.{pin.number}"] = point

    via_inside = Point(D("18.5"), D("20"))
    via_outside = Point(D("25"), D("16"))
    padstack = replace(via_board().padstacks[0], id=EntityId("BOARD_THROUGH"))
    regional_constraints = replace(
        board.constraints,
        csets=(
            CSet("GLOBAL_PHYSICAL", "physical", (ConstraintRule("width_min", D("0.20")),)),
            CSet("REGION_PHYSICAL_A", "physical", (ConstraintRule("width_min", D("0.40")),)),
            CSet("REGION_PHYSICAL_B", "physical", (ConstraintRule("width_min", D("0.20")),)),
        ),
        net_classes=(
            m.NetClass("POWER_A", m.NetClassDomain.PHYSICAL, "GLOBAL_PHYSICAL"),
            m.NetClass("POWER_B", m.NetClassDomain.PHYSICAL, "GLOBAL_PHYSICAL"),
        ),
    )
    return replace(
        board,
        technology=via_board().technology,
        constraints=regional_constraints,
        padstacks=(padstack,),
        routing=m.BoardRouting(
            routes=(
                m.Route(
                    "NET_A", "TOP", D("0.30"),
                    (m.RouteSegment(Line(pin_points["R1.1"], via_inside)),),
                ),
                m.Route(
                    "NET_A", "TOP", D("0.30"),
                    (m.RouteSegment(Line(pin_points["C1.1"], via_outside)),),
                ),
                m.Route(
                    "NET_A", "TOP", D("0.30"),
                    tuple(
                        m.RouteSegment(segment)
                        for segment in (
                            Line(via_inside, Point(D("16"), D("20"))),
                            Line(Point(D("16"), D("20")), via_outside),
                        )
                    ),
                ),
                m.Route(
                    "NET_B",
                    "TOP",
                    D("0.20"),
                    (
                        m.RouteSegment(Line(pin_points["R1.2"], pin_points["C1.2"])),
                    ),
                ),
            ),
            vias=(
                m.Via("NET_A", via_inside, padstack.name, "TOP", "BOTTOM"),
                m.Via("NET_A", via_outside, padstack.name, "TOP", "BOTTOM"),
            ),
        ),
        copper=m.BoardCopper(
            shapes=(
                m.CopperShape("NET_A", "TOP", Circle(via_inside, D("0.15"))),
                m.CopperShape("NET_A", "TOP", Circle(via_outside, D("0.15"))),
            )
        ),
    )
