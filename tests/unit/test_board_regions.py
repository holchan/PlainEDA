"""Typed source and fail-closed preflight for the characterized Region slice."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board._codec import encode
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.constraints import (
    characterized_region_general_geometry,
    characterized_region_rectangle,
    require_supported_relations,
)
from plaineda.board.unit_conversion import convert_board_units
from plaineda.commands.refactor import prepare
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Arc, Circle, Line, Path
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId, Units
from plaineda.native.allegro.board.connections import (
    read_regions,
    region_class_rule_fields,
    regions_plan,
)
from plaineda.native.allegro.board.port import PROFILE, preflight
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.support import temporary_directory

LAYER = "CONSTRAINT REGION/OUTER_LAYERS"


def rectangle(offset_x: D = D("0")) -> Path:
    points = (
        (D("100") + offset_x, D("100")),
        (D("200") + offset_x, D("100")),
        (D("200") + offset_x, D("200")),
        (D("100") + offset_x, D("200")),
    )
    return Path(
        tuple(
            Line(m.Point(*start), m.Point(*end))
            for start, end in zip(points, (*points[1:], points[0]), strict=True)
        ),
        closed=True,
    )


def polygon() -> Path:
    points = (
        m.Point(D("100"), D("100")),
        m.Point(D("300"), D("100")),
        m.Point(D("350"), D("200")),
        m.Point(D("250"), D("300")),
        m.Point(D("100"), D("250")),
    )
    return Path(
        tuple(
            Line(start, end) for start, end in zip(points, (*points[1:], points[0]), strict=True)
        ),
        closed=True,
    )


def arc_sector(
    *, center: m.Point | None = None, radius: D = D("20"), clockwise: bool = False
) -> Path:
    center = center or m.Point(D("100"), D("100"))
    start = m.Point(center.x + radius, center.y)
    end = m.Point(center.x, center.y + radius)
    return Path(
        (
            Arc(start, end, center, clockwise),
            Line(end, center),
            Line(center, start),
        ),
        closed=True,
    )


def region_observation(boundary: Path) -> Observation:
    segment_objects: list[NativeObject] = []
    for index, segment in enumerate(boundary.segments):
        fields: dict[str, object] = {
            "objType": "line",
            "startEnd": (
                (segment.start.x, segment.start.y),
                (segment.end.x, segment.end.y),
            ),
        }
        if isinstance(segment, Arc):
            fields.update(
                objType="arc",
                xy=(segment.center.x, segment.center.y),
                isCircle=False,
                isClockwise=segment.clockwise,
            )
        segment_objects.append(
            NativeObject(
                f"edge-{index}",
                Fields(tuple(sorted(fields.items()))),
                None,
            )
        )
    region = NativeObject(
        "region",
        Fields(
            (
                ("groupMembers", (Foreign("polygon"),)),
                ("name", "REGION_A"),
                ("objType", "group"),
                ("type", "REGION"),
            )
        ),
        None,
    )
    polygon_object = NativeObject(
        "polygon",
        Fields(
            tuple(
                sorted(
                    {
                        "layer": LAYER,
                        "objType": "polygon",
                        "parentGroups": (Foreign("region"),),
                        "segments": tuple(
                            Foreign(f"edge-{index}") for index in range(len(segment_objects))
                        ),
                    }.items()
                )
            )
        ),
        None,
    )
    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        (region, polygon_object, *segment_objects),
        (),
        (),
        (
            ("board_regions", ("REGION_A",)),
            (
                "board_region_class_rules",
                (("POWER", None, "REGION_A", "REGION_CSET", None, None),),
            ),
        ),
    )


def board(*, domain: m.NetClassDomain = m.NetClassDomain.PHYSICAL) -> m.Board:
    class_name = "POWER"
    family = "physical" if domain is m.NetClassDomain.PHYSICAL else "spacing"
    rule = "width_min" if family == "physical" else "shape_shape"
    constraints = m.BoardConstraints(
        csets=(CSet("REGION_CSET", family, (ConstraintRule(rule, D("0.2")),)),),
        net_classes=(m.NetClass(class_name, domain),),
        regions=(
            m.Region(
                "REGION_A",
                rectangle(),
                (LAYER,),
                (m.RegionClassRule(domain, class_name, "REGION_CSET"),),
            ),
        ),
    )
    return m.Board(
        EntityId("board-region-test"),
        "Region test",
        Units("mm", 4),
        logical=m.BoardLogical(
            nets=(
                m.Net(
                    "N_POWER",
                    classes=m.NetClassMemberships(**{domain.value: class_name}),
                ),
            )
        ),
        constraints=constraints,
    )


def two_region_board(*, region_class_relations: bool = False) -> m.Board:
    base = source.from_data(source.blank(unit="mm", accuracy=4))
    if not region_class_relations:
        return replace(
            base,
            constraints=m.BoardConstraints(
                regions=(
                    m.Region("REGION_A", rectangle(), (LAYER,)),
                    m.Region("REGION_B", rectangle(D("300")), (LAYER,)),
                )
            ),
        )

    return replace(
        base,
        logical=m.BoardLogical(
            nets=(
                m.Net("N_A", classes=m.NetClassMemberships(physical="POWER_A")),
                m.Net("N_B", classes=m.NetClassMemberships(physical="POWER_B")),
            )
        ),
        constraints=m.BoardConstraints(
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
                    rectangle(),
                    (LAYER,),
                    (m.RegionClassRule(m.NetClassDomain.PHYSICAL, "POWER_A", "REGION_PHYSICAL_A"),),
                ),
                m.Region(
                    "REGION_B",
                    rectangle(D("300")),
                    (LAYER,),
                    (m.RegionClassRule(m.NetClassDomain.PHYSICAL, "POWER_B", "REGION_PHYSICAL_B"),),
                ),
            ),
        ),
    )


def three_region_board() -> m.Board:
    base = source.from_data(source.blank(unit="mm", accuracy=4))
    names = ("POWER_A", "POWER_B", "POWER_C")
    csets = tuple(
        CSet(
            f"REGION_PHYSICAL_{name[-1]}",
            "physical",
            (ConstraintRule("width_min", D("0.20")),),
        )
        for name in names
    )
    return replace(
        base,
        logical=m.BoardLogical(
            nets=tuple(
                m.Net(
                    f"N_{name[-1]}",
                    classes=m.NetClassMemberships(physical=name),
                )
                for name in names
            )
        ),
        constraints=m.BoardConstraints(
            csets=csets,
            net_classes=tuple(m.NetClass(name, m.NetClassDomain.PHYSICAL) for name in names),
            regions=tuple(
                m.Region(
                    f"REGION_{name[-1]}",
                    rectangle(D(index * 300)),
                    (LAYER,),
                    (
                        m.RegionClassRule(
                            m.NetClassDomain.PHYSICAL,
                            name,
                            f"REGION_PHYSICAL_{name[-1]}",
                        ),
                    ),
                )
                for index, name in enumerate(names)
            ),
        ),
    )


def region_collection_board(count: int) -> m.Board:
    if not 1 <= count <= 6:
        raise ValueError("test fixture supports one to six Regions")
    base = source.from_data(source.blank(unit="mm", accuracy=4))
    letters = "ABCDEF"[:count]
    names = tuple(f"POWER_{letter}" for letter in letters)
    return replace(
        base,
        logical=m.BoardLogical(
            nets=tuple(
                m.Net(
                    f"N_{letter}",
                    classes=m.NetClassMemberships(physical=name),
                )
                for letter, name in zip(letters, names, strict=True)
            )
        ),
        constraints=m.BoardConstraints(
            csets=tuple(
                CSet(
                    f"REGION_PHYSICAL_{letter}",
                    "physical",
                    (ConstraintRule("width_min", D("0.20")),),
                )
                for letter in letters
            ),
            net_classes=tuple(m.NetClass(name, m.NetClassDomain.PHYSICAL) for name in names),
            regions=tuple(
                m.Region(
                    f"REGION_{letter}",
                    rectangle(D(index * 300)),
                    (LAYER,),
                    (
                        m.RegionClassRule(
                            m.NetClassDomain.PHYSICAL,
                            name,
                            f"REGION_PHYSICAL_{letter}",
                        ),
                    ),
                )
                for index, (letter, name) in enumerate(zip(letters, names, strict=True))
            ),
        ),
    )


def region_collection_observation(authored: m.Board) -> Observation:
    objects: list[NativeObject] = []
    relation_rows: list[tuple[str, None, str, str | None, str | None, str | None]] = []
    region_names: list[str] = []
    for region_index, region in enumerate(authored.constraints.regions):
        group_locator = f"region-group-{region_index}"
        region_names.append(region.name)
        children: list[Foreign] = []
        for shape_index, shape in enumerate(region.shapes):
            if not isinstance(shape.geometry, Path):
                raise ValueError("test observation supports path geometry")
            shape_ref = f"region-shape-{region_index}-{shape_index}"
            children.append(Foreign(shape_ref))
            segment_refs = tuple(
                Foreign(f"region-edge-{region_index}-{shape_index}-{edge_index}")
                for edge_index, _ in enumerate(shape.geometry.segments)
            )
            objects.append(
                NativeObject(
                    shape_ref,
                    Fields(
                        (
                            ("layer", shape.layer),
                            ("objType", "polygon"),
                            ("parentGroups", (Foreign(group_locator),)),
                            ("segments", segment_refs),
                        )
                    ),
                    None,
                )
            )
            for edge_index, segment in enumerate(shape.geometry.segments):
                if not isinstance(segment, Line):
                    raise ValueError("test observation supports line geometry")
                objects.append(
                    NativeObject(
                        segment_refs[edge_index].representation,
                        Fields(
                            (
                                ("objType", "line"),
                                (
                                    "startEnd",
                                    (
                                        (segment.start.x, segment.start.y),
                                        (segment.end.x, segment.end.y),
                                    ),
                                ),
                            )
                        ),
                        None,
                    )
                )
        objects.append(
            NativeObject(
                group_locator,
                Fields(
                    (
                        ("groupMembers", tuple(children)),
                        ("name", region.name),
                        ("objType", "group"),
                        ("type", "REGION"),
                    )
                ),
                None,
            )
        )
        for rule in region.class_rules:
            relation_rows.append(
                (
                    rule.class_name,
                    None,
                    region.name,
                    rule.cset if rule.domain is m.NetClassDomain.PHYSICAL else None,
                    rule.cset if rule.domain is m.NetClassDomain.SPACING else None,
                    rule.cset if rule.domain is m.NetClassDomain.SPACING else None,
                )
            )
    return Observation(
        objects[0].locator if objects else "root",
        ("LAYOUT", "BOARD"),
        tuple(objects),
        (),
        (),
        inventory=(
            ("board_regions", tuple(region_names)),
            ("board_region_class_rules", tuple(relation_rows)),
        ),
    )


def class_pair_region_board() -> m.Board:
    authored = board()
    region = replace(authored.constraints.regions[0], class_rules=())
    base = source.from_data(source.blank(unit="mm", accuracy=4))
    return replace(
        base,
        logical=m.BoardLogical(
            nets=(
                m.Net("N_A", classes=m.NetClassMemberships(spacing="CLASS_A")),
                m.Net("N_B", classes=m.NetClassMemberships(spacing="CLASS_B")),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(CSet("CLEARANCE", "spacing", (ConstraintRule("shape_shape", D("0.2")),)),),
            net_classes=(
                m.NetClass("CLASS_A", m.NetClassDomain.SPACING),
                m.NetClass("CLASS_B", m.NetClassDomain.SPACING),
            ),
            regions=(region,),
            class_pairs=(m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE", "REGION_A"),),
        ),
    )


def regional_spacing_self_pair_board() -> m.Board:
    authored = class_pair_region_board()
    return replace(
        authored,
        logical=m.BoardLogical(
            nets=(m.Net("N_A", classes=m.NetClassMemberships(spacing="CLASS_A")),)
        ),
        constraints=replace(
            authored.constraints,
            net_classes=(m.NetClass("CLASS_A", m.NetClassDomain.SPACING),),
            class_pairs=(m.ClassPair(("CLASS_A", "CLASS_A"), "CLEARANCE", "REGION_A"),),
        ),
    )


class BoardRegionTests(unittest.TestCase):
    def test_simple_line_region_uses_supported_shared_shape_pipeline(self):
        authored = board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(m.RegionShape(LAYER, polygon()),),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )

        self.assertTrue(characterized_region_general_geometry(polygon()))
        self.assertIn(Feature.REGION_GENERAL_GEOMETRY, source.required_features(authored))
        self.assertEqual(PROFILE.gate(Feature.REGION_GENERAL_GEOMETRY).status.value, "supported")
        preflight(authored)

        plan = "\n".join(regions_plan(authored))
        self.assertIn("axlPathLine", plan)
        self.assertIn(
            '(axlDBCreateOpenShape pedaPath nil "CONSTRAINT REGION/OUTER_LAYERS" nil)',
            plan,
        )
        self.assertIn("axlDBCreateCloseShape pedaRegionOpen0_0 t", plan)
        self.assertIn("axlRegionAdd pedaRegion0 pedaRegionShape0_0", plan)
        self.assertNotIn("axlDBCreateRectangle", plan)

        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
        self.assertEqual(source.data(loaded), source.data(authored))

        observed = read_regions(region_observation(polygon()), Units("mm", 4), authored)
        self.assertEqual(observed, (region,))

    def test_circular_arc_sector_uses_shared_builder_reader_and_comparison(self):
        authored = board()
        boundary = arc_sector()
        region = replace(
            authored.constraints.regions[0],
            shapes=(m.RegionShape(LAYER, boundary),),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )

        self.assertTrue(characterized_region_general_geometry(boundary))
        self.assertIn(Feature.REGION_GENERAL_GEOMETRY, source.required_features(authored))
        self.assertEqual(PROFILE.gate(Feature.REGION_GENERAL_GEOMETRY).status.value, "supported")
        preflight(authored)

        plan = "\n".join(regions_plan(authored))
        self.assertIn("axlPathArcCenter pedaPath", plan)
        self.assertEqual(plan.count("axlPathLine pedaPath"), 2)
        self.assertIn("axlDBCreateOpenShape pedaPath nil", plan)
        self.assertIn("axlDBCreateCloseShape pedaRegionOpen0_0 t", plan)
        self.assertIn("axlRegionAdd pedaRegion0 pedaRegionShape0_0", plan)

        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
        self.assertEqual(source.data(loaded), source.data(authored))
        observed_regions = read_regions(region_observation(boundary), Units("mm", 4), authored)
        self.assertEqual(observed_regions, (region,))

        rotated_boundary = Path((*boundary.segments[1:], boundary.segments[0]), closed=True)
        rotated_region = replace(
            region,
            shapes=(m.RegionShape(LAYER, rotated_boundary),),
        )
        rotated = replace(
            authored,
            constraints=replace(authored.constraints, regions=(rotated_region,)),
        )
        self.assertEqual(compare(authored, rotated), ())

        reversed_boundary = Path(
            tuple(
                Arc(segment.end, segment.start, segment.center, not segment.clockwise)
                if isinstance(segment, Arc)
                else Line(segment.end, segment.start)
                for segment in reversed(boundary.segments)
            ),
            closed=True,
        )
        reversed_region = replace(
            region,
            shapes=(m.RegionShape(LAYER, reversed_boundary),),
        )
        reversed_board = replace(
            authored,
            constraints=replace(authored.constraints, regions=(reversed_region,)),
        )
        self.assertEqual(compare(authored, reversed_board), ())

        changed_boundary = arc_sector(center=m.Point(D("101"), D("100")))
        changed_region = replace(
            region,
            shapes=(m.RegionShape(LAYER, changed_boundary),),
        )
        changed = replace(
            authored,
            constraints=replace(authored.constraints, regions=(changed_region,)),
        )
        self.assertNotEqual(compare(authored, changed), ())

        duplicated_region = replace(
            region,
            shapes=(region.shapes[0], region.shapes[0]),
        )
        duplicated = replace(
            authored,
            constraints=replace(authored.constraints, regions=(duplicated_region,)),
        )
        self.assertNotEqual(compare(authored, duplicated), ())
        with self.assertRaises(PlainEDAError) as cardinality:
            preflight(duplicated)
        self.assertEqual(
            cardinality.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

        analytic_center = m.Point(D("100.00001"), D("100.00001"))
        off_grid = Path(
            (
                Arc(
                    m.Point(D("120"), D("100")),
                    m.Point(D("100"), D("120")),
                    analytic_center,
                ),
                Line(m.Point(D("100"), D("120")), analytic_center),
                Line(analytic_center, m.Point(D("120"), D("100"))),
            ),
            closed=True,
        )
        off_grid_region = replace(region, shapes=(m.RegionShape(LAYER, off_grid),))
        off_grid_board = replace(
            authored,
            constraints=replace(authored.constraints, regions=(off_grid_region,)),
        )
        with self.assertRaises(PlainEDAError) as grid_error:
            regions_plan(off_grid_board)
        self.assertEqual(grid_error.exception.diagnostic.code, "OFF_NATIVE_GRID")

    def test_nonradial_arc_region_path_remains_fail_closed(self):
        authored = board()
        start = m.Point(D("120"), D("100"))
        end = m.Point(D("100"), D("120"))
        off_center = m.Point(D("90"), D("120"))
        center = m.Point(D("100"), D("100"))
        boundary = Path(
            (
                Arc(start, end, center),
                Line(end, off_center),
                Line(off_center, start),
            ),
            closed=True,
        )
        candidate = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(
                    replace(
                        authored.constraints.regions[0],
                        shapes=(m.RegionShape(LAYER, boundary),),
                    ),
                ),
            ),
        )

        self.assertFalse(characterized_region_general_geometry(boundary))
        with self.assertRaises(PlainEDAError) as unsupported:
            preflight(candidate)
        self.assertEqual(
            unsupported.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

    def test_circle_region_path_is_supported(self):
        authored = board()
        circle = Circle(m.Point(D("100"), D("100")), D("25"))
        region = replace(
            authored.constraints.regions[0],
            shapes=(m.RegionShape(LAYER, circle),),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        self.assertTrue(characterized_region_general_geometry(circle))
        self.assertIn(Feature.REGION_GENERAL_GEOMETRY, source.required_features(authored))
        self.assertEqual(PROFILE.gate(Feature.REGION_GENERAL_GEOMETRY).status.value, "supported")
        plan = "\n".join(regions_plan(authored))
        self.assertIn("axlPathStartCircle", plan)
        self.assertIn("axlDBCreateOpenShape pedaPath nil", plan)
        preflight(authored)

    def test_region_planner_fails_closed_on_unrecognized_geometry_type(self):
        authored = board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                m.RegionShape(LAYER, SimpleNamespace(closed=True, segments=polygon().segments)),
            ),
        )
        candidate = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )

        with (
            patch(
                "plaineda.native.allegro.board.connections.board_constraints."
                "characterized_region_general_geometry",
                return_value=True,
            ),
            self.assertRaises(PlainEDAError) as unsupported,
        ):
            regions_plan(candidate)

        self.assertEqual(
            unsupported.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

    def test_general_region_polygon_refuses_self_intersection(self):
        points = (
            m.Point(D("100"), D("100")),
            m.Point(D("300"), D("300")),
            m.Point(D("100"), D("300")),
            m.Point(D("300"), D("100")),
        )
        bow_tie = Path(
            tuple(
                Line(start, end)
                for start, end in zip(points, (*points[1:], points[0]), strict=True)
            ),
            closed=True,
        )
        self.assertFalse(characterized_region_general_geometry(bow_tie))
        authored = board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(m.RegionShape(LAYER, bow_tie),),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        with self.assertRaises(PlainEDAError) as unsupported:
            preflight(authored)
        self.assertEqual(
            unsupported.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )
        self.assertIn("simple closed line-only polygon", unsupported.exception.diagnostic.message)

        retracing_points = (
            m.Point(D("0"), D("0")),
            m.Point(D("10"), D("0")),
            m.Point(D("5"), D("0")),
            m.Point(D("5"), D("5")),
            m.Point(D("0"), D("5")),
        )
        retracing = Path(
            tuple(
                Line(start, end)
                for start, end in zip(
                    retracing_points,
                    (*retracing_points[1:], retracing_points[0]),
                    strict=True,
                )
            ),
            closed=True,
        )
        self.assertNotEqual(
            sum(
                (
                    first.x * second.y - second.x * first.y
                    for first, second in zip(
                        retracing_points,
                        (*retracing_points[1:], retracing_points[0]),
                        strict=True,
                    )
                ),
                D("0"),
            ),
            D("0"),
        )
        self.assertFalse(characterized_region_general_geometry(retracing))

        straight_through_points = (
            m.Point(D("0"), D("0")),
            m.Point(D("5"), D("0")),
            m.Point(D("10"), D("0")),
            m.Point(D("10"), D("10")),
            m.Point(D("0"), D("10")),
        )
        straight_through = Path(
            tuple(
                Line(start, end)
                for start, end in zip(
                    straight_through_points,
                    (*straight_through_points[1:], straight_through_points[0]),
                    strict=True,
                )
            ),
            closed=True,
        )
        self.assertTrue(characterized_region_general_geometry(straight_through))

    def test_legacy_single_boundary_source_migrates_to_typed_shape(self):
        legacy = Table(
            (
                (
                    "regions",
                    (
                        Table(
                            (
                                ("boundary", encode(rectangle())),
                                ("class_rules", ()),
                                ("layers", (LAYER,)),
                                ("name", "REGION_A"),
                            )
                        ),
                    ),
                ),
                ("schema", source.section_schema("constraints")),
            )
        )

        decoded = source._section("constraints", legacy)

        self.assertEqual(len(decoded.regions), 1)
        region = decoded.regions[0]
        self.assertEqual(region.name, "REGION_A")
        self.assertEqual(region.layers, (LAYER,))
        self.assertEqual(len(region.shapes), 1)
        geometry = region.shapes[0].geometry
        self.assertTrue(characterized_region_rectangle(geometry))
        points = tuple(segment.start for segment in geometry.segments)
        self.assertEqual(
            (
                min(point.x for point in points),
                max(point.x for point in points),
                min(point.y for point in points),
                max(point.y for point in points),
            ),
            (D("100"), D("200"), D("100"), D("200")),
        )

    def test_region_and_region_class_have_readable_source_and_roundtrip(self):
        authored = board()
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest)
            self.assertEqual(source.data(loaded.value), source.data(authored))
            self.assertEqual(loaded.document, source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertIn('name = "REGION_A"', text)
            self.assertIn('class = "POWER"', text)
            self.assertNotIn("class_name", text)
        self.assertIn(Feature.REGIONS, source.required_features(authored))
        self.assertIn('(axlRegionCreate "REGION_A")', "\n".join(regions_plan(authored)))
        self.assertIn("axlDBCreateRectangle", "\n".join(regions_plan(authored)))
        self.assertIn("'physical", "\n".join(regions_plan(authored)))

    def test_two_rectangular_shapes_are_owned_by_one_region_and_roundtrip(self):
        authored = board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                *authored.constraints.regions[0].shapes,
                m.RegionShape(LAYER, rectangle(D("300"))),
            ),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )
        self.assertTrue(compare(board(), authored))
        moved_second_shape = replace(
            region,
            shapes=(
                region.shapes[0],
                m.RegionShape(LAYER, rectangle(D("400"))),
            ),
        )
        self.assertTrue(
            compare(
                authored,
                replace(
                    authored,
                    constraints=replace(authored.constraints, regions=(moved_second_shape,)),
                ),
            )
        )
        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(source.data(loaded), source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertEqual(text.count("[[regions.shapes]]"), 2)
            self.assertEqual(text.count('type = "rectangle"'), 2)
            self.assertNotIn("boundary =", text)

        plan = "\n".join(regions_plan(authored))
        self.assertEqual(plan.count("axlDBCreateRectangle"), 2)
        self.assertEqual(plan.count("axlRegionAdd"), 2)
        self.assertEqual(plan.count("axlRegionCreate"), 1)

    def test_three_disjoint_rectangular_shapes_roundtrip_plan_and_native_readback(self):
        authored = board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                authored.constraints.regions[0].shapes[0],
                m.RegionShape(LAYER, rectangle(D("300"))),
                m.RegionShape(LAYER, rectangle(D("600"))),
            ),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )

        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(source.data(loaded), source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertEqual(text.count("[[regions.shapes]]"), 3)
            self.assertEqual(text.count('type = "rectangle"'), 3)

        plan = "\n".join(regions_plan(authored))
        self.assertEqual(plan.count("axlDBCreateRectangle"), 3)
        self.assertEqual(plan.count("axlRegionAdd"), 3)
        self.assertEqual(plan.count("axlRegionCreate"), 1)
        self.assertEqual(plan.count("axlCnsClassTableCreate"), 1)

        observed = read_regions(region_collection_observation(authored), authored.units, authored)
        self.assertEqual(observed, (region,))
        fewer_shapes = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(replace(region, shapes=region.shapes[:2]),),
            ),
        )
        self.assertTrue(compare(authored, fewer_shapes))

    def test_multiple_region_owners_can_each_own_disjoint_rectangle_sets(self):
        authored = two_region_board(region_class_relations=True)
        first, second = authored.constraints.regions
        authored = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(
                    replace(
                        first,
                        shapes=(
                            first.shapes[0],
                            m.RegionShape(LAYER, rectangle(D("300"))),
                        ),
                    ),
                    replace(
                        second,
                        shapes=(
                            m.RegionShape(LAYER, rectangle(D("600"))),
                            m.RegionShape(LAYER, rectangle(D("900"))),
                        ),
                    ),
                ),
            ),
        )

        require_supported_relations(authored)
        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(source.data(loaded), source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertEqual(text.count("[[regions]]"), 2)
            self.assertEqual(text.count("[[regions.shapes]]"), 4)

        plan = "\n".join(regions_plan(authored))
        self.assertEqual(plan.count("axlRegionCreate"), 2)
        self.assertEqual(plan.count("axlDBCreateRectangle"), 4)
        self.assertEqual(plan.count("axlRegionAdd"), 4)
        self.assertEqual(plan.count("axlCnsClassTableCreate"), 2)
        self.assertEqual(
            read_regions(region_collection_observation(authored), authored.units, authored),
            authored.constraints.regions,
        )

        # A class relationship attached to the other Region remains observable; it is not
        # inferred from proximity or repaired by shape ownership.
        wrong_owner = replace(
            authored.constraints.regions[1],
            class_rules=(
                replace(
                    authored.constraints.regions[1].class_rules[0],
                    class_name="POWER_A",
                    cset="REGION_PHYSICAL_A",
                ),
            ),
        )
        changed_owner = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(authored.constraints.regions[0], wrong_owner),
            ),
        )
        self.assertTrue(compare(authored, changed_owner))

        # Removing one child changes the authored multiset and remains detectable.
        reduced_first = replace(
            authored.constraints.regions[0],
            shapes=authored.constraints.regions[0].shapes[:1],
        )
        reduced = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(reduced_first, authored.constraints.regions[1]),
            ),
        )
        self.assertTrue(compare(authored, reduced))
        preflight(reduced)
        reduced_plan = "\n".join(regions_plan(reduced))
        self.assertEqual(reduced_plan.count("axlRegionCreate"), 2)
        self.assertEqual(reduced_plan.count("axlDBCreateRectangle"), 3)

    def test_multi_shape_region_owners_reject_cross_owner_overlap(self):
        authored = two_region_board(region_class_relations=True)
        first, second = authored.constraints.regions
        first = replace(
            first,
            shapes=(first.shapes[0], m.RegionShape(LAYER, rectangle(D("300")))),
        )
        second = replace(
            second,
            shapes=(
                m.RegionShape(LAYER, rectangle(D("600"))),
                m.RegionShape(LAYER, rectangle(D("900"))),
            ),
        )
        valid = replace(
            authored,
            constraints=replace(authored.constraints, regions=(first, second)),
        )
        overlapping_second = replace(
            second,
            shapes=(second.shapes[0], m.RegionShape(LAYER, rectangle(D("300")))),
        )
        overlapping = replace(
            valid,
            constraints=replace(
                valid.constraints,
                regions=(first, overlapping_second),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            preflight(overlapping)
        self.assertEqual(
            caught.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )
        self.assertIn("REGION_A,REGION_B", caught.exception.diagnostic.location)
        with self.assertRaises(PlainEDAError) as reader_overlap:
            read_regions(region_collection_observation(overlapping), overlapping.units, overlapping)
        self.assertEqual(
            reader_overlap.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

    def test_region_shape_profiles_admit_arbitrary_disjoint_cardinalities(self):
        single = board()
        single_region = single.constraints.regions[0]
        four_children = replace(
            single_region,
            shapes=(
                *single_region.shapes,
                m.RegionShape(LAYER, rectangle(D("300"))),
                m.RegionShape(LAYER, rectangle(D("600"))),
                m.RegionShape(LAYER, rectangle(D("900"))),
            ),
        )
        one_by_four = replace(
            single,
            constraints=replace(single.constraints, regions=(four_children,)),
        )
        preflight(one_by_four)
        self.assertEqual("\n".join(regions_plan(one_by_four)).count("axlDBCreateRectangle"), 4)

        two = two_region_board(region_class_relations=True)
        first, second = two.constraints.regions
        two_by_one = replace(
            two,
            constraints=replace(
                two.constraints,
                regions=(
                    replace(
                        first,
                        shapes=(
                            *first.shapes,
                            m.RegionShape(LAYER, rectangle(D("-300"))),
                        ),
                    ),
                    second,
                ),
            ),
        )
        preflight(two_by_one)
        self.assertEqual("\n".join(regions_plan(two_by_one)).count("axlDBCreateRectangle"), 3)
        self.assertEqual(
            read_regions(region_collection_observation(two_by_one), two_by_one.units, two_by_one),
            two_by_one.constraints.regions,
        )

        three = region_collection_board(3)
        first_region, *remaining = three.constraints.regions
        one_multi_child = replace(
            three,
            constraints=replace(
                three.constraints,
                regions=(
                    replace(
                        first_region,
                        shapes=(
                            first_region.shapes[0],
                            m.RegionShape(LAYER, rectangle(D("900"))),
                        ),
                    ),
                    *remaining,
                ),
            ),
        )
        preflight(one_multi_child)
        self.assertEqual("\n".join(regions_plan(one_multi_child)).count("axlDBCreateRectangle"), 4)

        six = region_collection_board(6)
        preflight(six)
        six_plan = "\n".join(regions_plan(six))
        self.assertEqual(six_plan.count("axlRegionCreate"), 6)
        self.assertEqual(six_plan.count("axlDBCreateRectangle"), 6)
        self.assertEqual(
            read_regions(region_collection_observation(six), six.units, six),
            six.constraints.regions,
        )

    def test_additional_region_shape_coordinates_convert_with_the_design_units(self):
        authored = board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                *authored.constraints.regions[0].shapes,
                m.RegionShape(LAYER, rectangle(D("300"))),
            ),
        )
        authored = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )

        converted = convert_board_units(authored, Units("mil", 4)).board

        shapes = converted.constraints.regions[0].shapes
        self.assertEqual(len(shapes), 2)
        x_origins = sorted(
            min(segment.start.x for segment in shape.geometry.segments)
            for shape in shapes
            if isinstance(shape.geometry, Path)
        )
        self.assertEqual(x_origins[1] - x_origins[0], D("11811.0236"))

    def test_region_shapes_reject_overlap_or_multiple_owners(self):
        authored = board()
        region = authored.constraints.regions[0]
        overlapping = replace(
            region,
            shapes=(*region.shapes, m.RegionShape(LAYER, rectangle(D("50")))),
        )
        with self.assertRaises(PlainEDAError) as overlap:
            preflight(
                replace(
                    authored,
                    constraints=replace(authored.constraints, regions=(overlapping,)),
                )
            )
        self.assertEqual(overlap.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED")

        two = two_region_board(region_class_relations=True)
        first = replace(
            two.constraints.regions[0],
            shapes=(
                *two.constraints.regions[0].shapes,
                m.RegionShape(LAYER, rectangle(D("-300"))),
            ),
        )
        second = replace(
            two.constraints.regions[1],
            shapes=(
                two.constraints.regions[1].shapes[0],
                m.RegionShape(LAYER, rectangle(D("600"))),
            ),
        )
        multiple = replace(
            two,
            constraints=replace(two.constraints, regions=(first, second)),
        )
        preflight(multiple)

        without_physical_owner = replace(
            region,
            shapes=(
                *region.shapes,
                m.RegionShape(LAYER, rectangle(D("300"))),
            ),
            class_rules=(),
        )
        no_owner_board = replace(
            source.from_data(source.blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(regions=(without_physical_owner,)),
        )
        with self.assertRaises(PlainEDAError) as no_relation:
            preflight(no_owner_board)
        self.assertEqual(
            no_relation.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED"
        )

        spacing = board(domain=m.NetClassDomain.SPACING)
        spacing_region = replace(
            spacing.constraints.regions[0],
            shapes=(
                *spacing.constraints.regions[0].shapes,
                m.RegionShape(LAYER, rectangle(D("300"))),
            ),
        )
        with self.assertRaises(PlainEDAError) as spacing_owner:
            preflight(
                replace(
                    spacing,
                    constraints=replace(spacing.constraints, regions=(spacing_region,)),
                )
            )
        self.assertEqual(
            spacing_owner.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED"
        )

    def test_three_region_children_preserve_duplicate_ownership_and_overlap_refusals(self):
        authored = board()
        region = replace(
            authored.constraints.regions[0],
            shapes=(
                authored.constraints.regions[0].shapes[0],
                m.RegionShape(LAYER, rectangle(D("300"))),
                m.RegionShape(LAYER, rectangle(D("600"))),
            ),
        )
        three_shapes = replace(
            authored,
            constraints=replace(authored.constraints, regions=(region,)),
        )

        overlapping = replace(
            region,
            shapes=(*region.shapes[:2], m.RegionShape(LAYER, rectangle(D("50")))),
        )
        with self.assertRaises(PlainEDAError) as overlap:
            preflight(
                replace(
                    three_shapes,
                    constraints=replace(three_shapes.constraints, regions=(overlapping,)),
                )
            )
        self.assertEqual(overlap.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED")

        observation = region_collection_observation(three_shapes)
        group = next(
            item for item in observation.objects if item.attributes.get("objType") == "group"
        )
        members = group.attributes.get("groupMembers")
        self.assertIsInstance(members, tuple)
        repeated_group = replace(
            group,
            attributes=Fields(
                tuple(
                    (key, (*members[:-1], members[0]) if key == "groupMembers" else value)
                    for key, value in group.attributes.entries
                )
            ),
        )
        malformed = replace(
            observation,
            objects=tuple(
                repeated_group if item.locator == group.locator else item
                for item in observation.objects
            ),
        )
        with self.assertRaises(PlainEDAError) as duplicate_member:
            read_regions(malformed, three_shapes.units, three_shapes)
        self.assertEqual(
            duplicate_member.exception.diagnostic.code,
            "BOARD_NATIVE_REGION_OWNERSHIP_UNCLASSIFIED",
        )

    def test_multi_shape_region_still_rejects_nonsimple_arc_paths_and_nonphysical_relations(self):
        authored = board()
        region = authored.constraints.regions[0]
        three_shapes = replace(
            region,
            shapes=(
                region.shapes[0],
                m.RegionShape(LAYER, rectangle(D("300"))),
                m.RegionShape(
                    LAYER,
                    Path(
                        (
                            Line(m.Point(D("700"), D("100")), m.Point(D("800"), D("100"))),
                            Line(m.Point(D("800"), D("100")), m.Point(D("800"), D("200"))),
                            Arc(
                                m.Point(D("800"), D("200")),
                                m.Point(D("700"), D("100")),
                                m.Point(D("700"), D("200")),
                            ),
                        ),
                        closed=True,
                    ),
                ),
            ),
        )
        arc_candidate = replace(
            authored,
            constraints=replace(authored.constraints, regions=(three_shapes,)),
        )
        with self.assertRaises(PlainEDAError) as unsupported_geometry:
            preflight(arc_candidate)
        self.assertEqual(
            unsupported_geometry.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

        spacing = board(domain=m.NetClassDomain.SPACING)
        spacing_region = replace(
            spacing.constraints.regions[0],
            shapes=(
                spacing.constraints.regions[0].shapes[0],
                m.RegionShape(LAYER, rectangle(D("300"))),
                m.RegionShape(LAYER, rectangle(D("600"))),
            ),
        )
        with self.assertRaises(PlainEDAError) as unsupported_relation:
            preflight(
                replace(
                    spacing,
                    constraints=replace(spacing.constraints, regions=(spacing_region,)),
                )
            )
        self.assertEqual(
            unsupported_relation.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

    def test_native_region_reader_preserves_two_child_shapes_and_owner_relations(self):
        authored = board()
        points_by_prefix = {
            "a": ((100, 100), (200, 100), (200, 200), (100, 200)),
            "b": ((400, 100), (500, 100), (500, 200), (400, 200)),
        }
        objects: list[NativeObject] = [
            NativeObject(
                "group",
                Fields(
                    (
                        ("groupMembers", (Foreign("shape_a"), Foreign("shape_b"))),
                        ("name", "REGION_A"),
                        ("objType", "group"),
                        ("type", "REGION"),
                    )
                ),
                None,
            )
        ]
        for prefix, points in points_by_prefix.items():
            line_refs = tuple(Foreign(f"{prefix}_line_{index}") for index in range(4))
            objects.append(
                NativeObject(
                    f"shape_{prefix}",
                    Fields(
                        (
                            ("layer", LAYER),
                            ("objType", "polygon"),
                            ("parentGroups", (Foreign("group"),)),
                            ("segments", line_refs),
                        )
                    ),
                    None,
                )
            )
            closed_points = (*points[1:], points[0])
            for index, (start, end) in enumerate(zip(points, closed_points, strict=True)):
                objects.append(
                    NativeObject(
                        f"{prefix}_line_{index}",
                        Fields(
                            (
                                ("objType", "line"),
                                (
                                    "startEnd",
                                    (
                                        (D(start[0]), D(start[1])),
                                        (D(end[0]), D(end[1])),
                                    ),
                                ),
                            )
                        ),
                        None,
                    )
                )
        observed = Observation(
            "group",
            ("LAYOUT", "BOARD"),
            tuple(objects),
            (),
            (),
            inventory=(
                ("board_regions", ("REGION_A",)),
                (
                    "board_region_class_rules",
                    (("POWER", None, "REGION_A", "REGION_CSET", None, None),),
                ),
            ),
        )
        result = read_regions(observed, authored.units, authored)
        self.assertEqual(len(result), 1)
        self.assertEqual(len(result[0].shapes), 2)
        self.assertEqual(
            {shape.geometry for shape in result[0].shapes},
            {rectangle(), rectangle(D("300"))},
        )

    def test_two_disjoint_region_owners_roundtrip_and_plan_independently(self):
        authored = two_region_board()
        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(source.data(loaded), source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertEqual(text.count("[[regions]]"), 2)
        plan = "\n".join(regions_plan(authored))
        self.assertEqual(plan.count("axlRegionCreate"), 2)
        self.assertEqual(plan.count("axlDBCreateRectangle"), 2)

    def test_two_region_class_relations_resolve_independently(self):
        authored = two_region_board(region_class_relations=True)
        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
        self.assertEqual(source.data(loaded), source.data(authored))
        plan = "\n".join(regions_plan(authored))
        self.assertIn('(axlRegionCreate "REGION_A")', plan)
        self.assertIn('(axlRegionCreate "REGION_B")', plan)
        self.assertEqual(plan.count("axlCnsClassTableCreate"), 2)

    def test_three_disjoint_region_class_owners_roundtrip_and_plan_independently(self):
        authored = three_region_board()
        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
            self.assertEqual(source.data(loaded), source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertEqual(text.count("[[regions]]"), 3)
        plan = "\n".join(regions_plan(authored))
        self.assertEqual(plan.count("axlRegionCreate"), 3)
        self.assertEqual(plan.count("axlDBCreateRectangle"), 3)
        self.assertEqual(plan.count("axlCnsClassTableCreate"), 3)

    def test_four_region_collection_roundtrips_public_source_plan_and_readback(self):
        authored = region_collection_board(4)
        require_supported_relations(authored)
        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
        self.assertEqual(source.data(loaded), source.data(authored))

        plan = "\n".join(regions_plan(authored))
        self.assertEqual(plan.count("axlRegionCreate"), 4)
        self.assertEqual(plan.count("axlDBCreateRectangle"), 4)
        self.assertEqual(plan.count("axlCnsClassTableCreate"), 4)

        observed = read_regions(region_collection_observation(authored), authored.units, authored)
        self.assertEqual(observed, authored.constraints.regions)
        changed_region = replace(
            authored.constraints.regions[-1],
            shapes=(m.RegionShape(LAYER, rectangle(D("1300"))),),
        )
        changed = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(*authored.constraints.regions[:-1], changed_region),
            ),
        )
        self.assertTrue(compare(authored, changed))

    def test_n_plus_one_five_region_collection_roundtrips_public_preflight_plan_and_readback(self):
        authored = region_collection_board(5)
        require_supported_relations(authored)
        preflight(authored)
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest).value
        self.assertEqual(source.data(loaded), source.data(authored))
        plan = "\n".join(regions_plan(authored))
        self.assertEqual(plan.count("axlRegionCreate"), 5)
        self.assertEqual(plan.count("axlDBCreateRectangle"), 5)
        self.assertEqual(plan.count("axlCnsClassTableCreate"), 5)
        observed = read_regions(region_collection_observation(authored), authored.units, authored)
        self.assertEqual(observed, authored.constraints.regions)

    def test_region_slice_rejects_overlap_duplicate_names_and_extra_relation(self):
        two = two_region_board(region_class_relations=True)
        overlapping = replace(
            two.constraints.regions[1],
            shapes=(m.RegionShape(LAYER, rectangle(D("50"))),),
        )
        with self.assertRaises(PlainEDAError) as overlap:
            preflight(
                replace(
                    two,
                    constraints=replace(
                        two.constraints,
                        regions=(two.constraints.regions[0], overlapping),
                    ),
                )
            )
        self.assertEqual(overlap.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED")

        duplicate = replace(two.constraints.regions[1], name="region_a")
        with self.assertRaises(PlainEDAError):
            preflight(
                replace(
                    two,
                    constraints=replace(
                        two.constraints,
                        regions=(two.constraints.regions[0], duplicate),
                    ),
                )
            )

        three = three_region_board()
        overlapping_third = replace(
            three.constraints.regions[2],
            shapes=(m.RegionShape(LAYER, rectangle(D("250"))),),
        )
        with self.assertRaises(PlainEDAError) as three_owner_overlap:
            require_supported_relations(
                replace(
                    three,
                    constraints=replace(
                        three.constraints,
                        regions=(
                            three.constraints.regions[0],
                            three.constraints.regions[1],
                            overlapping_third,
                        ),
                    ),
                )
            )
        self.assertEqual(
            three_owner_overlap.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )
        self.assertIn("REGION_B,REGION_C", three_owner_overlap.exception.diagnostic.location)

        extra_rule = replace(
            two.constraints.regions[0],
            class_rules=(
                *two.constraints.regions[0].class_rules,
                two.constraints.regions[1].class_rules[0],
            ),
        )
        with self.assertRaises(PlainEDAError) as multiple:
            require_supported_relations(
                replace(
                    two,
                    constraints=replace(
                        two.constraints,
                        regions=(extra_rule, two.constraints.regions[1]),
                    ),
                )
            )
        self.assertEqual(
            multiple.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED"
        )

    def test_region_shapes_that_share_a_boundary_are_not_disjoint(self):
        two = two_region_board()
        touching_owner = replace(
            two.constraints.regions[1],
            shapes=(m.RegionShape(LAYER, rectangle(D("100"))),),
        )
        with self.assertRaises(PlainEDAError) as owners:
            preflight(
                replace(
                    two,
                    constraints=replace(
                        two.constraints,
                        regions=(two.constraints.regions[0], touching_owner),
                    ),
                )
            )
        self.assertEqual(owners.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED")

        one = board()
        first = one.constraints.regions[0]
        touching_shape = replace(
            first,
            shapes=(*first.shapes, m.RegionShape(LAYER, rectangle(D("100")))),
        )
        with self.assertRaises(PlainEDAError) as children:
            preflight(
                replace(
                    one,
                    constraints=replace(one.constraints, regions=(touching_shape,)),
                )
            )
        self.assertEqual(
            children.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED"
        )

    def test_region_geometry_and_relation_changes_remain_semantically_visible(self):
        authored = two_region_board(region_class_relations=True)
        moved = replace(
            authored.constraints.regions[1],
            shapes=(m.RegionShape(LAYER, rectangle(D("400"))),),
        )
        changed = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(authored.constraints.regions[0], moved),
            ),
        )
        self.assertTrue(compare(authored, changed))
        wrong_relation = replace(
            authored.constraints.regions[1],
            class_rules=(
                replace(authored.constraints.regions[1].class_rules[0], class_name="POWER_A"),
            ),
        )
        changed_relation = replace(
            authored,
            constraints=replace(
                authored.constraints,
                regions=(authored.constraints.regions[0], wrong_relation),
            ),
        )
        self.assertTrue(compare(authored, changed_relation))

    def test_regional_class_pair_is_typed_source_and_allows_global_same_pair(self):
        authored = class_pair_region_board()
        authored = replace(
            authored,
            constraints=replace(
                authored.constraints,
                class_pairs=(
                    m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE"),
                    m.ClassPair(("CLASS_B", "CLASS_A"), "CLEARANCE", "REGION_A"),
                ),
            ),
        )
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest)
            self.assertEqual(source.data(loaded.value), source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertIn('region = "REGION_A"', text)
            self.assertEqual(len(loaded.value.constraints.class_pairs), 2)
        preflight(authored)
        self.assertEqual(
            {pair.region for pair in authored.constraints.class_pairs}, {None, "REGION_A"}
        )

    def test_class_pair_same_net_cset_is_admitted_by_offline_planning(self):
        spacing = regional_spacing_self_pair_board()
        same_net = replace(
            spacing,
            constraints=replace(
                spacing.constraints,
                csets=(replace(spacing.constraints.csets[0], family="same_net"),),
            ),
        )
        preflight(same_net)
        reason = PROFILE.gate(Feature.CLASS_CLASS_SPACING).reason
        self.assertIn("Spacing or SameNet CSet", reason)
        self.assertIn("offline planning", reason)
        self.assertIn("Spacing CSet cases", reason)
        self.assertIn("regional self-pairs", reason)
        self.assertIn("global/regional coexistence", reason)

    def test_region_profile_reason_names_single_rectangle_without_test_address(self):
        reason = PROFILE.gate(Feature.REGIONS).reason
        self.assertIn("single-rectangle case", reason)
        self.assertNotIn("NativeBoardRegionTests.test_", reason)

    def test_regional_class_pair_accepts_reversed_source_order_and_canonicalizes(self):
        authored = class_pair_region_board()
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            constraints_path = manifest.parent / "board.sources" / "constraints.toml"
            contents = constraints_path.read_text(encoding="utf-8")
            canonical = 'classes = ["CLASS_A", "CLASS_B"]'
            self.assertIn(canonical, contents)
            constraints_path.write_text(
                contents.replace(canonical, 'classes = ["CLASS_B", "CLASS_A"]', 1),
                encoding="utf-8",
            )
            loaded = source.load(manifest).value
            self.assertEqual(
                loaded.constraints.class_pairs,
                (m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE", "REGION_A"),),
            )
            canonical_manifest = source.write_source(loaded, root / "canonical" / "board.toml")
            canonical_text = canonical_manifest.parent / "board.sources" / "constraints.toml"
            self.assertIn(
                canonical,
                canonical_text.read_text(encoding="utf-8"),
            )

    def test_regional_class_pair_requires_existing_region_and_rejects_scoped_duplicate(self):
        authored = class_pair_region_board()
        with self.assertRaises(PlainEDAError) as missing_region:
            source.from_data(
                source.data(
                    replace(
                        authored,
                        constraints=replace(
                            authored.constraints,
                            class_pairs=(
                                m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE", "MISSING"),
                            ),
                        ),
                    )
                )
            )
        self.assertEqual(
            missing_region.exception.diagnostic.code,
            "BOARD_DANGLING_CLASS_PAIR_REGION_REFERENCE",
        )
        with self.assertRaises(PlainEDAError) as duplicate:
            source.from_data(
                source.data(
                    replace(
                        authored,
                        constraints=replace(
                            authored.constraints,
                            class_pairs=(
                                m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE", "REGION_A"),
                                m.ClassPair(("CLASS_B", "CLASS_A"), "CLEARANCE", "REGION_A"),
                            ),
                        ),
                    )
                )
            )
        self.assertEqual(duplicate.exception.diagnostic.code, "BOARD_DUPLICATE_CLASS_PAIR")

    def test_region_rename_updates_class_pair_scope_reference(self):
        authored = class_pair_region_board()
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            plan, validate = prepare(
                manifest, "board-region", "REGION_A", "REGION_B", EMPTY_RESOLVER
            )
            plan.apply(root / "rename", validate)
            changed = source.load(manifest).value
        self.assertEqual(changed.constraints.class_pairs[0].region, "REGION_B")

    def test_regional_class_pair_fails_closed_for_unsupported_cset(self):
        authored = class_pair_region_board()
        with self.assertRaises(PlainEDAError):
            physical = replace(
                authored,
                constraints=replace(
                    authored.constraints,
                    class_pairs=(m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE", "REGION_A"),),
                    csets=(CSet("CLEARANCE", "electrical"),),
                ),
            )
            preflight(physical)

    def test_regional_spacing_self_pair_is_supported_when_class_is_populated(self):
        self_pair = regional_spacing_self_pair_board()
        preflight(self_pair)
        with temporary_directory() as root:
            manifest = source.write_source(self_pair, root / "board" / "board.toml")
            loaded = source.load(manifest).value
        self.assertEqual(loaded.constraints.class_pairs, self_pair.constraints.class_pairs)

    def test_regional_spacing_self_pair_requires_direct_class_membership(self):
        populated = regional_spacing_self_pair_board()
        unpopulated = replace(populated, logical=m.BoardLogical())
        with self.assertRaises(PlainEDAError) as unsupported:
            with temporary_directory() as root:
                manifest = source.write_source(unpopulated, root / "board" / "board.toml")
                loaded = source.load(manifest).value
            preflight(loaded)
        self.assertEqual(unsupported.exception.diagnostic.code, "BOARD_CLASS_PAIR_UNSUPPORTED")
        self.assertEqual(
            unsupported.exception.diagnostic.location,
            "constraints.class_pairs[0].classes=CLASS_A",
        )

    def test_regional_physical_self_pair_remains_unsupported(self):
        authored = class_pair_region_board()
        physical = replace(
            authored,
            logical=m.BoardLogical(
                nets=(m.Net("N_A", classes=m.NetClassMemberships(physical="CLASS_A")),)
            ),
            constraints=replace(
                authored.constraints,
                csets=(CSet("CLEARANCE", "physical", (ConstraintRule("width_min", D("0.2")),)),),
                net_classes=(m.NetClass("CLASS_A", m.NetClassDomain.PHYSICAL),),
                class_pairs=(m.ClassPair(("CLASS_A", "CLASS_A"), "CLEARANCE", "REGION_A"),),
            ),
        )
        with self.assertRaises(PlainEDAError) as unsupported:
            preflight(physical)
        self.assertEqual(unsupported.exception.diagnostic.code, "BOARD_CLASS_PAIR_UNSUPPORTED")

    def test_region_class_rejects_dangling_class_and_cset(self):
        authored = board()
        with self.assertRaises(PlainEDAError) as missing_class:
            source.from_data(
                source.data(
                    replace(
                        authored,
                        constraints=replace(
                            authored.constraints,
                            regions=(
                                replace(
                                    authored.constraints.regions[0],
                                    class_rules=(
                                        replace(
                                            authored.constraints.regions[0].class_rules[0],
                                            class_name="MISSING",
                                        ),
                                    ),
                                ),
                            ),
                        ),
                    )
                )
            )
        self.assertEqual(
            missing_class.exception.diagnostic.code,
            "BOARD_DANGLING_REGION_CLASS_REFERENCE",
        )

        with self.assertRaises(PlainEDAError) as missing_cset:
            preflight(
                replace(
                    authored,
                    constraints=replace(
                        authored.constraints,
                        regions=(
                            replace(
                                authored.constraints.regions[0],
                                class_rules=(
                                    replace(
                                        authored.constraints.regions[0].class_rules[0],
                                        cset="MISSING",
                                    ),
                                ),
                            ),
                        ),
                    ),
                )
            )
        self.assertEqual(
            missing_cset.exception.diagnostic.code,
            "BOARD_DANGLING_REGION_CSET_REFERENCE",
        )

    def test_spacing_and_same_net_region_class_use_distinct_native_fields(self):
        for family, native_family in (("spacing", "spacing"), ("same_net", "sameNet")):
            with self.subTest(family=family):
                authored = board(domain=m.NetClassDomain.SPACING)
                if family == "same_net":
                    authored = replace(
                        authored,
                        constraints=replace(
                            authored.constraints,
                            csets=(
                                CSet(
                                    "REGION_CSET",
                                    "same_net",
                                    (ConstraintRule("shape_shape", D("0.2")),),
                                ),
                            ),
                        ),
                    )
                preflight(authored)
                plan = "\n".join(regions_plan(authored))
                self.assertIn(f'\'{native_family} "REGION_CSET"', plan)
                with temporary_directory() as root:
                    manifest = source.write_source(authored, root / "board" / "board.toml")
                    loaded = source.load(manifest).value
                self.assertEqual(source.data(loaded), source.data(authored))

    def test_region_class_native_fields_decode_owner_family_and_refuse_ambiguity(self):
        self.assertEqual(
            region_class_rule_fields("REGION_PHYSICAL", None, None),
            (m.NetClassDomain.PHYSICAL, "REGION_PHYSICAL"),
        )
        self.assertEqual(
            region_class_rule_fields(None, "REGION_SPACING", None),
            (m.NetClassDomain.SPACING, "REGION_SPACING"),
        )
        self.assertEqual(
            region_class_rule_fields(None, None, "REGION_SAME_NET"),
            (m.NetClassDomain.SPACING, "REGION_SAME_NET"),
        )
        for fields in (
            (None, None, None),
            ("P", "S", None),
            ("", None, None),
            (1, None, None),
        ):
            with self.subTest(fields=fields), self.assertRaises(PlainEDAError):
                region_class_rule_fields(*fields)

    def test_spacing_region_class_requires_direct_membership_and_unambiguous_cset(self):
        authored = board(domain=m.NetClassDomain.SPACING)
        unpopulated = replace(
            authored,
            logical=m.BoardLogical(nets=(m.Net("N_POWER"),)),
        )
        with self.assertRaises(PlainEDAError) as missing_member:
            preflight(unpopulated)
        self.assertEqual(
            missing_member.exception.diagnostic.code,
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        )

        with self.assertRaises(PlainEDAError) as ambiguous_cset:
            replace(
                authored,
                constraints=replace(
                    authored.constraints,
                    csets=(
                        *authored.constraints.csets,
                        CSet(
                            "REGION_CSET",
                            "same_net",
                            (ConstraintRule("shape_shape", D("0.3")),),
                        ),
                    ),
                ),
            )
        self.assertEqual(
            ambiguous_cset.exception.diagnostic.code,
            "BOARD_AMBIGUOUS_REGION_CSET_REFERENCE",
        )

    def test_only_physical_or_spacing_region_class_domains_and_layer_are_supported(self):
        electrical_base = board(domain=m.NetClassDomain.SPACING)
        electrical = replace(
            electrical_base,
            logical=m.BoardLogical(
                nets=(m.Net("N_POWER", classes=m.NetClassMemberships(electrical="POWER")),)
            ),
            constraints=replace(
                electrical_base.constraints,
                csets=(CSet("REGION_CSET", "electrical"),),
                net_classes=(m.NetClass("POWER", m.NetClassDomain.ELECTRICAL),),
                regions=(
                    replace(
                        electrical_base.constraints.regions[0],
                        class_rules=(
                            m.RegionClassRule(m.NetClassDomain.ELECTRICAL, "POWER", "REGION_CSET"),
                        ),
                    ),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as domain:
            preflight(electrical)
        self.assertEqual(domain.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED")

        authored = board()
        with self.assertRaises(PlainEDAError) as layer:
            preflight(
                replace(
                    authored,
                    constraints=replace(
                        authored.constraints,
                        regions=(replace(authored.constraints.regions[0], layers=("TOP",)),),
                    ),
                )
            )
        self.assertEqual(layer.exception.diagnostic.code, "BOARD_UNSUPPORTED_REGION_LAYER")


if __name__ == "__main__":
    unittest.main()
