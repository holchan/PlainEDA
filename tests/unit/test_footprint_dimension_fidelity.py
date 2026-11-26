"""Resolved dimensions preserve independent facts and natural owner references."""

from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction
from pathlib import Path
from shutil import rmtree

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.constraints import Definition as ConstraintDefinition
from plaineda.footprint.contacts import (
    Drill,
    Pad,
    Padstack,
    PadstackRef,
    Pin,
    PinText,
    Via,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.package import read
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text, TextReference
from plaineda.footprint.unit_conversion import ConvertedFootprint, convert_sources_units

POLICY = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
MM = {
    "mm": Fraction(1),
    "um": Fraction(1, 1000),
    "mil": Fraction(127, 5000),
    "in": Fraction(127, 5),
}
ORIGIN = Point(D(0), D(0))


def owner_source(kind: str) -> Sources:
    recipe = Padstack(
        EntityId("recipe"),
        "LAND",
        "THROUGH",
        Drill("CIRCLE_DRILL", D("0.254"), D("0.254"), "PLATED", ORIGIN),
        tuple(
            Pad(layer, "REGULAR", "CIRCLE", D("0.508"), D("0.508"), ORIGIN)
            for layer in ("TOP", "BOTTOM")
        ),
    )
    source = replace(
        Sources.empty(EntityId("dimensions"), "Dimensions", Units("mm", 4)),
        padstacks=(recipe,),
    )
    position = Point(D("2.5405"), D("5.08"))
    if kind == "via":
        source = replace(source, vias=(Via(EntityId("via"), None, PadstackRef("LAND"), position),))
    elif kind == "text":
        block = TextBlock(EntityId("block"), 0, D(1), D(1), D(0), D(0), D(0))
        source = replace(
            source,
            text_blocks=(block,),
            texts=(
                Text(
                    EntityId("text"),
                    0,
                    "01",
                    position,
                    D(0),
                    False,
                    "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                    block.id,
                ),
            ),
        )
    else:
        pin = Pin(
            EntityId("pin"),
            None,
            "NUMBERED" if kind == "numbered" else "MECHANICAL",
            "01" if kind == "numbered" else "",
            "",
            PadstackRef("LAND"),
            position,
            D(0),
            False,
            PinText(1, ORIGIN, D(0), False, "CENTER"),
        )
        source = replace(source, pins=(pin,))
    owner = selector(source, kind)
    constraint = ConstraintDefinition(EntityId("local"), "Physical", "LOCAL")
    return replace(
        source,
        definitions=(
            Definition(
                "CLEARANCE", "DESIGN_UNITS", ("pins", "vias", "texts"), False, "", D(0), D("25.4")
            ),
            Definition("LITERAL", "REAL", ("designs",), False, "custom", None, None),
        ),
        assignments=(
            Assignment(owner, "clearance", D("0.254")),
            Assignment("design", "LITERAL", D("2.5405")),
        ),
        constraints=Constraints(
            (constraint,),
            (
                ConstraintAssignment(owner, constraint.id),
                ConstraintAssignment("design", constraint.id),
            ),
        ),
    )


def selector(source: Sources, kind: str) -> str:
    if kind == "via":
        return via_source_reference(source.vias[0], source.padstacks)
    if kind == "text":
        return TextReference.for_text(
            source.texts[0], {b.id: b.index + 1 for b in source.text_blocks}
        ).key
    return pin_source_reference(source.pins[0])


def assert_report(converted: ConvertedFootprint) -> None:
    for row in converted.report:
        difference = abs(
            Fraction(row.observed) * MM[row.observed_units.name]
            - Fraction(row.emitted) * MM[row.emitted_units.name]
        )
        assert Fraction(row.difference_mm) == difference
        assert row.count == 1
        assert row.quantized == bool(difference)
        assert row.quantization_evidence == (POLICY.evidence if difference else None)


def relocated(source: Sources, root: Path) -> Sources:
    package = source.write(root / "first", root / "state")
    original = {p.relative_to(package.root): p.read_bytes() for p in package.root.rglob("*.toml")}
    for path, data in original.items():
        destination = root / "relocated" / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    rmtree(package.root)
    restored = Sources.resolved(read(root / "relocated"))
    rewritten = restored.write(root / "rewritten", root / "state")
    assert {
        p.relative_to(rewritten.root): p.read_bytes() for p in rewritten.root.rglob("*.toml")
    } == original
    return restored


@pytest.mark.parametrize("kind", ("mechanical", "via", "text", "numbered"))
@pytest.mark.parametrize("target", (Units("um", 4), Units("mm", 3)))
def test_resolved_owner_selectors_survive_conversion(kind: str, target: Units, tmp_path: Path):
    source = owner_source(kind)
    source = Sources.resolved(source.write(tmp_path / "input", tmp_path / "input-state"))
    before = source.documents()
    with localcontext() as context:
        context.prec = 6
        context.clear_flags()
        converted = convert_sources_units(source, target, default_quantization=POLICY)
        assert not any(context.flags.values())
    result = converted.sources
    placed = (result.vias or result.pins or result.texts)[0]
    assert placed.position.x == (D("2540.5") if target.name == "um" else D("2.540"))
    assert placed.position.y == (D("5080") if target.name == "um" else D("5.08"))
    assert sum(row.quantized for row in converted.report) == (target.name == "mm")
    assert next(a for a in result.assignments if a.property.casefold() == "clearance").value == (
        D(254) if target.name == "um" else D("0.254")
    )
    expected = selector(result, kind)
    assert {a.target for a in result.constraints.assignments} == {"design", expected}
    assert (
        next(a for a in result.assignments if a.property.casefold() == "clearance").target
        == expected
    )
    assert next(a for a in result.assignments if a.property == "LITERAL").value == D("2.5405")
    assert source.documents() == before
    assert_report(converted)
    restored = relocated(result, tmp_path / "roundtrip")
    assert {a.target for a in restored.constraints.assignments} == {
        "design",
        selector(restored, kind),
    }
    assert convert_sources_units(restored, target).report == ()


def test_contact_collision_remains_an_explicit_refusal():
    source = owner_source("mechanical")
    first = source.pins[0]
    source = replace(
        source,
        pins=(first, replace(first, id=EntityId("other"), position=Point(D("2.5404"), D("5.08")))),
    )
    before = source.documents()
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(source, Units("mm", 3), default_quantization=POLICY)
    assert caught.value.diagnostic.code == "CONTACT_REFERENCE_COLLISION"
    assert source.documents() == before


@pytest.mark.parametrize("master", (False, True))
def test_dictionary_units_and_repeated_void_owners_are_independent(master: bool, tmp_path: Path):
    layer = "ETCH/TOP"
    properties = Table((("length", D("0.0254")), ("literal", D("1.234567"))))
    left = Entity(
        None, Kind.SHAPE, layer, Circle(ORIGIN, D("2.54")), filled=True, properties=properties
    )
    right = replace(left)
    hole = Entity(
        None, Kind.VOID, layer, Circle(ORIGIN, D("0.254")), owner=left, properties=properties
    )
    artwork = Artwork(
        layer, Units("mm", 4), (left, right, hole, replace(hole), replace(hole, owner=right)), layer
    )
    source = replace(
        Sources.empty(EntityId("independent"), "Independent", Units("mm", 4)),
        artworks=() if master else (artwork,),
        masters=(PadMaster("FLASH", "FLASH", artwork),) if master else (),
        definitions=(
            Definition("LENGTH", "DISTANCE", ("shapes",), False, "in", D(0), D(1)),
            Definition("LITERAL", "REAL", ("shapes",), False, "", None, None),
        ),
    )
    source = Sources.resolved(source.write(tmp_path / "input", tmp_path / "input-state"))
    before = source.documents()
    converted = convert_sources_units(source, Units("um", 4))
    result = converted.sources
    drawing = result.masters[0].artwork if master else result.artworks[0]
    roots = [entity for entity in drawing.entities if entity.owner is None]
    assert len(roots) == 2
    assert sorted(sum(e.owner is root for e in drawing.entities) for root in roots) == [1, 2]
    assert all(e.properties.require("length") == D("645.16") for e in drawing.entities)
    assert all(e.properties.require("literal") == D("1.234567") for e in drawing.entities)
    assert all(e.geometry.radius == D(2540) for e in roots)
    assert source.documents() == before
    assert_report(converted)
    relocated(result, tmp_path / "roundtrip")


def test_quantization_refusal_and_unused_policy_do_not_mutate_sources():
    source = owner_source("mechanical")
    before = source.documents()
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(source, Units("mm", 3))
    assert caught.value.diagnostic.code == "UNCHARACTERIZED_QUANTIZATION"
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(
            source,
            Units("mm", 3),
            policies={("design", "extents.unknown"): POLICY},
            default_quantization=POLICY,
        )
    assert caught.value.diagnostic.code == "UNUSED_QUANTIZATION_POLICY"
    assert source.documents() == before


@pytest.mark.parametrize("data_type", ("DISTANCE", "ALTITUDE", "LAYER_THICKNESS", "DESIGN_UNITS"))
def test_property_quantization_uses_dictionary_units_and_exact_field_policy(data_type: str):
    source = replace(
        Sources.empty(EntityId("dictionary"), "Dictionary", Units("mm", 4)),
        definitions=(Definition("GAP", data_type, ("designs",), False, "in", None, None),),
        assignments=(Assignment("design", "gap", D("0.0254")),),
    )
    address = ("property[name=GAP]", "assignments[target=design].value")
    target = Units("mm", 3)
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(source, target)
    assert caught.value.diagnostic.code == "UNCHARACTERIZED_QUANTIZATION"
    converted = convert_sources_units(source, target, policies={address: POLICY})
    row = next(item for item in converted.report if item.owner == address[0])
    expected_units = Units("mm", 4) if data_type == "DESIGN_UNITS" else Units("in", 4)
    assert row.observed_units == expected_units
    assert row.emitted == (D("0.025") if data_type == "DESIGN_UNITS" else D("0.645"))
    assert converted.sources.assignments[0].value == row.emitted
    assert_report(converted)
    assert source.assignments[0].value == D("0.0254")
    assert source.definitions[0].units == "in"


def test_unknown_dimensional_property_units_refuse_without_guessing():
    source = replace(
        Sources.empty(EntityId("dictionary"), "Dictionary", Units("mm", 4)),
        definitions=(Definition("GAP", "DISTANCE", ("designs",), False, "unknown", None, None),),
        assignments=(Assignment("design", "GAP", D(1)),),
    )
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(source, Units("um", 4), default_quantization=POLICY)
    assert caught.value.diagnostic.code == "UNKNOWN_PROPERTY_UNIT"
