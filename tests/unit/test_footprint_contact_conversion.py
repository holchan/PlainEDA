"""Factual contact selectors retain field-scoped conversion authorization."""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import Point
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
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import convert_sources_units

POLICY = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
TARGET = Units("mm", 3)


def contacts(kind: str) -> tuple[Sources, str, str]:
    origin = Point(D(0), D(0))
    recipe = Padstack(
        EntityId("padstack:test"),
        "CONTACT",
        "THROUGH",
        Drill("CIRCLE_DRILL", D("0.1"), D("0.1"), "PLATED", origin),
        tuple(
            Pad(layer, "REGULAR", "CIRCLE", D("0.25"), D("0.25"), origin)
            for layer in ("TOP", "BOTTOM")
        ),
    )
    source = replace(
        Sources.empty(EntityId("footprint:contacts"), "Contacts", Units("mm", 4)),
        padstacks=(recipe,),
        electrical=Electrical((Net(EntityId("net:GND"), "GND"),)),
    )
    first = Point(D("0.4005"), D("0.4"))
    second = Point(D("0.8"), D("0.4"))
    if kind == "via":
        via = Via(EntityId("via:first"), None, PadstackRef(recipe.name), first, net="GND")
        other_via = replace(via, id=EntityId("via:second"), position=second)
        source = replace(source, vias=(via, other_via))
        owner, other = (via_source_reference(item, (recipe,)) for item in source.vias)
    else:
        pin = Pin(
            EntityId("pin:first"),
            None,
            "MECHANICAL",
            "",
            "",
            PadstackRef(recipe.name),
            first,
            D(0),
            False,
            PinText(1, origin, D(0), False, "CENTER"),
        )
        other_pin = replace(pin, id=EntityId("pin:second"), position=second)
        source = replace(source, pins=(pin, other_pin))
        owner, other = (pin_source_reference(item) for item in source.pins)
    return source, owner, other


@pytest.mark.parametrize("kind", ("via", "mechanical"))
def test_factual_contact_policy_converts_and_rewrites_property_reference(kind: str, tmp_path: Path):
    source, owner, _ = contacts(kind)
    source = replace(
        source,
        definitions=(Definition("TAG", "STRING", ("vias", "pins"), False, "", None, None),),
        assignments=(Assignment(owner, "TAG", "keep"),),
    )
    converted = convert_sources_units(source, TARGET, policies={(owner, "position.x"): POLICY})
    result = converted.sources
    placed = result.vias if kind == "via" else result.pins
    assert tuple(item.position for item in placed) == (
        Point(D("0.4"), D("0.4")),
        Point(D("0.8"), D("0.4")),
    )
    new_owner = (
        via_source_reference(result.vias[0], result.padstacks)
        if kind == "via"
        else pin_source_reference(result.pins[0])
    )
    assert result.assignments == (Assignment(new_owner, "TAG", "keep"),)
    changed = [row for row in converted.report if row.quantized]
    assert len(changed) == 1
    assert (changed[0].owner, changed[0].field) == (owner, "position.x")
    assert changed[0].quantization_evidence == POLICY.evidence
    assert source.units == Units("mm", 4)
    assert (source.vias or source.pins)[0].position.x == D("0.4005")
    package = result.write(tmp_path / "converted", tmp_path / "state")
    reopened = Sources.resolved(package)
    assert reopened.assignments == result.assignments
    assert tuple(item.position for item in (reopened.vias or reopened.pins)) == tuple(
        item.position for item in placed
    )
    rewritten = reopened.write(tmp_path / "rewritten", tmp_path / "state")
    assert rewritten.semantic_state == package.semantic_state


@pytest.mark.parametrize("kind", ("via", "mechanical"))
@pytest.mark.parametrize("wrong_scope", ("owner", "field"))
def test_factual_contact_policy_cannot_authorize_another_owner_or_field(
    kind: str,
    wrong_scope: str,
):
    source, owner, other = contacts(kind)
    key = (other, "position.x") if wrong_scope == "owner" else (owner, "position.y")
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(source, TARGET, policies={key: POLICY})
    assert caught.value.diagnostic.code == "UNCHARACTERIZED_QUANTIZATION"
    assert caught.value.diagnostic.location == owner + ".position.x"


@pytest.mark.parametrize("kind", ("via", "mechanical"))
def test_stale_factual_contact_policy_is_refused_even_with_a_default(kind: str):
    source, owner, _ = contacts(kind)
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(
            source,
            TARGET,
            policies={(owner, "position.z"): POLICY},
            default_quantization=POLICY,
        )
    assert caught.value.diagnostic.code == "UNUSED_QUANTIZATION_POLICY"
    assert caught.value.diagnostic.location == owner + ".position.z"
