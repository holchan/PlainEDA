"""Two local component occurrences integrated with named Region-Class owners."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.geometry import Circle, Line, Path, Point
from plaineda.core.values import EntityId
from tests.fixtures.board_component import component_board
from tests.fixtures.board_vias import via_board

_REGION_LAYER = "CONSTRAINT REGION/OUTER_LAYERS"


def _rectangle(offset_x: D) -> Path:
    return _rectangle_bounds(
        D(100) + offset_x,
        D(100),
        D(200) + offset_x,
        D(200),
    )


def _rectangle_bounds(left: D, bottom: D, right: D, top: D) -> Path:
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


def two_component_region_board(root) -> m.Board:
    """Return the Task169-A profile: two local repeats, four pins, two Region-Class owners."""
    board = component_board(root, count=2)
    nets = m.BoardLogical(
        nets=(
            m.Net(
                "NET_A",
                ("R1.1", "R2.1"),
                classes=m.NetClassMemberships(physical="POWER_A"),
            ),
            m.Net(
                "NET_B",
                ("R1.2", "R2.2"),
                classes=m.NetClassMemberships(physical="POWER_B"),
            ),
        )
    )
    constraints = m.BoardConstraints(
        csets=(
            CSet("REGION_PHYSICAL_A", "physical", (ConstraintRule("width_min", D("0.20")),)),
            CSet("REGION_PHYSICAL_B", "physical", (ConstraintRule("width_min", D("0.20")),)),
        ),
        net_classes=(
            m.NetClass("POWER_A", m.NetClassDomain.PHYSICAL),
            m.NetClass("POWER_B", m.NetClassDomain.PHYSICAL),
        ),
        regions=(
            m.Region(
                "REGION_A",
                _rectangle(D(0)),
                (_REGION_LAYER,),
                (
                    m.RegionClassRule(
                        m.NetClassDomain.PHYSICAL, "POWER_A", "REGION_PHYSICAL_A"
                    ),
                ),
            ),
            m.Region(
                "REGION_B",
                _rectangle(D(300)),
                (_REGION_LAYER,),
                (
                    m.RegionClassRule(
                        m.NetClassDomain.PHYSICAL, "POWER_B", "REGION_PHYSICAL_B"
                    ),
                ),
            ),
        ),
    )
    return replace(board, logical=nets, constraints=constraints)


def two_component_routed_region_board(root) -> m.Board:
    """Return the Task169-B profile: component pins connected through via branches."""
    base = two_component_region_board(root)
    route_inside = Line(Point(D("19.5"), D("20")), Point(D("18.5"), D("20")))
    via_outside = Point(D("25"), D("16"))
    route_outside = Line(via_outside, Point(D("29.5"), D("25")))
    route_bridge = (
        Line(Point(D("18.5"), D("20")), Point(D("16"), D("20"))),
        Line(Point(D("16"), D("20")), via_outside),
    )
    via_inside = Point(D("18.5"), D("20"))
    padstack = replace(via_board().padstacks[0], id=EntityId("BOARD_THROUGH"))
    regions = (
        replace(
            base.constraints.regions[0],
            boundary=_rectangle_bounds(D("14"), D("17"), D("22"), D("23")),
        ),
        base.constraints.regions[1],
    )
    constraints = replace(
        base.constraints,
        csets=(
            CSet("GLOBAL_PHYSICAL", "physical", (ConstraintRule("width_min", D("0.20")),)),
            CSet("REGION_PHYSICAL_A", "physical", (ConstraintRule("width_min", D("0.40")),)),
            CSet("REGION_PHYSICAL_B", "physical", (ConstraintRule("width_min", D("0.20")),)),
        ),
        net_classes=(
            m.NetClass("POWER_A", m.NetClassDomain.PHYSICAL, "GLOBAL_PHYSICAL"),
            m.NetClass("POWER_B", m.NetClassDomain.PHYSICAL, "GLOBAL_PHYSICAL"),
        ),
        regions=regions,
    )
    return replace(
        base,
        technology=via_board().technology,
        constraints=constraints,
        padstacks=(padstack,),
        routing=m.BoardRouting(
            routes=(
                m.Route(
                    "NET_A",
                    "TOP",
                    D("0.30"),
                    (m.RouteSegment(route_inside),),
                ),
                m.Route(
                    "NET_A",
                    "TOP",
                    D("0.30"),
                    (m.RouteSegment(route_outside),),
                ),
                m.Route(
                    "NET_A",
                    "TOP",
                    D("0.30"),
                    tuple(m.RouteSegment(segment) for segment in route_bridge),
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
