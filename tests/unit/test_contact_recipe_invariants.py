"""Contact codecs preserve independent dimensions, owners and exact arithmetic."""

from dataclasses import FrozenInstanceError, replace
from decimal import ROUND_DOWN, ROUND_UP, Decimal, Inexact, Rounded, localcontext

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, loads, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import (
    SINGLE_USAGES,
    THROUGH_USAGES,
    PadContext,
    Padstack,
    PadstackRef,
    Via,
    pad_slots,
)
from plaineda.footprint.package import blank
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.contacts import plan
from tests.fixtures.pad_masters import sources as master_sources

D = Decimal
ZERO = Point(D(0), D(0))


def recipe(drill, pads=(), usage="THROUGH"):
    return table(
        freeze(
            {
                "schema": "plaineda/footprint-padstack/1",
                "name": "Contact",
                "usage": usage,
                "drill": drill,
                "pads": list(pads),
            }
        )
    )


def corner(radius, shape):
    return {
        "selector": "TOP",
        "category": "REGULAR",
        "shape": shape,
        "width": D("1.23456"),
        "height": D(2),
        "offset_x": 0,
        "offset_y": 0,
        "radius": D(radius),
        "corners": ["UR", "LL"],
    }


@pytest.mark.parametrize("shape", ("ROUNDED_RECTANGLE", "CHAMFERED_RECTANGLE"))
@pytest.mark.parametrize("radius,valid", ((".6", True), (".61728", True), (".61729", False)))
@pytest.mark.parametrize(
    "precision,rounding,trapped", ((3, ROUND_DOWN, False), (4, ROUND_UP, True))
)
def test_corner_bound_is_exact_and_isolated(shape, radius, valid, precision, rounding, trapped):
    source = recipe({"kind": "NONE"}, (corner(radius, shape),), "SMD")
    with localcontext() as context:
        context.prec = precision
        context.rounding = rounding
        context.traps[Inexact] = context.traps[Rounded] = trapped
        context.clear_flags()
        if valid:
            decoded = Padstack.read(source)
            assert decoded.pads[0].detail.radius == D(radius)
            assert Padstack.read(loads(dumps(decoded.document()))) == decoded
        else:
            with pytest.raises(PlainEDAError, match="Figure dimensions"):
                Padstack.read(source)
        assert not any(context.flags.values())
        assert context.prec == precision
        assert context.rounding == rounding


@pytest.mark.parametrize(
    "rotation,expected",
    (
        (D("1." + "2" * 127 + "e-100"), D("1." + "2" * 127 + "e-100")),
        (D("1e100"), D(280)),
        (D("-1e-100"), D("359." + "9" * 100)),
        (D("-383.125"), D("336.875")),
        (D(720), D(0)),
    ),
)
@pytest.mark.parametrize("precision", (3, 28))
def test_via_rotation_is_exact_with_caller_traps_and_exponent_limits(rotation, expected, precision):
    with localcontext() as context:
        context.prec = precision
        context.Emin, context.Emax = -9, 9
        context.traps[Inexact] = context.traps[Rounded] = True
        context.clear_flags()
        via = Via(EntityId("via:contact"), None, PadstackRef("Contact"), ZERO, rotation)
        assert via.rotation == expected
        document = blank("pins").with_field("vias", (via.document(),))
        restored = Via.read_all(loads(dumps(document)))[0]
        assert restored.document() == via.document()
        assert not any(context.flags.values())
        assert context.prec == precision
        assert (context.Emin, context.Emax) == (-9, 9)


def test_via_refuses_a_normalized_angle_outside_the_numeric_contract():
    with pytest.raises(PlainEDAError, match="bounded decimal"):
        Via(
            EntityId("via:contact"),
            None,
            PadstackRef("Contact"),
            ZERO,
            D("-1." + "2" * 127 + "e-100"),
        )


@pytest.mark.parametrize("kind", ("CIRCLE_DRILL", "SQUARE_DRILL", "OVAL_SLOT", "RECTANGLE_SLOT"))
def test_finished_and_actual_dimensions_and_tolerances_have_fixed_points(kind):
    slot = kind.endswith("SLOT")
    dimensions = (
        {"width": D(".5"), "height": D("1.4")}
        if slot
        else ({"diameter": D(".5")} if kind == "CIRCLE_DRILL" else {"width": D(".5")})
    )
    actual = {"width": D(".6"), "height": D("1.5")} if slot else {"diameter": D(".6")}
    actual["tolerance"] = [D(".02"), D(".03")]
    drill = {
        "kind": kind,
        "plating": "NON_PLATED",
        **dimensions,
        "offset_x": D("-.125"),
        "offset_y": D(".25"),
        "tolerance": [D(".04"), D(".05")],
        "actual": actual,
    }
    if slot:
        drill["tolerance_y"] = [D(".06"), D(".07")]
        actual["tolerance_y"] = [D(".08"), D(".09")]
    decoded = Padstack.read(recipe(drill))
    restored = Padstack.read(loads(dumps(decoded.document())))
    assert restored == decoded
    assert restored.drill.manufacturing.actual.width == D(".6")
    assert restored.drill.width == D(".5")
    assert restored.drill.offset == Point(D("-.125"), D(".25"))
    if slot:
        assert restored.drill.height == D("1.4")
        assert restored.drill.manufacturing.actual.height == D("1.5")
        assert restored.drill.manufacturing.actual.tolerance_y.minus == D(".09")
    with pytest.raises(FrozenInstanceError):
        restored.drill.width = D(9)


@pytest.mark.parametrize(
    "change",
    (
        {"width": 1},
        {"height": 1},
        {"diameter": True},
        {"diameter": -1},
        {"tolerance": [1]},
        {"tolerance": [-1, 0]},
        {"tolerance_y": [0, 1]},
        {"actual": {"width": 1, "height": 2}},
        {"actual": {"diameter": 1, "height": 2}},
        {"actual": {"diameter": 1, "tolerance_y": [0, 0]}},
        {"backdrill": {"diameter": D(".4"), "symbol": {"shape": "NULL"}}},
        {"backdrill": {"diameter": 1, "symbol": {"shape": "NULL"}, "from_bottom": True}},
        {"backdrill": {"diameter": 1, "symbol": {"shape": "NULL"}, "start_layer": "TOP"}},
        {"backdrill": {"diameter": 1, "symbol": {"shape": "NULL"}, "end_layer": "L2"}},
    ),
)
def test_malformed_or_unowned_drill_fields_are_refused(change):
    with pytest.raises(PlainEDAError):
        Padstack.read(
            recipe({"kind": "CIRCLE_DRILL", "diameter": D(".5"), "plating": "PLATED"} | change)
        )


@pytest.mark.parametrize("kind", ("OVAL_SLOT", "RECTANGLE_SLOT"))
@pytest.mark.parametrize(
    "change",
    (
        {"diameter": 1},
        {"actual": {"diameter": 1}},
        {"actual": {"width": 1}},
        {"backdrill": {"diameter": 2, "symbol": {"shape": "NULL"}}},
    ),
)
def test_slot_fields_cannot_become_scalar_holes(kind, change):
    with pytest.raises(PlainEDAError):
        Padstack.read(recipe({"kind": kind, "width": 1, "height": 2, "plating": "PLATED"} | change))


@pytest.mark.parametrize("usage", sorted(SINGLE_USAGES))
def test_drilled_single_layer_usage_keeps_native_refusal(usage):
    pads = (master_sources().padstacks[0].pads[0],)
    decoded = Padstack.read(
        recipe(
            {"kind": "CIRCLE_DRILL", "diameter": D(".5"), "plating": "PLATED"},
            tuple(pad.document() for pad in pads),
            usage,
        )
    )
    with pytest.raises(PlainEDAError) as caught:
        plan((decoded,), (), Units("mm", 4), masters=master_sources().masters)
    assert caught.value.diagnostic.code == "NATIVE_CAPABILITY_UNAVAILABLE"


@pytest.mark.parametrize("usage", sorted(THROUGH_USAGES))
def test_through_usage_is_an_independent_source_fact(usage):
    decoded = Padstack.read(
        recipe({"kind": "CIRCLE_DRILL", "diameter": 0, "plating": "PLATED"}, usage=usage)
    )
    assert Padstack.read(loads(dumps(decoded.document()))).usage == usage
    assert decoded.drill.kind == "CIRCLE_DRILL"


def test_shared_named_master_slots_and_via_modes_survive_relocated_toml(tmp_path):
    source = master_sources()
    original = source.padstacks[0]
    pad = original.pads[0]
    pads = (
        pad,
        replace(pad, selector="BOTTOM", offset=Point(D("-.5"), D(".25"))),
        replace(pad, category="ANTIPAD", offset=ZERO),
    )
    contact = replace(original, usage="THROUGH", pads=pads)
    source = replace(
        source,
        padstacks=(contact,),
        vias=tuple(
            Via(
                EntityId(f"via:{mode}"),
                None,
                PadstackRef(contact.name),
                Point(D(index), D(0)),
                D("383.125"),
                mode,
            )
            for index, mode in enumerate(("NONE", "BOTH", "GEOMETRY", "LAYERS"))
        ),
    )
    first = source.write(tmp_path / "first", tmp_path / "state1")
    restored = Sources.resolved(first)
    second = restored.write(tmp_path / "relocated", tmp_path / "state2")
    relocated = Sources.resolved(second)
    assert first.semantic_digest == second.semantic_digest
    assert relocated.padstacks == restored.padstacks
    assert [via.document() for via in relocated.vias] == [via.document() for via in restored.vias]
    assert {via.mirror for via in relocated.vias} == {"NONE", "BOTH", "GEOMETRY", "LAYERS"}
    assert all(via.rotation == D("23.125") for via in relocated.vias)
    assert len(relocated.padstacks[0].pads) == 3
    assert len({item.detail.master for item in relocated.padstacks[0].pads}) == 1
    slots = pad_slots(relocated.padstacks[0], PadContext(("TOP", "BOTTOM")))
    assert sum(item is not None for _, _, item in slots) == 3
    for selector, category, item in slots:
        if item is not None:
            assert item == next(
                pad for pad in pads if (pad.selector, pad.category) == (selector, category)
            )

    def tree(root):
        return {path.relative_to(root): path.read_bytes() for path in root.rglob("*.toml")}

    assert tree(first.root) == tree(second.root)
    assert all(path.suffix == ".toml" for path, _ in second.inputs)
