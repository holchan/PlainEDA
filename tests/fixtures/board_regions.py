"""Shared Board Region fixtures for unit and native tests."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board import source
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as GeometryPath

REGION_LAYER = "CONSTRAINT REGION/OUTER_LAYERS"


def region_board() -> m.Board:
    points = (
        Point(D("100"), D("100")),
        Point(D("200"), D("100")),
        Point(D("200"), D("200")),
        Point(D("100"), D("200")),
    )
    boundary = GeometryPath(
        tuple(
            Line(start, end) for start, end in zip(points, (*points[1:], points[0]), strict=True)
        ),
        closed=True,
    )
    return replace(
        source.from_data(source.blank(unit="mm", accuracy=4)),
        logical=m.BoardLogical(
            nets=(m.Net("N_POWER", classes=m.NetClassMemberships(physical="POWER")),)
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "REGION_PHYSICAL",
                    "physical",
                    (ConstraintRule("width_min", D("0.20")),),
                ),
            ),
            net_classes=(m.NetClass("POWER", m.NetClassDomain.PHYSICAL),),
            regions=(
                m.Region(
                    "REGION_A",
                    boundary,
                    (REGION_LAYER,),
                    (m.RegionClassRule(m.NetClassDomain.PHYSICAL, "POWER", "REGION_PHYSICAL"),),
                ),
            ),
        ),
    )


def four_region_class_board() -> m.Board:
    base = region_board()
    widths = (D("0.21"), D("0.29"), D("0.37"), D("0.43"))
    regions = []
    for index, letter in enumerate("ABCD"):
        points = tuple(
            Point(D(x + index * 300), D(y))
            for x, y in ((100, 100), (200, 100), (200, 200), (100, 200))
        )
        boundary = GeometryPath(
            tuple(Line(a, b) for a, b in zip(points, (*points[1:], points[0]), strict=True)),
            closed=True,
        )
        regions.append(
            m.Region(
                f"REGION_{letter}",
                boundary,
                (REGION_LAYER,),
                (
                    m.RegionClassRule(
                        m.NetClassDomain.PHYSICAL, f"POWER_{letter}", f"REGION_PHYSICAL_{letter}"
                    ),
                ),
            )
        )
    return replace(
        base,
        logical=m.BoardLogical(
            nets=tuple(
                m.Net(f"N_{letter}", classes=m.NetClassMemberships(physical=f"POWER_{letter}"))
                for letter in "ABCD"
            )
        ),
        constraints=m.BoardConstraints(
            csets=tuple(
                CSet(f"REGION_PHYSICAL_{letter}", "physical", (ConstraintRule("width_min", width),))
                for letter, width in zip("ABCD", widths, strict=True)
            ),
            net_classes=tuple(
                m.NetClass(f"POWER_{letter}", m.NetClassDomain.PHYSICAL) for letter in "ABCD"
            ),
            regions=tuple(regions),
        ),
    )


def spacing_region_class_board() -> m.Board:
    base = source.from_data(source.blank(unit="mm", accuracy=4))

    def boundary(offset: D) -> GeometryPath:
        points = (
            Point(D("100") + offset, D("100")),
            Point(D("200") + offset, D("100")),
            Point(D("200") + offset, D("200")),
            Point(D("100") + offset, D("200")),
        )
        return GeometryPath(
            tuple(
                Line(start, end)
                for start, end in zip(points, (*points[1:], points[0]), strict=True)
            ),
            closed=True,
        )

    return replace(
        base,
        logical=m.BoardLogical(
            nets=(
                m.Net("NET_SPACING", classes=m.NetClassMemberships(spacing="CLASS_SPACING")),
                m.Net("NET_SAME_NET", classes=m.NetClassMemberships(spacing="CLASS_SAME_NET")),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "REGION_SPACING",
                    "spacing",
                    (ConstraintRule("shape_shape", D("0.20")),),
                ),
                CSet(
                    "REGION_SAME_NET",
                    "same_net",
                    (ConstraintRule("shape_shape", D("0.15")),),
                ),
            ),
            net_classes=(
                m.NetClass("CLASS_SPACING", m.NetClassDomain.SPACING),
                m.NetClass("CLASS_SAME_NET", m.NetClassDomain.SPACING),
            ),
            regions=(
                m.Region(
                    "REGION_SPACING",
                    boundary(D("0")),
                    (REGION_LAYER,),
                    (
                        m.RegionClassRule(
                            m.NetClassDomain.SPACING, "CLASS_SPACING", "REGION_SPACING"
                        ),
                    ),
                ),
                m.Region(
                    "REGION_SAME_NET",
                    boundary(D("300")),
                    (REGION_LAYER,),
                    (
                        m.RegionClassRule(
                            m.NetClassDomain.SPACING, "CLASS_SAME_NET", "REGION_SAME_NET"
                        ),
                    ),
                ),
            ),
        ),
    )
