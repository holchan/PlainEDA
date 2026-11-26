"""Independent dimensional oracles for Board-owned and nested physical facts."""

from dataclasses import replace
from decimal import Decimal as D
from decimal import Inexact, Rounded, localcontext
from fractions import Fraction
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.unit_conversion import ConvertedBoard, convert_board_units
from plaineda.core.constraints import ConstraintRule as Rule
from plaineda.core.constraints import CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.source_graph import Ref
from plaineda.core.values import EntityId, Units
from plaineda.footprint.sources import Sources
from tests.fixtures.board_component import component_sources
from tests.fixtures.board_vias import via_board

MM = {
    "mm": Fraction(1),
    "mil": Fraction(127, 5000),
    "in": Fraction(127, 5),
    "um": Fraction(1, 1000),
}


def emitted(value: D, before: Units, after: Units) -> Fraction:
    quantum = Fraction(1, 10**after.accuracy)
    ticks = Fraction(value) * MM[before.name] / MM[after.name] / quantum
    floor, remainder = divmod(ticks.numerator, ticks.denominator)
    rounded = floor + (
        2 * remainder > ticks.denominator or (2 * remainder == ticks.denominator and floor % 2 == 1)
    )
    return rounded * quantum


def assert_report(result: ConvertedBoard) -> None:
    assert result.report
    keys = [(row.owner, row.field) for row in result.report]
    assert len(keys) == len(set(keys))
    for row in result.report:
        assert Fraction(row.emitted) == emitted(row.observed, row.observed_units, row.emitted_units)
        loss = abs(
            Fraction(row.observed) * MM[row.observed_units.name]
            - Fraction(row.emitted) * MM[row.emitted_units.name]
        )
        assert Fraction(row.difference_mm) == loss
        assert row.quantized == bool(loss)
        assert row.count == 1
        assert row.quantization_rounding == ("ROUND_HALF_EVEN" if loss else None)
        assert bool(row.quantization_evidence) == bool(loss)
    document = result.report_document(result.report[0].observed_units, result.board.units)
    assert document.require("converted_fields") == len(result.report)
    assert document.require("quantized_fields") == sum(row.quantized for row in result.report)


def dimensional_board() -> m.Board:
    board = via_board()
    route = board.routing.routes[0]
    via = board.routing.vias[0]
    locator = m.ViaLocator(via.at, via.padstack, via.from_layer, via.to_layer)
    distance = m.Property("DISTANCE", D("1.115"))
    scalar = m.Property("RATIO", D("1.115"))
    values = m.ConstraintValues(
        minimum_width=D("0.2055"),
        maximum_width=D("0.4055"),
        minimum_spacing=D("0.3055"),
        minimum_line_to_pad=D("0.5055"),
        maximum_length=D("30.2055"),
        minimum_length=D("1.2055"),
        maximum_delay=D("9.75"),
        relative_delay=D("-3.25"),
        impedance=D("50"),
    )
    return replace(
        board,
        design=m.BoardDesign(Point(D("-10.2055"), D("20.1255"))),
        technology=replace(
            board.technology,
            layers=(
                m.Layer(
                    "TOP",
                    width=D("0.2055"),
                    thickness=D("0.0355"),
                    spacing=D("0.3055"),
                    conductivity=D("5"),
                    etch_factor=D("1.25"),
                ),
                m.Layer("BOTTOM"),
            ),
            dynamic_fillet=m.DynamicFilletPolicy(radius=D("0.2055"), minimum_angle=D("37.5")),
            custom_smooth=m.SmoothSettings(radius=D("0.3055"), minimum_angle=D("45")),
            shape_static=m.ShapePolicy(
                clearance=D("0.2055"),
                thermal_gap=D("0.3055"),
                thermal_spokes=4,
                remove_islands=True,
            ),
            shape_dynamic=m.ShapePolicy(thermal_width=D("0.2055"), hatch_pitch=D("1.2055")),
        ),
        constraints=m.BoardConstraints(
            sets=(
                m.ConstraintSet(
                    name="RULE",
                    family=m.ConstraintFamily.PHYSICAL,
                    minimum_width=values.minimum_width,
                ),
            ),
            overrides=(
                m.ConstraintOverride(m.Target(net="SIG_A"), values, m.ConstraintFamily.PHYSICAL),
            ),
            design_values=(m.ConstraintDesignValue(m.ConstraintFamily.PHYSICAL, values),),
            regions=(
                m.Region(
                    "AREA",
                    shapes=(
                        m.RegionShape(
                            "CONSTRAINT REGION/OUTER_LAYERS",
                            Circle(Point(D("25.2055"), D("20.1255")), D("2.2055")),
                        ),
                    ),
                ),
            ),
            csets=(
                CSet(
                    "LAYER",
                    "physical",
                    (Rule("width_min", D("0.2055")),),
                    (CSetLayerGroup(("TOP",), (Rule("width_max", D("0.4055")),)),),
                ),
            ),
        ),
        routing=replace(
            board.routing,
            routes=(replace(route, start_via=locator),),
            vias=(replace(via, properties=(distance, scalar)), *board.routing.vias[1:]),
            via_arrays=(
                m.ViaArray("BANK", via.net, (locator,), Point(D("1.2055"), D("2.2055")), 1, 1),
            ),
        ),
        manufacturing=m.BoardManufacturing(
            backdrill=m.Backdrill(
                overrides=(m.BackdrillOverride(via=locator, maximum_stub=D("0.2055")),)
            ),
        ),
        properties=m.BoardProperties(
            definitions=(
                m.PropertyDefinition(
                    "DISTANCE", "REAL", ("design", "vias"), units="mil", minimum=D("1.115")
                ),
                m.PropertyDefinition("RATIO", "REAL", ("design", "vias")),
            ),
            values=(distance, scalar),
            groups=(m.GenericGroup("LOCATORS", (), vias=(locator,)),),
        ),
    )


@pytest.mark.parametrize(
    "target", [Units("mil", 3), Units("mm", 3), Units("in", 4), Units("um", 2)]
)
def test_dimensional_owners_reports_and_relocated_fixed_points(
    target: Units, tmp_path: Path
) -> None:
    authored = dimensional_board()
    before = source.data(authored)
    converted = convert_board_units(authored, target)
    assert_report(converted)
    result = converted.board
    for owner in (
        "constraints.design_values",
        f"constraints.overrides[{m.ConstraintFamily.PHYSICAL}:{m.Target(net='SIG_A')}]",
    ):
        rows = [row for row in converted.report if row.owner == owner]
        assert {row.field for row in rows} == {
            "values." + field
            for field in (
                "minimum_width",
                "maximum_width",
                "minimum_spacing",
                "minimum_line_to_pad",
                "maximum_length",
                "minimum_length",
            )
        }
    assert source.data(authored) == before
    assert result.constraints.overrides[0].values.maximum_delay == D("9.75")
    assert result.constraints.design_values[0].values.relative_delay == D("-3.25")
    assert result.constraints.design_values[0].values.impedance == D("50")
    assert result.technology.layers[0].conductivity == D("5")
    assert result.technology.layers[0].etch_factor == D("1.25")
    assert result.technology.dynamic_fillet is not None
    assert result.technology.dynamic_fillet.minimum_angle == D("37.5")
    assert result.technology.custom_smooth is not None
    assert result.technology.custom_smooth.minimum_angle == D("45")
    assert result.technology.shape_static is not None
    assert result.technology.shape_static.thermal_spokes == 4
    assert result.technology.shape_static.remove_islands is True
    assert result.properties.values[1].value == D("1.115")
    value = result.properties.values[0].value
    assert isinstance(value, D)
    assert Fraction(value) == emitted(D("1.115"), Units("mil", 4), target)
    locator = result.routing.routes[0].start_via
    assert locator is not None
    assert locator.at == result.routing.vias[0].at
    assert locator == result.routing.via_arrays[0].members[0]
    assert locator == result.properties.groups[0].vias[0]
    assert result.manufacturing.backdrill is not None
    assert locator == result.manufacturing.backdrill.overrides[0].via
    first = source.write_source(result, tmp_path / "first" / "board.toml")
    reopened = source.load(first).value
    second = source.write_source(reopened, tmp_path / "relocated" / "different.toml")
    assert source.data(source.load(second).value) == source.data(reopened) == source.data(result)
    returned = convert_board_units(reopened, authored.units)
    assert_report(returned)
    assert any(row.quantized for row in converted.report)
    if target.name == authored.units.name:
        assert not any(row.quantized for row in returned.report)
    else:
        assert any(row.quantized for row in returned.report)


def test_decimal_context_isolation() -> None:
    authored = dimensional_board()
    target = Units("mil", 3)
    expected = convert_board_units(authored, target)
    with localcontext() as context:
        context.prec = 6
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        context.clear_flags()
        actual = convert_board_units(authored, target)
        assert context.prec == 6
        assert context.traps[Inexact] and context.traps[Rounded]
        assert not any(context.flags.values())
    assert actual == expected


@pytest.mark.parametrize("kind", ["module", "via_structure"])
def test_nested_physical_owners_have_prefixed_reports(kind: str, tmp_path: Path) -> None:
    physical = dimensional_board()
    if kind == "module":
        authored = replace(
            physical,
            module_definitions=(
                m.ModuleDefinition(
                    EntityId("module:physical"),
                    logical=physical.logical,
                    routing=physical.routing,
                    copper=physical.copper,
                    drawing=physical.drawing,
                ),
            ),
        )
        prefix = "module_definitions[id=module:physical]."
    else:
        authored = replace(
            physical,
            via_structure_definitions=(
                m.ViaStructureDefinition(
                    EntityId("via-structure:physical"),
                    logical=physical.logical,
                    routing=physical.routing,
                    copper=physical.copper,
                    drawing=physical.drawing,
                ),
            ),
        )
        prefix = "via_structure_definitions[id=via-structure:physical]."
    target = Units("mil", 3)
    direct = convert_board_units(physical, target)
    result = convert_board_units(authored, target)
    assert_report(result)
    assert tuple(row for row in result.report if not row.owner.startswith(prefix)) == direct.report
    assert tuple(
        replace(row, owner=row.owner.removeprefix(prefix))
        for row in result.report
        if row.owner.startswith(prefix)
    ) == tuple(
        row
        for row in direct.report
        if row.owner.startswith(("logical.", "routing.", "copper.", "drawing."))
    )
    saved = source.write_source(result.board, tmp_path / "nested" / "board.toml")
    assert source.data(source.load(saved).value) == source.data(result.board)


@pytest.mark.parametrize("owner", ["board", "module", "via_structure"])
@pytest.mark.parametrize("target", [Units("mil", 3), Units("mm", 3)])
@pytest.mark.parametrize("source_only", [False, True])
def test_unclassified_route_tabs_refuse(owner: str, target: Units, source_only: bool) -> None:
    routing = m.BoardRouting(
        routes=(
            m.Route(
                "SIG",
                "TOP",
                D("0.2"),
                (
                    m.RouteSegment(
                        Line(Point(D(10), D(20)), Point(D(30), D(20))),
                        route_tab=m.RouteTab("Type=PF2", "clip-A"),
                    ),
                ),
            ),
        )
    )
    logical = m.BoardLogical(nets=(m.Net("SIG"),))
    board = m.Board(EntityId("board:tabs"), "Tabs", Units("mm", 4))
    if owner == "board":
        board = replace(board, routing=routing, logical=logical)
    elif owner == "module":
        board = replace(
            board,
            module_definitions=(
                m.ModuleDefinition(EntityId("module:tabs"), logical=logical, routing=routing),
            ),
        )
    else:
        board = replace(
            board,
            via_structure_definitions=(
                m.ViaStructureDefinition(
                    EntityId("via-structure:tabs"), logical=logical, routing=routing
                ),
            ),
        )
    before = source.data(board)
    assert convert_board_units(board, board.units) == ConvertedBoard(board, ())
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(board, target, source_only=source_only)
    assert caught.value.diagnostic.code == "UNCLASSIFIED_DIMENSIONAL_FIELD"
    assert caught.value.diagnostic.location.endswith("segments[0].route_tab")
    assert source.data(board) == before


def test_mixed_embedded_units_nested_properties_and_shared_ref_refusal(tmp_path: Path) -> None:
    definitions: list[m.FootprintDefinition] = []
    for name, units in (("METRIC", Units("mm", 4)), ("IMPERIAL", Units("mil", 3))):
        base = component_sources()
        design = base.design.with_field("units", units.name).with_field("accuracy", units.accuracy)
        contents = replace(
            base,
            id=EntityId(name),
            name=name,
            design=design,
            artworks=tuple(replace(art, units=units) for art in component_sources().artworks),
        )
        footprint = contents.write(tmp_path / name, tmp_path / (name + "-state"))
        definitions.append(m.FootprintDefinition(footprint.id, footprint))
    distance = m.Property("DISTANCE", D("1.115"))
    logical = m.BoardLogical(nets=(m.Net("LOCAL", properties=(distance,)),))
    authored = m.Board(
        EntityId("board:mixed"),
        "Mixed",
        Units("mm", 4),
        footprints=tuple(definitions),
        properties=m.BoardProperties(
            definitions=(m.PropertyDefinition("DISTANCE", "REAL", ("nets",), units="mil"),)
        ),
        module_definitions=(
            m.ModuleDefinition(
                EntityId("module:mixed"),
                logical=logical,
                components=(m.Component("R1", "METRIC", Point(D(10), D(20))),),
            ),
        ),
        via_structure_definitions=(
            m.ViaStructureDefinition(EntityId("via-structure:mixed"), logical=logical),
        ),
    )
    before = source.data(authored)
    target = Units("um", 2)
    converted = convert_board_units(authored, target)
    assert_report(converted)
    for old, new in zip(authored.footprints, converted.board.footprints, strict=True):
        assert new.footprint.units == target
        for old_pin, new_pin in zip(
            Sources.resolved(old.footprint).pins, Sources.resolved(new.footprint).pins, strict=True
        ):
            assert Fraction(new_pin.position.x) == emitted(
                old_pin.position.x, old.footprint.units, target
            )
    for definition in (
        *converted.board.module_definitions,
        *converted.board.via_structure_definitions,
    ):
        prop = definition.logical.nets[0].properties[0].value
        assert isinstance(prop, D)
        assert Fraction(prop) == emitted(D("1.115"), Units("mil", 4), target)
    assert source.data(authored) == before
    saved = source.write_source(converted.board, tmp_path / "owned" / "board.toml")
    reopened = source.load(saved).value
    relocated = source.write_source(reopened, tmp_path / "relocated" / "board.toml")
    assert source.data(source.load(relocated).value) == source.data(reopened)
    shared = replace(
        authored,
        footprints=(replace(definitions[0], relationship=Ref("external.toml")), definitions[1]),
    )
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(shared, target, source_only=True)
    assert caught.value.diagnostic.code == "BOARD_SHARED_FOOTPRINT_UNIT_CONVERSION"
