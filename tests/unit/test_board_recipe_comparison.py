"""Shared recipe comparison preserves physical facts across relocated Board sources."""

import shutil
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Point
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import NamedFigure, Pad, PadstackRef, PlainFigure
from plaineda.footprint.package import read
from plaineda.footprint.recipe_comparison import comparison_recipes
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.source_comparator import verify
from tests.fixtures.board_component import component_sources
from tests.fixtures.pad_masters import sources


def base():
    value = sources()
    recipe = value.padstacks[0]
    recipe = replace(
        recipe,
        pads=(
            *recipe.pads,
            Pad("TOP", "THERMAL", "CIRCLE", D(4), D(4), Point(D(0), D(0)), flash="PDM_FLASH"),
            Pad("BOTTOM", "THERMAL", "RECTANGLE", D(3), D(4), Point(D(0), D(0)), flash="PDM_FLASH"),
        ),
    )
    pin = replace(component_sources().pins[0], padstack=PadstackRef(recipe.name))
    return replace(value, padstacks=(recipe,), pins=(pin,))


def altered(value, selected_layer, selected_category, **fields):
    recipe = value.padstacks[0]
    return replace(
        value,
        padstacks=(
            replace(
                recipe,
                pads=tuple(
                    replace(pad, **fields)
                    if (pad.selector, pad.category) == (selected_layer, selected_category)
                    else pad
                    for pad in recipe.pads
                ),
            ),
            *value.padstacks[1:],
        ),
    )


def canonical_board(value, root):
    package = value.write(root / "package", root / "state")
    board = replace(
        from_data(blank("Recipe boundary", "recipe-boundary")),
        footprints=(m.FootprintDefinition(package.id, package),),
    )
    path = write_source(board, root / "published/board.toml")
    relocated = root / "relocated"
    shutil.copytree(path.parent, relocated)
    assert all(path.suffix == ".toml" for path in relocated.rglob("*") if path.is_file())
    recovered = load(relocated / "board.toml").value
    assert compare(board, recovered) == ()
    return recovered


@pytest.mark.parametrize("alias", ["PDM_FLASH", "pdm_flash", "PdM_FlAsH"])
def test_redundant_flash_alias_compares_equal_in_both_domains(tmp_path, alias):
    implicit = base()
    explicit = altered(implicit, "FILMMASKBOTTOM", "MASK", flash=alias)
    expected = canonical_board(implicit, tmp_path / "implicit")
    actual = canonical_board(explicit, tmp_path / "explicit")
    before = (implicit, explicit)
    files = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    with localcontext() as context:
        context.clear_flags()
        assert verify(implicit, explicit) == verify(explicit, implicit) == ()
        assert compare(expected, actual) == compare(actual, expected) == ()
        assert not any(context.flags.values())
    assert before == (implicit, explicit)
    assert files == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert (
        expected.footprints[0].footprint.semantic_digest
        != actual.footprints[0].footprint.semantic_digest
    )
    for board in (expected, actual):
        source = Sources.resolved(board.footprints[0].footprint)
        again = source.write(
            tmp_path / ("again-" + str(bool(source.padstacks[0].pads[1].flash))), tmp_path / "state"
        )
        assert again.semantic_digest == board.footprints[0].footprint.semantic_digest


MUTATIONS = [
    ("flash-width", lambda v: altered(v, "FILMMASKBOTTOM", "MASK", width=D(7))),
    ("flash-height", lambda v: altered(v, "FILMMASKBOTTOM", "MASK", height=D(7))),
    ("flash-offset", lambda v: altered(v, "FILMMASKBOTTOM", "MASK", offset=Point(D(1), D(0)))),
    (
        "flash-shape",
        lambda v: altered(v, "FILMMASKBOTTOM", "MASK", shape="RECTANGLE", detail=PlainFigure()),
    ),
    ("flash-master", lambda v: altered(v, "FILMMASKBOTTOM", "MASK", detail=NamedFigure("MISSING"))),
    ("flash-independent-aperture", lambda v: altered(v, "FILMMASKBOTTOM", "MASK", flash="OTHER")),
    ("shape-offset", lambda v: altered(v, "TOP", "REGULAR", offset=Point(D(0), D(1)))),
    ("shape-master", lambda v: altered(v, "TOP", "REGULAR", detail=NamedFigure("MISSING"))),
    ("thermal-diameter", lambda v: altered(v, "TOP", "THERMAL", width=D(5), height=D(5))),
    ("thermal-aperture-removed", lambda v: altered(v, "TOP", "THERMAL", flash=None)),
    ("thermal-aperture-changed", lambda v: altered(v, "TOP", "THERMAL", flash="OTHER")),
    ("thermal-rectangle-width", lambda v: altered(v, "BOTTOM", "THERMAL", width=D(5))),
    ("thermal-rectangle-height", lambda v: altered(v, "BOTTOM", "THERMAL", height=D(5))),
    ("thermal-category", lambda v: altered(v, "TOP", "THERMAL", category="ANTI")),
    ("thermal-selector", lambda v: altered(v, "TOP", "THERMAL", selector="DEFAULT_INTERNAL")),
    (
        "thermal-missing-slot",
        lambda v: replace(v, padstacks=(replace(v.padstacks[0], pads=v.padstacks[0].pads[:-1]),)),
    ),
    ("pin-rotation", lambda v: replace(v, pins=(replace(v.pins[0], rotation=D(90)),))),
    (
        "master-geometry",
        lambda v: replace(
            v,
            masters=(
                replace(
                    v.masters[0],
                    artwork=replace(
                        v.masters[0].artwork,
                        entities=(
                            replace(
                                v.masters[0].artwork.entities[0],
                                geometry=Circle(Point(D(1), D(1)), D(2)),
                            ),
                        ),
                    ),
                ),
                v.masters[1],
            ),
        ),
    ),
    ("master-multiplicity", lambda v: replace(v, masters=v.masters[:1])),
    (
        "recipe-usage",
        lambda v: replace(v, padstacks=(replace(v.padstacks[0], usage="SURFACE_PIN"),)),
    ),
]


@pytest.mark.parametrize("name,mutation", MUTATIONS, ids=[name for name, _ in MUTATIONS])
def test_real_mutations_remain_refused_or_different(tmp_path, name, mutation):
    expected = base()
    changed = mutation(expected)
    with pytest.raises(PlainEDAError):
        verify(expected, changed)
    with pytest.raises(PlainEDAError):
        verify(changed, expected)
    original = canonical_board(expected, tmp_path / "original")
    try:
        actual = canonical_board(changed, tmp_path / name)
    except PlainEDAError:
        return
    assert compare(original, actual)
    assert compare(actual, original)


def test_natural_recipe_and_slot_order_compare_equal(tmp_path):
    value = base()
    second = replace(value.padstacks[0], name="SECOND", id=EntityId("padstack:second"))
    value = replace(value, padstacks=(*value.padstacks, second))
    expected = canonical_board(value, tmp_path / "original")
    slot_reordered = replace(
        value, padstacks=tuple(replace(p, pads=p.pads[::-1]) for p in value.padstacks)
    )
    recipe_reordered = replace(value, padstacks=value.padstacks[::-1])
    assert verify(value, slot_reordered) == ()
    assert verify(value, recipe_reordered) == ()
    assert compare(expected, canonical_board(slot_reordered, tmp_path / "slots")) == ()
    assert compare(expected, canonical_board(recipe_reordered, tmp_path / "recipes")) == ()


def test_duplicate_slots_alias_slots_and_recipes_still_refuse(tmp_path):
    value = base()
    recipe = value.padstacks[0]
    with pytest.raises(PlainEDAError):
        replace(recipe, pads=(*recipe.pads, recipe.pads[0]))
    pad = replace(recipe.pads[0], selector="SOLDERMASK_TOP", category="MASK")
    with pytest.raises(PlainEDAError):
        replace(recipe, pads=(pad, replace(pad, category="SOLDERMASK")))
    duplicate = replace(value, padstacks=(recipe, recipe))
    with pytest.raises(PlainEDAError):
        verify(value, duplicate)
    with pytest.raises(PlainEDAError):
        duplicate.write(tmp_path / "duplicate", tmp_path / "state")


def test_source_recipe_order_is_not_the_raw_semantic_digest(tmp_path):
    value = base()
    implicit = value.write(tmp_path / "implicit", tmp_path / "state")
    explicit = altered(value, "FILMMASKBOTTOM", "MASK", flash="PDM_FLASH").write(
        tmp_path / "explicit", tmp_path / "state"
    )
    assert implicit.semantic_digest != explicit.semantic_digest
    assert (
        verify(Sources.resolved(read(implicit.root)), Sources.resolved(read(explicit.root))) == ()
    )


@pytest.mark.parametrize("aperture", ["PDM_SHAPE", "pdm_shape", "PDM_FLASH"])
def test_shape_aperture_is_an_independent_fact(tmp_path: Path, aperture: str) -> None:
    expected = base()
    changed = altered(expected, "TOP", "REGULAR", flash=aperture)
    with pytest.raises(PlainEDAError):
        verify(expected, changed)
    with pytest.raises(PlainEDAError):
        verify(changed, expected)
    original = canonical_board(expected, tmp_path / "original")
    actual = canonical_board(changed, tmp_path / "changed")
    assert compare(original, actual)
    assert compare(actual, original)


def test_projection_preserves_recipe_multiplicity_and_raw_values() -> None:
    value = base()
    explicit = altered(value, "FILMMASKBOTTOM", "MASK", flash="PdM_FlAsH")
    recipe = explicit.padstacks[0]
    inventory = (recipe, recipe)
    projected = comparison_recipes(inventory)
    assert len(projected) == 2
    assert projected[0] == projected[1]
    assert projected == comparison_recipes(projected)
    assert inventory == (recipe, recipe)
    assert next(pad for pad in recipe.pads if pad.shape == "FLASH").flash == "PdM_FlAsH"


def test_recipe_name_remains_an_independent_fact(tmp_path: Path) -> None:
    expected = base()
    recipe = expected.padstacks[0]
    renamed = replace(
        expected,
        padstacks=(replace(recipe, name="RENAMED"),),
        pins=(replace(expected.pins[0], padstack=PadstackRef("RENAMED")),),
    )
    with pytest.raises(PlainEDAError):
        verify(expected, renamed)
    original = canonical_board(expected, tmp_path / "original")
    actual = canonical_board(renamed, tmp_path / "renamed")
    assert compare(original, actual)
    assert compare(actual, original)
