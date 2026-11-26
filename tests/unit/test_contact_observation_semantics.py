"""Primitive figure controls and aperture references own independent native facts."""

import sys
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, loads
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Padstack, PadstackRef, Via
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import contact_reader
from plaineda.native.allegro.contacts import pad_context, plan, related, verify_recipes
from plaineda.native.allegro.observation import Fields, read

UNITS = Units("mm", 4)
ARTIFACT = EntityId("footprint:primitive-apertures")
VARIANTS = (
    ("ROUNDED_RECTANGLE", {"radius": D(".2"), "corners": "UR-LL"}, D(3), D(2)),
    ("CHAMFERED_RECTANGLE", {"radius": D(".2"), "corners": "UL-LR"}, D(3), D(2)),
    ("DONUT", {"inside": D(".4")}, D(2), D(2)),
    ("N_SIDED_POLY", {"sides": 8}, D(2), D(2)),
    ("RECTANGLE", {}, D(2), D(2)),
    ("RECTANGLE", {}, D(3), D(2)),
    ("CIRCLE", {}, D(2), D(2)),
)


def primitive_observation(shape, controls, width, height, flash="TR_PRIMITIVE"):
    observed = read(ROOT / "tests/fixtures/native/contacts.sexp")
    objects = []
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        layer = str(fields.get("layer"))
        if (
            fields.get("objType") == "pad"
            and fields.get("type") == "THERMAL"
            and fields.get("figureName") != "NULL"
            and (layer.startswith("ETCH/") or layer == "internal")
        ):
            fields.update(
                figureName=shape,
                flash=flash,
                offset=(D(".15"), D("-.25")),
                bBox=((-width / 2, -height / 2), (width / 2, height / 2)),
            )
            fields.update(controls)
            item = replace(item, attributes=Fields(tuple(sorted(fields.items()))))
        objects.append(item)
    return replace(observed, objects=tuple(objects))


@pytest.mark.parametrize("shape,controls,width,height", VARIANTS)
@pytest.mark.parametrize("flash", ("TR_PRIMITIVE", ""))
def test_primitive_controls_preserve_independent_apertures(shape, controls, width, height, flash):
    observed = primitive_observation(shape, controls, width, height, flash)
    decoded = contact_reader.read(observed, UNITS, ARTIFACT)
    assert [len(recipe.pads) for recipe in decoded.padstacks] == [6, 5, 2, 13]
    assert not decoded.aliases
    for recipe in decoded.padstacks:
        restored = Padstack.read(loads(dumps(recipe.document())))
        assert restored.document() == recipe.document()
        for pad in recipe.pads:
            if pad.category == "THERMAL":
                assert (pad.width, pad.height) == (width, height)
                assert pad.offset == Point(D(".15"), D("-.25"))
                assert pad.flash == (flash or None)
    lines = plan(decoded.padstacks, (), UNITS, pad_context(observed))
    thermal_lines = [line for line in lines if "?type 'THERMAL" in line]
    assert thermal_lines
    for line in thermal_lines:
        assert ('?flash "TR_PRIMITIVE"' in line) == bool(flash)
        assert "?offset (list 0.15 -0.25)" in line
        for field in controls:
            assert f"?{field} " in line
        if shape == "RECTANGLE" and width == height:
            assert "?figure 'ROUNDED_RECTANGLE" in line
            assert "?radius 0.0 ?corners nil" in line
    verify_recipes(decoded.padstacks, UNITS, observed)


@pytest.mark.parametrize("shape,controls,width,height", VARIANTS)
def test_primitive_apertures_have_relocated_source_and_shared_via_fixed_points(
    shape, controls, width, height, tmp_path
):
    observed = primitive_observation(shape, controls, width, height)
    decoded = contact_reader.read(observed, UNITS, ARTIFACT)
    original = decoded.padstacks[0]
    thermal = next(pad for pad in original.pads if pad.category == "THERMAL")
    recipe = replace(
        original,
        pads=(
            *(pad for pad in original.pads if pad.selector in {"TOP", "BOTTOM"}),
            replace(thermal, selector="TOP"),
        ),
    )
    authored = replace(
        Sources.empty(ARTIFACT, "Primitive apertures", UNITS),
        padstacks=(recipe,),
        vias=tuple(
            Via(
                EntityId(f"via:{index}"),
                index,
                PadstackRef(recipe.name),
                Point(D(index * 4), D(index)),
                D(rotation),
            )
            for index, rotation in enumerate((37, 270))
        ),
    )
    first = authored.write(tmp_path / "first", tmp_path / "state1")
    restored = Sources.resolved(first)
    second = restored.write(tmp_path / "relocated", tmp_path / "state2")
    relocated = Sources.resolved(second)
    assert first.semantic_digest == second.semantic_digest
    assert restored.padstacks == relocated.padstacks
    assert [via.document() for via in restored.vias] == [via.document() for via in relocated.vias]
    assert len(relocated.padstacks) == 1
    assert {via.padstack.value for via in relocated.vias} == {recipe.name}
    assert sorted(via.rotation for via in relocated.vias) == [D(37), D(270)]
    assert all(path.suffix == ".toml" for path, _ in second.inputs)
    assert any('?flash "TR_PRIMITIVE"' in line for line in plan(relocated.padstacks, (), UNITS))


@pytest.mark.parametrize("field,value", (("flash", "OTHER"), ("offset", (D(0), D(0)))))
def test_conflicting_effective_primitive_views_refuse(field, value):
    observed = primitive_observation(*VARIANTS[0])
    decoded = contact_reader.read(observed, UNITS, ARTIFACT)
    stack = related(observed.object(observed.root).attributes.get("padstacks"), observed)[0]
    target = next(
        item
        for item in related(stack.attributes.get("pads"), observed)
        if dict(item.attributes.entries).get("figureName") == "ROUNDED_RECTANGLE"
    )
    changed = replace(
        observed,
        objects=tuple(
            replace(
                item,
                attributes=Fields(
                    tuple(sorted((dict(item.attributes.entries) | {field: value}).items()))
                ),
            )
            if item == target
            else item
            for item in observed.objects
        ),
    )
    with pytest.raises(PlainEDAError, match="Pad views disagree"):
        contact_reader.read(changed, UNITS, ARTIFACT)
    with pytest.raises(PlainEDAError) as caught:
        verify_recipes(decoded.padstacks, UNITS, changed)
    assert caught.value.diagnostic.code == "NATIVE_CONTACT_MISMATCH"


def test_primitive_recipe_identity_and_usages_are_not_effective_geometry():
    observed = primitive_observation(*VARIANTS[4])
    decoded = contact_reader.read(observed, UNITS, ARTIFACT)
    recipe = decoded.padstacks[0]
    square = replace(
        recipe,
        pads=tuple(
            replace(pad, shape="SQUARE") if pad.category == "THERMAL" else pad
            for pad in recipe.pads
        ),
    )
    with pytest.raises(PlainEDAError):
        verify_recipes((square, *decoded.padstacks[1:]), UNITS, observed)
    stack = related(observed.object(observed.root).attributes.get("padstacks"), observed)[0]
    for native, canonical in (("Through_pin", "THROUGH_PIN"), ("Through_via", "THROUGH_VIA")):
        changed = replace(
            observed,
            objects=tuple(
                replace(
                    item,
                    attributes=Fields(
                        tuple(sorted((dict(item.attributes.entries) | {"usage": native}).items()))
                    ),
                )
                if item == stack
                else item
                for item in observed.objects
            ),
        )
        actual = contact_reader.read(changed, UNITS, ARTIFACT)
        assert actual.padstacks[0].pads == recipe.pads
        assert actual.padstacks[0].id == recipe.id
        assert actual.padstacks[0].usage == canonical
        with pytest.raises(PlainEDAError):
            verify_recipes(decoded.padstacks, UNITS, changed)


def test_begin_end_context_retains_sparse_defaults_offsets_and_independent_antipads():
    observed = primitive_observation(*VARIANTS[0])
    original = contact_reader.read(observed, UNITS, ARTIFACT)

    def rename(value):
        if isinstance(value, tuple):
            return tuple(rename(child) for child in value)
        if isinstance(value, str):
            return {
                "TOP": "BEGIN",
                "BOTTOM": "END",
                "ETCH/TOP": "ETCH/BEGIN",
                "ETCH/BOTTOM": "ETCH/END",
            }.get(value, value)
        return value

    changed = replace(
        observed,
        objects=tuple(
            replace(
                item,
                attributes=Fields(
                    tuple((key, rename(value)) for key, value in item.attributes.entries)
                ),
            )
            for item in observed.objects
        ),
        inventory=tuple((key, rename(value)) for key, value in observed.inventory),
    )
    decoded = contact_reader.read(changed, UNITS, ARTIFACT)
    assert pad_context(changed).conductors == ("BEGIN", "L2_SIG", "L3_GND", "END")
    for before, after in zip(original.padstacks, decoded.padstacks, strict=True):
        assert before.id == after.id
        assert len(before.pads) == len(after.pads)
        assert tuple(pad for pad in before.pads if pad.category == "ANTIPAD") == tuple(
            pad for pad in after.pads if pad.category == "ANTIPAD"
        )
        assert Padstack.read(loads(dumps(after.document()))).document() == after.document()
    assert any(
        '?flash "TR_PRIMITIVE"' in line
        for line in plan(decoded.padstacks, (), UNITS, pad_context(changed))
    )
