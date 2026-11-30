"""Named pad offset refusals identify the affected output slot."""

from dataclasses import replace
from decimal import Decimal as D

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import PlainFigure
from plaineda.native.allegro.contacts import verify_pad_offsets
from plaineda.native.allegro.library import verify_pin_boundaries
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.fixtures.pad_masters import sources


def test_named_offset_refusal_names_slot_stage_and_both_values() -> None:
    recipe = sources().padstacks[0]
    expected = {(pad.selector, pad.category): pad for pad in recipe.pads}
    moved = replace(expected["TOP", "REGULAR"], offset=Point(D("1.25"), D(1)))
    actual = {**expected, ("TOP", "REGULAR"): moved}

    with pytest.raises(PlainEDAError) as caught:
        verify_pad_offsets(recipe, expected, actual, "compiled library reload")

    diagnostic = caught.value.diagnostic
    assert diagnostic.code == "NATIVE_CONTACT_MISMATCH"
    assert diagnostic.location == "PDM_PAD.TOP.REGULAR.compiled library reload"
    assert "PDM_SHAPE" in diagnostic.message
    assert "expected offset (0.25, -0.5)" in diagnostic.message
    assert "observed (1.25, 1)" in diagnostic.message


def test_named_offset_control_accepts_registration_matched_recipe() -> None:
    recipe = sources().padstacks[0]
    expected = {(pad.selector, pad.category): pad for pad in recipe.pads}
    matched = replace(expected["TOP", "REGULAR"], offset=Point(D("1.25"), D(1)))
    actual = {**expected, ("TOP", "REGULAR"): matched}

    verify_pad_offsets(recipe, actual, actual, "compiled library reload")


@pytest.mark.parametrize("stage", ["DRA reopen", "compiled library reload"])
@pytest.mark.parametrize("empty_actual", [False, True])
@pytest.mark.parametrize(
    ("selector", "category", "master"),
    [("TOP", "REGULAR", "PDM_SHAPE"), ("FILMMASKBOTTOM", "MASK", "PDM_FLASH")],
)
def test_missing_named_slot_reports_absent_observation(
    stage: str, empty_actual: bool, selector: str, category: str, master: str
) -> None:
    recipe = sources().padstacks[0]
    expected = {
        (pad.selector, pad.category): pad
        for pad in recipe.pads
        if not empty_actual or pad.selector == selector
    }
    # Retain the other slot, or model an entirely absent observed pad collection.
    actual = (
        {}
        if empty_actual
        else {(pad.selector, pad.category): pad for pad in recipe.pads if pad.selector != selector}
    )

    with pytest.raises(PlainEDAError) as caught:
        verify_pad_offsets(recipe, expected, actual, stage)

    diagnostic = caught.value.diagnostic
    assert diagnostic.code == "NATIVE_CONTACT_MISMATCH"
    assert diagnostic.location == f"PDM_PAD.{selector}.{category}.{stage}"
    assert master in diagnostic.message
    assert f"at {selector}/{category} changed during {stage}" in diagnostic.message
    assert "expected offset (0.25, -0.5), observed absent (slot missing)" in diagnostic.message

    verify_pad_offsets(recipe, expected, {**actual, **expected}, stage)


@pytest.mark.parametrize("missing", [False, True])
def test_plain_pad_control_leaves_mismatch_to_recipe_comparison(missing: bool) -> None:
    recipe = sources().padstacks[0]
    plain = replace(recipe.pads[0], shape="CIRCLE", width=D(1), height=D(1), detail=PlainFigure())
    slot = (plain.selector, plain.category)
    expected = {slot: plain}
    actual = {} if missing else {slot: replace(plain, offset=Point(D(1), D(1)))}

    verify_pad_offsets(recipe, expected, actual, "compiled library reload")
    verify_pad_offsets(recipe, expected, expected, "compiled library reload")


def boundary_observation(*, placed: bool, shift: D = D(0)) -> Observation:
    """A measured origin pin with one named pad and its full four-edge boundary."""
    pad = NativeObject(
        "pad",
        Fields(
            (
                ("objType", "pad"),
                ("figureName", "SHAPE"),
                ("name", "PDM_SHAPE"),
                ("layer", "ETCH/TOP"),
                ("type", "REGULAR"),
            )
        ),
        None,
    )
    pin = NativeObject(
        "pin",
        Fields(
            (
                ("objType", "pin"),
                ("number", "1"),
                ("xy", (0, 0)),
                ("rotation", 0),
                ("isMirrored", None),
                ("isMech", None),
                ("pads", (Foreign("pad"),)),
            )
        ),
        None,
    )
    root = NativeObject("root", Fields((("objType", "design"), ("pins", (Foreign("pin"),)))), None)
    objects = [root, pin, pad]
    if placed:
        objects.append(
            NativeObject(
                "symbol",
                Fields(
                    (
                        ("objType", "symbol"),
                        ("xy", (0, 0)),
                        ("rotation", 0),
                        ("isMirrored", None),
                        ("pins", (Foreign("pin"),)),
                    )
                ),
                None,
            )
        )
    vertices = (
        (D(-1), D("-1.5")),
        (D("1.5"), D("-1.5")),
        (D("1.5"), D("0.5")),
        (D(-1), D("0.5")),
        (D(-1), D("-1.5")),
    )
    path = (0, tuple(((x + shift, y), None, None, 0) for x, y in vertices))
    return Observation(
        "root",
        ("LAYOUT", "BOARD" if placed else "PACKAGE"),
        tuple(objects),
        (),
        (),
        (("pad-outline:pad", (path,)),),
    )


def test_occurrence_boundary_control_and_displaced_edge_refusal() -> None:
    original = boundary_observation(placed=False)
    assert verify_pin_boundaries(original, boundary_observation(placed=True), Units("mm", 4)) == ()

    with pytest.raises(PlainEDAError) as caught:
        verify_pin_boundaries(
            original, boundary_observation(placed=True, shift=D(1)), Units("mm", 4)
        )
    assert caught.value.diagnostic.code == "NATIVE_PAD_OUTLINE_MISMATCH"
    assert caught.value.diagnostic.location == (
        "compiled library occurrence.1.etch/top.regular.shape.pdm_shape"
    )
