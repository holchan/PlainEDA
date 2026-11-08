"""Two local component occurrences integrated with named Region-Class owners."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.geometry import Line, Path, Point
from tests.fixtures.board_component import component_board

_REGION_LAYER = "CONSTRAINT REGION/OUTER_LAYERS"


def _rectangle(offset_x: D) -> Path:
    points = (
        Point(D(100) + offset_x, D(100)),
        Point(D(200) + offset_x, D(100)),
        Point(D(200) + offset_x, D(200)),
        Point(D(100) + offset_x, D(200)),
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
