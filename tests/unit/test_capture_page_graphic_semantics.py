"""Page drawing XML preserves local geometry and independent instance state."""

import shutil
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import (
    Cubic,
    DrawingArc,
    DrawingLine,
    DrawingPolyline,
    Ellipse,
    Point,
    Rectangle,
)
from plaineda.core.geometry import Path as GeometryPath
from plaineda.native.capture.page_graphics import read, write
from plaineda.native.capture.schematics import read_design, write_design
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.xml import element, require_definition
from plaineda.schematic.engine import load, write_source
from plaineda.schematic.model import Page, Schematic
from plaineda.schematic.source import page_source_data
from plaineda.symbol.model import Graphic, Stroke

PRIMITIVES = (
    ("GraphicLineInst", DrawingLine(Point(-7, 3), Point(11, -5))),
    ("GraphicBoxInst", Rectangle(Point(-7, 3), Point(11, 19))),
    ("GraphicEllipseInst", Ellipse(Point(2, 11), Decimal("9"), Decimal("8"))),
    ("GraphicArcInst", DrawingArc(Point(29, 3), Point(-7, 23), (Point(-7, 3), Point(11, 19)))),
    ("GraphicPolylineInst", DrawingPolyline((Point(-7, 3), Point(-7, 3), Point(11, -5)))),
    ("GraphicPolygonInst", DrawingPolyline((Point(-7, 3), Point(11, -5), Point(3, 7)), True)),
    (
        "GraphicBezierInst",
        GeometryPath(
            (
                Cubic(Point(-7, 3), Point(19, -31), Point(23, 47), Point(11, -5)),
                Cubic(Point(11, -5), Point(-29, 53), Point(61, -67), Point(71, 73)),
            )
        ),
    ),
)
ALIASES = (("startX", "x1"), ("startY", "y1"), ("endX", "x2"), ("endY", "y2"))


@pytest.mark.parametrize("tag,geometry", PRIMITIVES)
@pytest.mark.parametrize("rotation", (0, 90, 180, 270))
@pytest.mark.parametrize("locked", (False, True))
def test_exact_local_geometry_and_independent_instance_state(tag, geometry, rotation, locked):
    value = Graphic(
        geometry,
        Stroke("unspecified", 3),
        at=Point(103, -211),
        rotation=rotation,
        name='  I42 "literal" Ω  ',
        color=7,
        locked=locked,
    )
    root = ET.Element("Page")
    assert write(root, value, 42) == 43
    node = root[0]
    assert node.tag == tag
    attributes = require_definition(node).attrib
    assert (attributes["locX"], attributes["locY"]) == ("103", "-211")
    assert attributes["rotation"] == str(rotation // 90)
    assert attributes["name"] == value.name
    assert attributes["color"] == "7"
    assert (node.find(tag + "Lock") is not None) == locked
    if tag == "GraphicLineInst":
        assert tuple(attributes[key] for key, _ in ALIASES) == ("-7", "3", "11", "-5")
    elif tag in {"GraphicBoxInst", "GraphicEllipseInst", "GraphicArcInst"}:
        assert tuple(attributes[key] for key in ("x1", "y1", "x2", "y2")) == ("-7", "3", "11", "19")
        if tag == "GraphicArcInst":
            assert tuple(attributes[key] for key, _ in ALIASES) == ("29", "3", "-7", "23")
    else:
        assert not {"x1", "y1", "x2", "y2"}.intersection(attributes)
        expected = (
            ((-7, 3), (19, -31), (23, 47), (11, -5), (-29, 53), (61, -67), (71, 73))
            if tag == "GraphicBezierInst"
            else tuple((int(point.x), int(point.y)) for point in geometry.points)
        )
        assert (
            tuple(
                (int(require_definition(child).get("x")), int(require_definition(child).get("y")))
                for child in node
                if child.tag.endswith("Point")
            )
            == expected
        )
    observed = read(ET.fromstring(ET.tostring(node)))
    assert observed == value
    rebuilt = ET.Element("Page")
    write(rebuilt, observed, 91)
    assert read(rebuilt[0]) == value


@pytest.mark.parametrize("native,alias", ALIASES)
def test_line_coordinate_aliases_are_exact_and_conflicts_refuse(native, alias):
    root = ET.Element("Page")
    node = element(root, "GraphicLineInst", **{native: 17, alias: "17.00"})
    expected = read(node)
    del require_definition(node).attrib[native]
    assert read(node) == expected
    require_definition(node).set(native, "29")
    with pytest.raises(PlainEDAError) as caught:
        read(node)
    assert caught.value.diagnostic.code == "CAPTURE_GRAPHIC_COORDINATE_CONFLICT"


@pytest.mark.parametrize("name,expected", (("I42", ""), ("I43", "I43"), (" I42 ", " I42 ")))
def test_only_matching_native_locator_is_removed(name, expected):
    node = element(ET.Element("Page"), "GraphicLineInst", dbId=42, name=name)
    assert read(node).name == expected
    require_definition(node).attrib.pop("dbId")
    assert read(node).name == name


def test_sparse_drawing_fields_and_literal_authored_locator_collision():
    node = element(ET.Element("Page"), "GraphicLineInst", startX=17)
    value = read(node)
    assert value == Graphic(DrawingLine(Point(17, 0), Point(0, 0)))
    row = page_source_data(Page("p", "P", graphics=(value,))).require("graphics")[0]
    assert {key for key, _ in row.entries} == {"geometry"}
    element(node, "GraphicLineInstLock", val=False)
    assert read(node) == value
    with pytest.raises(PlainEDAError) as caught:
        write(ET.Element("Page"), replace(value, name="I42"), 42)
    assert caught.value.diagnostic.code == "CAPTURE_GRAPHIC_NAME_COLLISION"
    root = ET.Element("Page")
    write(root, replace(value, name="I42"), 43)
    assert read(root[0]).name == "I42"


@pytest.mark.parametrize("pages", (1, 2))
def test_multiple_instances_xml_source_reload_and_relocated_fixed_points(tmp_path, pages):
    graphics = tuple(
        Graphic(
            geometry,
            Stroke("dash", index + 1),
            at=Point(100 * index + 3, -200 * index - 7),
            rotation=(index % 4) * 90,
            name=f'  object {index} "quoted"  ',
            color=index + 1,
            locked=bool(index % 2),
        )
        for index, (_, geometry) in enumerate(PRIMITIVES * 2)
    )
    design = Schematic(
        "drawing",
        "Drawing",
        tuple(Page(f"main/P{i}", f"P{i}", graphics=graphics) for i in range(pages)),
    )
    native = tmp_path / "drawing.xml"
    write_design(design, native)
    observed = read_design(native)
    assert schematic_state(observed) == schematic_state(design)
    rebuilt = tmp_path / "rebuilt.xml"
    write_design(observed, rebuilt)
    assert schematic_state(read_design(rebuilt)) == schematic_state(design)
    first = tmp_path / "first" / "schematic.toml"
    write_source(observed, first)
    loaded = load(first).value
    assert schematic_state(loaded) == schematic_state(design)
    second = tmp_path / "second" / "schematic.toml"
    write_source(loaded, second)

    def sources(directory):
        return {
            path.relative_to(directory): path.read_bytes() for path in directory.rglob("*.toml")
        }

    assert sources(first.parent) == sources(second.parent)
    relocated = tmp_path / "relocated"
    shutil.copytree(second.parent, relocated)
    relocated_value = load(relocated / second.name).value
    assert schematic_state(relocated_value) == schematic_state(design)
    write_source(relocated_value, tmp_path / "rewritten" / second.name)
    assert sources(tmp_path / "rewritten") == sources(relocated)
    text = "\n".join(data.decode() for data in sources(relocated).values())
    assert "dbId" not in text and "GraphicLineInst" not in text
    assert str(tmp_path) not in text
    changed = replace(graphics[0], at=Point(-999, 887))
    altered = replace(
        design,
        pages=(replace(design.pages[0], graphics=(changed, *graphics[1:])), *design.pages[1:]),
    )
    assert schematic_state(altered) != schematic_state(design)


@pytest.mark.parametrize(
    "change",
    (
        {"at": Point(1, 2)},
        {"rotation": 90},
        {"locked": True},
        {"name": "authored"},
        {"color": 7},
        {"stroke": Stroke(width=2)},
        {"geometry": DrawingLine(Point(-7, 3), Point(11, -6))},
    ),
)
def test_independent_object_differences_and_multiplicity_are_observable(change):
    original = Graphic(PRIMITIVES[0][1])

    def state(graphics):
        return schematic_state(Schematic("s", "S", (Page("p", "P", graphics=graphics),)))

    changed = replace(original, **change)
    assert state((original, original)) != state((original, changed))
    assert state((original, changed)) == state((changed, original))
    assert state((original, original)) != state((original,))


@pytest.mark.parametrize("rotation", (1, -1, 4))
def test_native_rotation_codes_remain_quarter_turns(rotation):
    node = element(ET.Element("Page"), "GraphicLineInst", rotation=rotation)
    if rotation == 1:
        assert read(node).rotation == 90
    else:
        with pytest.raises(PlainEDAError) as caught:
            read(node)
        assert caught.value.diagnostic.code == "INVALID_ROTATION"


@pytest.mark.parametrize("coordinate", ("0.5", "-3.125"))
def test_off_grid_page_geometry_remains_refused(coordinate):
    value = Graphic(DrawingLine(Point(Decimal(coordinate), 0), Point(1, 2)))
    with pytest.raises(PlainEDAError) as caught:
        write(ET.Element("Page"), value, 42)
    assert caught.value.diagnostic.code == "CAPTURE_OFF_GRID_COORDINATE"


@pytest.mark.parametrize("closed", (False, True))
@pytest.mark.parametrize("points", ((), (Point(3, 4),)))
def test_short_page_vertex_collections_remain_refused(closed, points):
    with pytest.raises(PlainEDAError) as caught:
        write(ET.Element("Page"), Graphic(DrawingPolyline(points, closed)), 42)
    assert caught.value.diagnostic.code == "CAPTURE_PAGE_SHORT_POLYLINE_UNSUPPORTED"


@pytest.mark.parametrize("corruption", ("attribute", "child", "lock", "duplicate-lock"))
def test_unowned_drawing_state_remains_refused(corruption):
    root = ET.Element("Page")
    write(root, Graphic(PRIMITIVES[0][1], locked=True), 42)
    node = root[0]
    if corruption == "attribute":
        require_definition(node).set("unowned", "1")
    elif corruption == "child":
        element(node, "UnknownDrawingField", val=1)
    elif corruption == "lock":
        require_definition(node.find("GraphicLineInstLock")).set("val", "2")
    else:
        element(node, "GraphicLineInstLock", val=True)
    with pytest.raises(PlainEDAError):
        read(node)


@pytest.mark.parametrize("geometry", (PRIMITIVES[0][1], PRIMITIVES[4][1], PRIMITIVES[6][1]))
def test_unsupported_open_fill_remains_refused(geometry):
    with pytest.raises(PlainEDAError):
        write(ET.Element("Page"), Graphic(geometry, Stroke(fill="solid")), 42)
