"""Board copper assignments must select layers with conducting functions."""

import io
import json
from contextlib import redirect_stdout
from dataclasses import fields, replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from plaineda.application import Context, registry
from plaineda.board import application as board_application
from plaineda.board import model as m
from plaineda.board import source
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.geometry import Line, Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import EntityId
from tests.fixtures.board_copper import copper_board
from tests.fixtures.board_vias import via_board


def stackup_board():
    board = via_board()
    technology = m.BoardTechnology(
        layers=(m.Layer("CORE", function=m.LayerFunction.DIELECTRIC),),
        stackups=(m.Stackup("PRIMARY", ("TOP", "CORE", "BOTTOM")),),
    )
    return replace(board, technology=technology)


def invoke(arguments):
    output = io.StringIO()
    with redirect_stdout(output):
        status = main([*arguments, "--json"])
    return status, json.loads(output.getvalue())


def assert_nonconductor(error, *, field, name, function):
    diagnostic = error.diagnostic
    assert diagnostic.code == "BOARD_NONCONDUCTOR_LAYER"
    assert diagnostic.location == field or diagnostic.location.endswith(f": {field}")
    assert name in diagnostic.message
    assert function in diagnostic.message
    assert diagnostic.remedy


def test_route_uses_layer_function_and_preserves_unknown_name_diagnostic():
    board = stackup_board()
    route = replace(board.routing.routes[0], layer="CORE")
    with pytest.raises(PlainEDAError) as caught:
        replace(board, routing=replace(board.routing, routes=(route,)))
    assert_nonconductor(
        caught.value,
        field="routing.routes[index=0].layer",
        name="CORE",
        function="dielectric",
    )

    plane = replace(
        board,
        technology=replace(
            board.technology,
            stackups=(m.Stackup("PRIMARY", ("TOP", "CUSTOM_PLANE", "BOTTOM")),),
            layers=tuple(
                replace(layer, name="CUSTOM_PLANE", function=m.LayerFunction.PLANE)
                if layer.name == "CORE"
                else layer
                for layer in board.technology.layers
            ),
        ),
        routing=replace(board.routing, routes=(replace(route, layer="CUSTOM_PLANE"),)),
    )
    assert plane.routing.routes[0].layer == "CUSTOM_PLANE"

    top = replace(board, routing=replace(board.routing, routes=(replace(route, layer="TOP"),)))
    assert top.routing.routes[0].layer == "TOP"
    drawing = replace(
        top,
        drawing=m.BoardDrawing(
            geometry=(
                m.Drawing(
                    m.MechanicalRole.DRAWING,
                    Line(Point(D(1), D(1)), Point(D(2), D(1))),
                    "CORE",
                ),
            )
        ),
    )
    assert drawing.drawing.geometry[0].layer == "CORE"

    with pytest.raises(PlainEDAError) as unknown:
        replace(
            board,
            routing=replace(
                board.routing,
                routes=(replace(board.routing.routes[0], layer="COR"),),
            ),
        )
    assert unknown.value.diagnostic.code == "BOARD_DANGLING_LAYER_REFERENCE"


def test_named_via_endpoints_must_conduct_but_dielectric_can_be_crossed():
    board = stackup_board()
    via = replace(board.routing.vias[0], from_layer="TOP", to_layer="BOTTOM")
    assert replace(board, routing=replace(board.routing, vias=(via, *board.routing.vias[1:])))

    for field, endpoints in (
        ("from_layer", ("CORE", "BOTTOM")),
        ("to_layer", ("TOP", "CORE")),
    ):
        bad_via = replace(board.routing.vias[0], from_layer=endpoints[0], to_layer=endpoints[1])
        with pytest.raises(PlainEDAError) as caught:
            replace(board, routing=replace(board.routing, vias=(bad_via, *board.routing.vias[1:])))
        assert_nonconductor(
            caught.value,
            field=f"routing.vias[index=0].{field}",
            name="CORE",
            function="dielectric",
        )


@pytest.mark.parametrize(
    ("to_layer", "expected_code"),
    (("CORE", "BOARD_NONCONDUCTOR_LAYER"), ("COREX", "BOARD_DANGLING_LAYER_REFERENCE")),
)
def test_to_layer_is_validated_when_from_layer_is_unnamed(to_layer: str, expected_code: str):
    board = stackup_board()
    original = board.routing.vias[0]
    via = object.__new__(m.Via)
    for attribute in fields(m.Via):
        object.__setattr__(via, attribute.name, getattr(original, attribute.name))
    object.__setattr__(via, "from_layer", "")
    object.__setattr__(via, "to_layer", to_layer)

    with pytest.raises(PlainEDAError) as caught:
        replace(board, routing=replace(board.routing, vias=(via, *board.routing.vias[1:])))
    if expected_code == "BOARD_NONCONDUCTOR_LAYER":
        assert_nonconductor(
            caught.value,
            field="routing.vias[index=0].to_layer",
            name="CORE",
            function="dielectric",
        )
    else:
        assert caught.value.diagnostic.code == expected_code

    unnamed = replace(original, from_layer="", to_layer="")
    assert replace(board, routing=replace(board.routing, vias=(unnamed, *board.routing.vias[1:])))


def test_reusable_module_route_diagnostic_keeps_its_definition_owner():
    board = stackup_board()
    start, end = Point(D(0), D(0)), Point(D(1), D(0))
    valid = m.ModuleDefinition(
        EntityId("module:valid"),
        logical=m.BoardLogical((m.Net("LOCAL"),)),
        routing=m.BoardRouting(
            (m.Route("LOCAL", "TOP", D(".2"), (m.RouteSegment(Line(start, end)),)),)
        ),
    )
    invalid = replace(
        valid,
        id=EntityId("module:bad"),
        routing=m.BoardRouting(
            (m.Route("LOCAL", "CORE", D(".2"), (m.RouteSegment(Line(start, end)),)),)
        ),
    )
    for definitions in ((valid, invalid), (invalid, valid)):
        with pytest.raises(PlainEDAError) as caught:
            replace(board, module_definitions=definitions)
        assert caught.value.diagnostic.code == "BOARD_NONCONDUCTOR_LAYER"
        assert caught.value.diagnostic.location == (
            "module_definitions[id=module:bad].routing.routes[index=0].layer"
        )


def test_split_copper_sources_report_file_row_for_both_validation_entry_points(tmp_path: Path):
    board = copper_board()
    shapes = tuple(
        replace(shape, layer="BOTTOM", kind=kind)
        for shape, kind in zip(
            board.copper.shapes, (m.ShapeKind.STATIC, m.ShapeKind.DYNAMIC), strict=True
        )
    )
    technology = m.BoardTechnology(
        layers=(
            m.Layer("TOP"),
            m.Layer("BOTTOM"),
            m.Layer("MASK", function=m.LayerFunction.SOLDER_MASK),
        )
    )
    authored = replace(board, technology=technology, copper=m.BoardCopper(shapes))
    manifest = source.write_source(authored, tmp_path / "board" / "board.toml")
    copper_file = manifest.parent / "board.sources" / "copper.toml"
    copper_document = load(copper_file)
    rows = sequence(copper_document.require("shapes"))
    assert {shape.kind for shape in source.load(manifest).value.copper.shapes} == {
        m.ShapeKind.STATIC,
        m.ShapeKind.DYNAMIC,
    }

    shape_lines = [
        line_number
        for line_number, line in enumerate(copper_file.read_text(encoding="utf-8").splitlines(), 1)
        if line.strip().startswith("layer =")
    ]
    for index, function in enumerate(("solder-mask", "solder-mask")):
        changed = list(rows)
        changed[index] = table(changed[index]).with_field("layer", "MASK")
        copper_file.write_text(
            dumps(copper_document.with_field("shapes", tuple(changed))), encoding="utf-8"
        )
        expected_field = f"copper.shapes[index={index}].layer"
        with pytest.raises(PlainEDAError) as python_error:
            registry().validate(manifest, Context(EMPTY_RESOLVER))
        assert_nonconductor(
            python_error.value,
            field=expected_field,
            name="MASK",
            function=function,
        )
        assert str(copper_file.resolve()) in python_error.value.diagnostic.location
        assert (
            f"{copper_file.resolve()}:{shape_lines[index]}:"
            in python_error.value.diagnostic.location
        )

        for command in (("validate",), ("board", "validate")):
            status, cli_error = invoke([*command, str(manifest)])
            assert status != 0
            assert cli_error["error"] == "BOARD_NONCONDUCTOR_LAYER"
            assert cli_error["location"] == python_error.value.diagnostic.location

    valid_rows = [table(row).with_field("layer", "BOTTOM") for row in rows]
    copper_file.write_text(
        dumps(copper_document.with_field("shapes", tuple(valid_rows))), encoding="utf-8"
    )
    assert registry().validate(manifest, Context(EMPTY_RESOLVER))
    for command in (("validate",), ("board", "validate")):
        status, _ = invoke([*command, str(manifest)])
        assert status == 0

    misspelled = list(valid_rows)
    misspelled[0] = misspelled[0].with_field("layer", "MASKX")
    copper_file.write_text(
        dumps(copper_document.with_field("shapes", tuple(misspelled))), encoding="utf-8"
    )
    with pytest.raises(PlainEDAError) as unknown:
        registry().validate(manifest, Context(EMPTY_RESOLVER))
    assert unknown.value.diagnostic.code == "BOARD_DANGLING_LAYER_REFERENCE"


@pytest.mark.parametrize("field", ["from_layer", "to_layer"])
def test_second_via_endpoint_source_assignment(tmp_path: Path, field: str):
    board = stackup_board()
    manifest = source.write_source(board, tmp_path / "board.toml")
    routing_file = tmp_path / "board.sources" / "routing.toml"
    authored = load(routing_file)
    vias = list(sequence(authored.require("vias")))
    vias[1] = table(vias[1]).with_field(field, "CORE")
    routing_file.write_text(dumps(authored.with_field("vias", tuple(vias))), encoding="utf-8")
    assignment = f'{field} = "CORE"'
    expected_line = next(
        index
        for index, line in enumerate(routing_file.read_text().splitlines(), 1)
        if line.strip() == assignment
    )
    graph = SourceGraph()
    with pytest.raises(PlainEDAError) as caught:
        board_application.load(manifest, Context(EMPTY_RESOLVER), graph)
    assert_nonconductor(
        caught.value,
        field=f"routing.vias[index=1].{field}",
        name="CORE",
        function="dielectric",
    )
    assert caught.value.diagnostic.location.startswith(f"{routing_file.resolve()}:{expected_line}:")
    assert routing_file.resolve() in {item.path for item in graph.snapshot().inputs}


@pytest.mark.parametrize(
    "collection,kind",
    [
        ("module_definitions", m.ModuleDefinition),
        ("via_structure_definitions", m.ViaStructureDefinition),
    ],
)
@pytest.mark.parametrize("split", [False, True])
def test_nested_source_route_owner_and_assignment(tmp_path: Path, collection, kind, split):
    board = stackup_board()
    valid = kind(
        EntityId("a-valid"),
        logical=board.logical,
        routing=m.BoardRouting(routes=board.routing.routes),
    )
    sibling = replace(valid, id=EntityId("bad"))
    authored = replace(board, **{collection: (valid, sibling)})
    if split:
        manifest = source.write_source(authored, tmp_path / "board.toml")
        root = load(manifest)
        entries = sequence(root.require(collection))
        bad_entry = next(table(row) for row in entries if table(row).get("id") == "bad")
        declaring_file = tmp_path / str(bad_entry.require("file"))
        document = load(declaring_file)
        routing = table(document.require("routing"))
        routes = list(sequence(routing.require("routes")))
        routes[0] = table(routes[0]).with_field("layer", "CORE")
        document = document.with_field("routing", routing.with_field("routes", tuple(routes)))
    else:
        manifest = declaring_file = tmp_path / "board.toml"
        document = source.data(authored, semantic_routing=False)
        for name in m.SECTIONS:
            section = document.get(name)
            if section is not None:
                document = document.with_field(
                    name, table(section).with_field("schema", f"plaineda/board-{name}/1")
                )
        document = document.with_field(
            "padstacks",
            tuple(
                table(row).with_field("schema", "plaineda/footprint-padstack/1")
                for row in sequence(document.require("padstacks"))
            ),
        )
        kind_name = "module" if collection == "module_definitions" else "via-structure"
        definitions = [
            table(row).with_field("schema", f"plaineda/board-{kind_name}/1")
            for row in sequence(document.require(collection))
        ]
        bad_index = next(i for i, raw in enumerate(definitions) if table(raw).get("id") == "bad")
        definition = table(definitions[bad_index])
        routing = table(definition.require("routing"))
        routes = list(sequence(routing.require("routes")))
        routes[0] = table(routes[0]).with_field("layer", "CORE")
        definitions[bad_index] = definition.with_field(
            "routing", routing.with_field("routes", tuple(routes))
        )
        document = document.with_field(collection, tuple(definitions))
    declaring_file.write_text(dumps(document), encoding="utf-8")
    expected_line = next(
        index
        for index, line in enumerate(declaring_file.read_text().splitlines(), 1)
        if line.strip() == 'layer = "CORE"'
    )
    field = f"{collection}[id=bad].routing.routes[index=0].layer"
    with pytest.raises(PlainEDAError) as decoded:
        source.load(manifest)
    assert_nonconductor(decoded.value, field=field, name="CORE", function="dielectric")
    for command in (("validate",), ("board", "validate")):
        status, error = invoke([*command, str(manifest)])
        assert status != 0
        assert error["error"] == "BOARD_NONCONDUCTOR_LAYER"
        assert error["location"] == f"{declaring_file.resolve()}:{expected_line}: {field}"


@pytest.mark.parametrize("function", [m.LayerFunction.DIELECTRIC, m.LayerFunction.SILKSCREEN])
def test_source_route_rejects_nonconductor_function(function):
    document = source.data(stackup_board(), semantic_routing=False)
    technology = table(document.require("technology"))
    layers = tuple(
        table(raw).with_field("function", function.value)
        for raw in sequence(technology.require("layers"))
    )
    routing = table(document.require("routing"))
    routes = sequence(routing.require("routes"))
    document = document.with_field("technology", technology.with_field("layers", layers))
    document = document.with_field(
        "routing", routing.with_field("routes", (table(routes[0]).with_field("layer", "CORE"),))
    )
    with pytest.raises(PlainEDAError) as caught:
        source.from_data(document)
    assert_nonconductor(
        caught.value,
        field="routing.routes[index=0].layer",
        name="CORE",
        function=function.value,
    )


@pytest.mark.parametrize("kind", [m.ShapeKind.STATIC, m.ShapeKind.DYNAMIC])
def test_typed_copper_uses_same_conductor_rule(kind):
    board = copper_board()
    technology = m.BoardTechnology(
        layers=(
            m.Layer("MASK", function=m.LayerFunction.SOLDER_MASK),
            m.Layer("INNER", function=m.LayerFunction.SIGNAL),
            m.Layer("GROUND", function=m.LayerFunction.PLANE),
        )
    )
    shape = replace(board.copper.shapes[0], kind=kind)
    board = replace(board, technology=technology, copper=m.BoardCopper((shape,)))
    with pytest.raises(PlainEDAError) as caught:
        replace(board, copper=m.BoardCopper((replace(shape, layer="MASK"),)))
    assert_nonconductor(
        caught.value,
        field="copper.shapes[index=0].layer",
        name="MASK",
        function="solder-mask",
    )
    for name in ("TOP", "BOTTOM", "INNER", "GROUND"):
        assert replace(board, copper=m.BoardCopper((replace(shape, layer=name),)))
    with pytest.raises(PlainEDAError) as unknown:
        replace(board, copper=m.BoardCopper((replace(shape, layer="MASKX"),)))
    assert unknown.value.diagnostic.code == "BOARD_DANGLING_LAYER_REFERENCE"
