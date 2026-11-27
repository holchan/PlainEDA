"""Literal public-source controls for Symbol presentation ownership and fidelity."""

import tomllib
from copy import deepcopy

import pytest

from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_reference import ReferenceRequest
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from plaineda.symbol.model import Font

NORMAL = """
schema = "plaineda/symbol-unit/1"
id = "A"
color = 17
numbers_visible = false
names_visible = true
names_rotated = false
value = ' "normal" '
reference = "N"
properties = { Value = "view-normal", Local = "normal-only" }

[[labels]]
content = ' "normal label" '
at = [3, 5]
rotation = 90
justification = 2
color = 19
bounds = [[1, 2], [9, 12]]
[labels.font]
name = "Consolas"
height = -13
width = 2
weight = 700
italic = true
charset = 1
orientation = 900
escapement = 900

[[displays]]
property = "Value"
at = [7, 8]
rotation = 270
color = 20
mode = 0
value_if_present = true
locked = true
font = { default = true }

[[groups]]
name = "glyph"
at = [100, 200]
labels = [{ content = "local-normal", at = [11, 12], color = 21, font = { italic = true } }]

[[pins]]
id = "signal"
name = ' "IN" '
position = 2
start = [0, 0]
hotspot = [10, 0]
visible = false
number_visible = true
properties = { Name = "pin-normal" }

[[pins.displays]]
property = "Name"
at = [13, 14]
color = 22
mode = 4
font = { italic = true }

[[pins.displays]]
property = "Number"
at = [15, 16]
color = 23
mode = 0
"""

CONVERT = """
schema = "plaineda/symbol-unit/1"
id = "A"
convert = true
color = 27
numbers_visible = true
names_visible = false
names_rotated = true
value = ' "convert" '
reference = "C"
properties = { Value = "view-convert", Local = "convert-only" }

[[labels]]
content = ' "convert label" '
at = [-3, -5]
rotation = 270
justification = 1
color = 29
font = { default = true }

[[displays]]
property = "Value"
at = [-7, -8]
rotation = 90
color = 30
mode = 3
font = { name = "Courier New", height = -14 }

[[groups]]
name = "glyph"
at = [-100, -200]
labels = [{ content = "local-convert", at = [-11, -12], color = 31 }]

[[pins]]
id = "alternate"
name = ' "OUT" '
position = 7
start = [20, 30]
hotspot = [20, 40]
visible = true
number_visible = false
properties = { Name = "pin-convert" }

[[pins.displays]]
property = "Name"
at = [-13, -14]
color = 32
mode = 0

[[pins.displays]]
property = "Number"
at = [-15, -16]
color = 33
mode = 2
font = { name = "Consolas", weight = 700 }
"""

ROOT = """
schema = "plaineda/symbol/1"
id = "part"
name = "Presentation"
properties = { Value = "definition", Local = "definition-only" }

[[mappings]]
unit = "A"
designator = "D"
numbers = [{ position = 2, number = ' "PAD 2" ' }, { position = 7, number = "" }]
"""

CONTEXT = Context(EMPTY_RESOLVER)


def put(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(table(freeze(document))), encoding="utf8")
    return path


def source(root, arrangement, normal=None, convert=None, owner=None):
    normal = deepcopy(normal if normal is not None else tomllib.loads(NORMAL))
    convert = deepcopy(convert if convert is not None else tomllib.loads(CONVERT))
    owner = deepcopy(owner if owner is not None else tomllib.loads(ROOT))
    if arrangement == "inline":
        normal = {k: v for k, v in normal.items() if k not in ("schema", "id")}
        convert = {k: v for k, v in convert.items() if k not in ("schema", "id", "convert")}
        owner["units"] = [
            {
                "schema": "plaineda/symbol-unit/1",
                "id": "A",
                "views": [
                    {"name": "normal", **normal},
                    {"name": "convert", **convert},
                ],
            }
        ]
    else:
        put(root / "normal.toml", normal)
        put(root / "alternate.toml", convert)
        owner["units"] = [
            {
                "ref" if arrangement == "shared" else "file": "normal.toml",
                "convert_file": "alternate.toml",
            }
        ]
    return put(root / "symbol.toml", owner)


def literal_facts(symbol):
    assert symbol.properties == table(freeze({"Value": "definition", "Local": "definition-only"}))
    normal, convert = symbol.units[0].views
    assert (normal.name, convert.name) == ("normal", "convert")
    assert (normal.color, convert.color) == (17, 27)
    assert (normal.numbers_visible, normal.names_visible, normal.names_rotated) == (
        False,
        True,
        False,
    )
    assert (convert.numbers_visible, convert.names_visible, convert.names_rotated) == (
        True,
        False,
        True,
    )
    assert (normal.value, convert.value) == (' "normal" ', ' "convert" ')
    assert (normal.reference, convert.reference) == ("N", "C")
    assert normal.properties == table(freeze({"Value": "view-normal", "Local": "normal-only"}))
    assert convert.properties == table(freeze({"Value": "view-convert", "Local": "convert-only"}))
    label, alternate_label = normal.labels[0], convert.labels[0]
    assert (label.content, label.at, label.rotation, label.justification, label.color) == (
        ' "normal label" ',
        Point(3, 5),
        90,
        2,
        19,
    )
    assert label.bounds == (Point(1, 2), Point(9, 12))
    assert label.font == Font("Consolas", -13, 2, 700, True, 1, 900, 900)
    assert (
        alternate_label.content,
        alternate_label.at,
        alternate_label.rotation,
        alternate_label.justification,
        alternate_label.color,
        alternate_label.bounds,
    ) == (
        ' "convert label" ',
        Point(-3, -5),
        270,
        1,
        29,
        None,
    )
    assert alternate_label.font == Font("", 8, default=True)
    for view, origin, local, content, color in (
        (normal, Point(100, 200), Point(11, 12), "local-normal", 21),
        (convert, Point(-100, -200), Point(-11, -12), "local-convert", 31),
    ):
        group = view.groups[0]
        assert (group.name, group.at) == ("glyph", origin)
        assert (group.labels[0].at, group.labels[0].content, group.labels[0].color) == (
            local,
            content,
            color,
        )
    assert normal.groups[0].labels[0].font == Font(italic=True)
    assert convert.groups[0].labels[0].font == Font()
    for view, at, rotation, color, mode, value_if_present, locked, font in (
        (normal, Point(7, 8), 270, 20, 0, True, True, Font("", 8, default=True)),
        (convert, Point(-7, -8), 90, 30, 3, False, False, Font("Courier New", -14)),
    ):
        display = view.displays[0]
        assert (
            display.property,
            display.at,
            display.rotation,
            display.color,
            display.mode,
            display.value_if_present,
            display.locked,
            display.font,
        ) == (
            "Value",
            at,
            rotation,
            color,
            mode,
            value_if_present,
            locked,
            font,
        )
    pin, alternate = normal.pins[0], convert.pins[0]
    assert (
        pin.id,
        pin.name,
        pin.position,
        pin.start,
        pin.hotspot,
        pin.visible,
        pin.number_visible,
    ) == ("signal", ' "IN" ', 2, Point(0, 0), Point(10, 0), False, True)
    assert (
        alternate.id,
        alternate.name,
        alternate.position,
        alternate.start,
        alternate.hotspot,
        alternate.visible,
        alternate.number_visible,
    ) == (
        "alternate",
        ' "OUT" ',
        7,
        Point(20, 30),
        Point(20, 40),
        True,
        False,
    )
    assert pin.properties == table(freeze({"Name": "pin-normal"}))
    assert alternate.properties == table(freeze({"Name": "pin-convert"}))
    assert tuple((d.property, d.at, d.color, d.mode, d.font) for d in pin.displays) == (
        ("Name", Point(13, 14), 22, 4, Font(italic=True)),
        ("Number", Point(15, 16), 23, 0, Font()),
    )
    assert tuple((d.property, d.at, d.color, d.mode, d.font) for d in alternate.displays) == (
        ("Name", Point(-13, -14), 32, 0, Font()),
        ("Number", Point(-15, -16), 33, 2, Font("Consolas", weight=700)),
    )
    assert symbol.units[0].positions == frozenset({2, 7})
    assert symbol.mappings[0].numbers == ((2, ' "PAD 2" '), (7, ""))


@pytest.mark.parametrize("arrangement", ("inline", "owned", "shared"))
def test_literal_presentation_survives_relocated_writer_fixed_point(tmp_path, arrangement):
    original = source(tmp_path / "original", arrangement)
    before = {p: p.read_bytes() for p in original.parent.rglob("*.toml")}
    resolved = load_symbol(original)
    resolved.snapshot.verify()
    literal_facts(resolved.value)
    first, second = tmp_path / "first/symbol.toml", tmp_path / "relocated/symbol.toml"
    write_source(resolved.value, first)
    literal_facts(load_symbol(first).value)
    write_source(load_symbol(first).value, second)
    literal_facts(load_symbol(second).value)
    for path in (first, second):
        assert registry().diff(original, path, CONTEXT)[2] == ()
        relationships = sequence(load(path).require("units"))
        normal = load(path.parent / table(relationships[0]).require("file"))
        convert = load(path.parent / table(relationships[0]).require("convert_file"))
        assert normal.get("convert", False) is False
        assert convert.require("convert") is True
        assert table(sequence(normal.require("labels"))[0]).require("color") == 19
        assert table(sequence(convert.require("labels"))[0]).require("color") == 29
    assert {p.relative_to(first.parent): p.read_bytes() for p in first.parent.rglob("*.toml")} == {
        p.relative_to(second.parent): p.read_bytes() for p in second.parent.rglob("*.toml")
    }
    assert {p: p.read_bytes() for p in before} == before


CHANGES = (
    (("labels", 0, "content"), "changed"),
    (("labels", 0, "at"), [4, 6]),
    (("labels", 0, "rotation"), 180),
    (("labels", 0, "justification"), 3),
    (("labels", 0, "color"), 99),
    (("labels", 0, "bounds"), [[2, 3], [10, 13]]),
    (("labels", 0, "font"), {"name": "Tahoma", "height": -11, "italic": True}),
    (("groups", 0, "at"), [101, 201]),
    (("groups", 0, "labels", 0, "at"), [12, 13]),
    (("groups", 0, "labels", 0, "color"), 99),
    (("groups", 0, "labels", 0, "font"), {"weight": 700}),
    (("properties", "Value"), "changed-view"),
    (("displays", 0, "at"), [8, 9]),
    (("displays", 0, "rotation"), 180),
    (("displays", 0, "color"), 99),
    (("displays", 0, "mode"), 2),
    (("displays", 0, "value_if_present"), None),
    (("displays", 0, "locked"), None),
    (("displays", 0, "font"), {"weight": 700}),
    (("numbers_visible",), None),
    (("names_visible",), None),
    (("names_rotated",), None),
    (("color",), 99),
    (("pins", 0, "visible"), None),
    (("pins", 0, "number_visible"), None),
    (("pins", 0, "start"), [31, 32]),
    (("pins", 0, "hotspot"), [33, 34]),
    (("pins", 0, "name"), "changed-pin"),
    (("pins", 0, "properties", "Name"), "changed-pin-property"),
    (("pins", 0, "displays", 0, "mode"), 1),
    (("pins", 0, "displays", 0, "color"), 99),
    (("pins", 0, "displays", 0, "font"), {"height": -17}),
    (("pins", 0, "displays", 1, "mode"), 1),
    (("pins", 0, "displays", 1, "at"), [17, 18]),
)


@pytest.mark.parametrize("arrangement", ("inline", "owned", "shared"))
@pytest.mark.parametrize("view", ("normal", "convert"))
@pytest.mark.parametrize(
    "path,replacement", CHANGES, ids=[".".join(map(str, p)) for p, _ in CHANGES]
)
def test_public_diff_detects_each_presentation_fact(tmp_path, arrangement, view, path, replacement):
    normal, convert = tomllib.loads(NORMAL), tomllib.loads(CONVERT)
    selected = normal if view == "normal" else convert
    parent = selected
    for key in path[:-1]:
        parent = parent[key]
    if replacement is None:
        parent[path[-1]] = not parent.get(path[-1], False)
    else:
        parent[path[-1]] = replacement
    left = source(tmp_path / "left", arrangement)
    right = source(tmp_path / "right", arrangement, normal, convert)
    assert registry().diff(left, right, CONTEXT)[2]
    changed = load_symbol(right).value
    output = tmp_path / "written/symbol.toml"
    write_source(changed, output)
    assert load_symbol(output).value == changed
    assert registry().diff(right, output, CONTEXT)[2] == ()


@pytest.mark.parametrize("arrangement", ("inline", "owned", "shared"))
@pytest.mark.parametrize("owner", ("definition", "view", "group"))
def test_moving_values_or_labels_between_owners_changes_comparison(tmp_path, arrangement, owner):
    normal, convert, root = tomllib.loads(NORMAL), tomllib.loads(CONVERT), tomllib.loads(ROOT)
    if owner == "definition":
        root["properties"]["Value"], normal["properties"]["Value"] = (
            normal["properties"]["Value"],
            root["properties"]["Value"],
        )
    elif owner == "view":
        normal["labels"], convert["labels"] = convert["labels"], normal["labels"]
    else:
        normal["labels"], normal["groups"][0]["labels"] = (
            normal["groups"][0]["labels"],
            normal["labels"],
        )
    left = source(tmp_path / "left", arrangement)
    right = source(tmp_path / "right", arrangement, normal, convert, root)
    assert registry().diff(left, right, CONTEXT)[2]


@pytest.mark.parametrize(
    "target,field,value,code",
    (
        ("definition", "labels", [], "UNKNOWN_AUTHORED_FIELD"),
        ("definition", "displays", [], "UNKNOWN_AUTHORED_FIELD"),
        ("label", "visible", False, "UNKNOWN_AUTHORED_FIELD"),
        ("group", "displays", [], "UNKNOWN_AUTHORED_FIELD"),
        ("pin", "name_visible", False, "UNKNOWN_AUTHORED_FIELD"),
        ("display", "mode", 5, "INVALID_DISPLAY"),
        ("display", "rotation", 45, "INVALID_ROTATION"),
        ("label", "color", True, "EXPECTED_INTEGER"),
        ("view", "names_visible", 0, "EXPECTED_BOOLEAN"),
        ("mapping", "numbers", [{"position": 8, "number": "8"}], "REFERENCE_NOT_FOUND"),
    ),
)
def test_unrepresented_or_invalid_presentation_remains_refused(
    tmp_path, target, field, value, code
):
    normal, root = tomllib.loads(NORMAL), tomllib.loads(ROOT)
    selected = {
        "definition": root,
        "view": normal,
        "label": normal["labels"][0],
        "group": normal["groups"][0],
        "pin": normal["pins"][0],
        "display": normal["displays"][0],
        "mapping": root["mappings"][0],
    }[target]
    selected[field] = value
    path = source(tmp_path, "owned", normal=normal, owner=root)
    with pytest.raises(PlainEDAError) as caught:
        registry().load(path, CONTEXT)
    assert caught.value.diagnostic.code == code


def test_public_reference_exposes_presentation_at_its_actual_owners():
    reference = registry().reference("symbol", ReferenceRequest(schema="symbol"))
    types = table(reference.require("types"))

    def fields(name):
        return {
            table(f).require("name"): table(f)
            for f in sequence(
                reference.require("fields")
                if name == "symbol"
                else table(types.require(name)).require("fields")
            )
        }

    assert "properties" in fields("symbol")
    assert {"labels", "displays"}.isdisjoint(fields("symbol"))
    assert {"labels", "displays", "properties", "numbers_visible", "names_visible"} <= fields(
        "View"
    ).keys()
    assert {"name", "at", "graphics", "labels"} == fields("GraphicGroup").keys()
    assert {"color", "font", "bounds"} <= fields("Label").keys()
    assert "visible" not in fields("Label")
    assert {"visible", "number_visible", "displays", "properties"} <= fields("Pin").keys()
    assert "name_visible" not in fields("Pin")
    assert fields("Display")["mode"].require("type") == table(
        freeze(
            {
                "kind": "integer",
                "choices": [0, 1, 2, 3, 4],
            }
        )
    )
    assert fields("Font")["default"].require("default") is False
