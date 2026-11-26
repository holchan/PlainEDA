"""A FLASH master's own aperture has no independent source meaning."""

from dataclasses import replace

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.source_comparator import verify
from tests.fixtures.pad_masters import sources


def with_flash(value, flash, *, index=1):
    recipe = value.padstacks[0]
    pads = tuple(
        replace(pad, flash=flash) if position == index else pad
        for position, pad in enumerate(recipe.pads)
    )
    return replace(value, padstacks=(replace(recipe, pads=pads),))


@pytest.mark.parametrize("flash", ["PDM_FLASH", "pdm_flash"])
def test_explicit_master_aperture_compares_to_sparse_extraction_without_mutation(flash):
    sparse = sources()
    explicit = with_flash(sparse, flash)
    before = explicit.documents()
    assert verify(explicit, sparse) == ()
    assert verify(sparse, explicit) == ()
    assert explicit.documents() == before
    assert explicit.padstacks[0].pads[1].document().require("flash") == flash


@pytest.mark.parametrize("index,flash", [(1, "OTHER"), (0, "TR30_20"), (0, "PDM_SHAPE")])
def test_conflicts_and_independent_shape_apertures_remain_distinct(index, flash):
    sparse = sources()
    explicit = with_flash(sparse, flash, index=index)
    for left, right in ((sparse, explicit), (explicit, sparse)):
        with pytest.raises(PlainEDAError) as caught:
            verify(left, right)
        assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"


def test_scalar_thermal_aperture_is_not_a_flash_master_alias():
    from decimal import Decimal

    from plaineda.footprint.contacts import PlainFigure

    value = sources()
    recipe = value.padstacks[0]
    thermal = replace(
        recipe.pads[0],
        category="THERMAL",
        shape="CIRCLE",
        width=Decimal(2),
        height=Decimal(2),
        detail=PlainFigure(),
        flash="TR30_20",
    )
    explicit = replace(value, padstacks=(replace(recipe, pads=(thermal, recipe.pads[1])),))
    absent = with_flash(explicit, None, index=0)
    changed = with_flash(explicit, "TR40_20", index=0)
    assert verify(explicit, explicit) == ()
    for actual in (absent, changed):
        with pytest.raises(PlainEDAError) as caught:
            verify(explicit, actual)
        assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"
