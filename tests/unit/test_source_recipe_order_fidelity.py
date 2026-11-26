"""Public source packages compare keyed recipes independently of declaration order."""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table, text
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import (
    CornerFigure,
    DonutFigure,
    NamedFigure,
    Pad,
    PlainFigure,
    PolygonFigure,
)
from plaineda.footprint.drilling import (
    ActualHole,
    Backdrill,
    Counterbore,
    DrillSymbol,
    Multidrill,
    Tolerance,
)
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.source_comparator import verify
from tests.fixtures.pad_masters import sources
from tests.fixtures.slot_backdrill import sources as drilled_sources


def aperture_sources() -> Sources:
    base = sources()
    prototype = base.padstacks[0]
    variants = (
        ("ROUNDED_RECTANGLE", CornerFigure(D(".5"), ("UR", "LL"))),
        ("CHAMFERED_RECTANGLE", CornerFigure(D(".6"), ("UL", "LR"))),
        ("DONUT", DonutFigure(D(3))),
        ("N_SIDED_POLY", PolygonFigure(10)),
        ("RECTANGLE", PlainFigure()),
    )
    recipes = tuple(
        replace(
            prototype,
            id=EntityId("padstack:" + shape),
            name="AP_" + shape,
            pads=(
                Pad("TOP", "REGULAR", "CIRCLE", D(3), D(3), Point(D(0), D(0))),
                Pad(
                    "FILMMASKBOTTOM",
                    "MASK",
                    shape,
                    D(8),
                    D(8),
                    Point(D(0), D(0)),
                    detail,
                    "PDM_FLASH",
                ),
                replace(prototype.pads[1], selector="FILMMASKTOP"),
            ),
        )
        for shape, detail in variants
    )
    return replace(base, padstacks=recipes)


def reorder_package(manifest: Path, recipes: bool, pads: bool) -> Sources:
    document = load(manifest)
    domains = table(document.require("domains"))
    paths = sequence(domains.require("padstacks"))
    if pads:
        for locator in paths:
            path = manifest.parent / text(locator)
            recipe = load(path)
            path.write_text(
                dumps(recipe.with_field("pads", tuple(reversed(sequence(recipe.require("pads")))))),
                encoding="utf-8",
            )
    if recipes:
        manifest.write_text(
            dumps(document.with_field("domains", domains.with_field("padstacks", paths[::-1]))),
            encoding="utf-8",
        )
    return Sources.resolved(read(manifest))


@pytest.mark.parametrize("recipes,pads", [(True, False), (False, True), (True, True)])
def test_public_package_reordering_and_relocated_fixed_points(
    tmp_path: Path, recipes: bool, pads: bool
) -> None:
    original = aperture_sources().write(tmp_path / "original", tmp_path / "state")
    expected = Sources.resolved(original)
    actual = reorder_package(original.root / "footprint.toml", recipes, pads)
    before = (expected.padstacks, actual.padstacks)
    assert expected.padstacks != actual.padstacks
    assert verify(expected, actual) == ()
    assert verify(actual, expected) == ()
    assert (expected.padstacks, actual.padstacks) == before
    first = actual.write(tmp_path / "relocated", tmp_path / "state")
    second = Sources.resolved(first).write(tmp_path / "again", tmp_path / "state")
    assert first.semantic_digest == second.semantic_digest
    assert verify(expected, Sources.resolved(second)) == ()
    assert all(path.suffix == ".toml" for path, _ in second.inputs)


def changed_pad(value: Sources, shape: str, pad: Pad) -> Sources:
    return replace(
        value,
        padstacks=tuple(
            replace(
                recipe,
                pads=tuple(pad if old.shape == shape else old for old in recipe.pads),
            )
            for recipe in value.padstacks
        ),
    )


def test_every_aperture_field_remains_observable_after_reordering(tmp_path: Path) -> None:
    package = aperture_sources().write(tmp_path / "source", tmp_path / "state")
    expected = Sources.resolved(package)
    actual = reorder_package(package.root / "footprint.toml", True, True)
    assert verify(expected, actual) == ()
    mutations: list[Sources] = []
    for recipe in actual.padstacks:
        pad = next(pad for pad in recipe.pads if pad.selector == "FILMMASKBOTTOM")
        for altered in (
            replace(pad, width=D(9), height=D(9)),
            replace(pad, offset=Point(D(".1"), D("-.2"))),
            replace(pad, flash="OTHER_APERTURE"),
            replace(pad, flash=None),
        ):
            mutations.append(changed_pad(actual, pad.shape, altered))
        if isinstance(pad.detail, CornerFigure):
            for detail in (
                replace(pad.detail, radius=D(".7")),
                replace(pad.detail, corners=("UL",)),
            ):
                mutations.append(changed_pad(actual, pad.shape, replace(pad, detail=detail)))
        elif isinstance(pad.detail, DonutFigure):
            mutations.append(changed_pad(actual, pad.shape, replace(pad, detail=DonutFigure(D(2)))))
        elif isinstance(pad.detail, PolygonFigure):
            mutations.append(changed_pad(actual, pad.shape, replace(pad, detail=PolygonFigure(12))))
    rectangle = next(
        pad for recipe in actual.padstacks for pad in recipe.pads if pad.shape == "RECTANGLE"
    )
    mutations.extend(
        changed_pad(actual, "RECTANGLE", pad)
        for pad in (
            replace(rectangle, width=D(9)),
            replace(rectangle, height=D(9)),
            replace(rectangle, shape="SQUARE"),
            replace(rectangle, selector="COVERLAY_TOP"),
            replace(rectangle, category="THERMAL"),
        )
    )
    recipe = actual.padstacks[0]
    mutations.extend(
        replace(actual, padstacks=(altered, *actual.padstacks[1:]))
        for altered in (
            replace(recipe, name="DIFFERENT"),
            replace(recipe, usage="SURFACE_PIN"),
            replace(recipe, fixed=True),
            replace(recipe, span_locked=True),
            replace(recipe, pads=recipe.pads[:-1]),
        )
    )
    mutations.append(replace(actual, padstacks=actual.padstacks[:-1]))
    flash = next(pad for pad in actual.padstacks[0].pads if pad.shape == "FLASH")
    assert isinstance(flash.detail, NamedFigure)
    mutations.append(changed_pad(actual, "FLASH", replace(flash, width=D(7))))
    mutations.append(changed_pad(actual, "FLASH", replace(flash, height=D(7))))
    mutations.append(changed_pad(actual, "FLASH", replace(flash, detail=NamedFigure("OTHER"))))
    for mutation in mutations:
        for left, right in ((expected, mutation), (mutation, expected)):
            with pytest.raises(PlainEDAError) as caught:
                verify(left, right)
            assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"


def test_duplicates_and_reference_conflicts_remain_refused(tmp_path: Path) -> None:
    value = aperture_sources()
    recipe = value.padstacks[0]
    with pytest.raises(PlainEDAError, match="Duplicate pad selector/category"):
        replace(recipe, pads=(*recipe.pads, recipe.pads[0]))
    mask = replace(recipe.pads[0], selector="SOLDERMASK_TOP", category="MASK")
    with pytest.raises(PlainEDAError, match="Duplicate pad selector/category"):
        replace(recipe, pads=(mask, replace(mask, category="SOLDERMASK")))
    for duplicate in (recipe, replace(recipe, name=recipe.name.lower())):
        invalid = replace(value, padstacks=(*value.padstacks, duplicate))
        with pytest.raises(PlainEDAError) as caught:
            verify(value, invalid)
        assert caught.value.diagnostic.code == "DUPLICATE_PADSTACK_NAME"
        with pytest.raises(PlainEDAError):
            invalid.write(tmp_path / duplicate.name, tmp_path / "state")
    conflict = replace(value.padstacks[1], id=recipe.id)
    invalid = replace(value, padstacks=(recipe, conflict, *value.padstacks[2:]))
    with pytest.raises(PlainEDAError) as caught:
        verify(value, invalid)
    assert caught.value.diagnostic.code == "PADSTACK_REFERENCE_CONFLICT"


def test_legacy_recipe_handles_and_redundant_flash_aliases_survive_ordering(tmp_path: Path) -> None:
    package = aperture_sources().write(tmp_path / "source", tmp_path / "state")
    expected = Sources.resolved(package)
    actual = reorder_package(package.root / "footprint.toml", True, True)
    aliased = replace(
        actual,
        padstacks=tuple(
            replace(
                recipe,
                id=EntityId("legacy:" + recipe.name),
                pads=tuple(
                    replace(pad, flash="pdm_flash") if pad.shape == "FLASH" else pad
                    for pad in recipe.pads
                ),
            )
            for recipe in actual.padstacks
        ),
    )
    assert verify(expected, aliased) == ()
    assert verify(aliased, expected) == ()
    assert all(
        pad.flash == "PDM_FLASH"
        for recipe in aliased.padstacks
        for pad in recipe.pads
        if pad.selector == "FILMMASKBOTTOM"
    )


def test_drill_manufacturing_and_recipe_controls_are_not_erased(tmp_path: Path) -> None:
    package = drilled_sources().write(tmp_path / "source", tmp_path / "state")
    expected = Sources.resolved(package)
    actual = reorder_package(package.root / "footprint.toml", True, True)
    assert verify(expected, actual) == ()
    recipe = next(recipe for recipe in actual.padstacks if recipe.drill.kind == "OVAL_SLOT")
    drill = recipe.drill
    symbol = DrillSymbol("RECTANGLE", D(".5"), D("1.4"), "A")
    tolerance = Tolerance(D(".01"), D(".02"))
    manufacturing = drill.manufacturing
    altered_drills = (
        replace(drill, kind="RECTANGLE_SLOT"),
        replace(drill, width=D(".6")),
        replace(drill, height=D("1.5")),
        replace(drill, plating="NON_PLATED"),
        replace(drill, offset=Point(D(".1"), D(".2"))),
        *(
            replace(drill, manufacturing=altered)
            for altered in (
                replace(manufacturing, tool_size="T1"),
                replace(manufacturing, nonstandard="LASER_DRILL"),
                replace(manufacturing, tolerance=tolerance),
                replace(manufacturing, tolerance_y=tolerance),
                replace(manufacturing, actual=ActualHole(D(".4"), D("1.3"), tolerance, tolerance)),
                replace(manufacturing, symbol=symbol),
                replace(manufacturing, counter=Counterbore(D(2), D(".2"), tolerance, False)),
                replace(manufacturing, backdrill=Backdrill(D(1), symbol)),
                replace(manufacturing, multidrill=Multidrill(2, 2, D(1), D(2), True)),
            )
        ),
    )
    altered_recipes = (
        *(replace(recipe, drill=altered) for altered in altered_drills),
        replace(recipe, plural_via=True),
        replace(recipe, fixed=True),
        replace(recipe, span_locked=True),
    )
    for altered in altered_recipes:
        mutation = replace(
            actual,
            padstacks=tuple(altered if item == recipe else item for item in actual.padstacks),
        )
        for left, right in ((expected, mutation), (mutation, expected)):
            with pytest.raises(PlainEDAError) as caught:
                verify(left, right)
            assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"


def test_legacy_contact_references_resolve_before_inventory_comparison(tmp_path: Path) -> None:
    package = drilled_sources().write(tmp_path / "source", tmp_path / "state")
    expected = Sources.resolved(package)
    actual = reorder_package(package.root / "footprint.toml", True, True)
    handles = {recipe.name: EntityId("legacy:" + recipe.name) for recipe in actual.padstacks}
    aliased = replace(
        actual,
        padstacks=tuple(replace(recipe, id=handles[recipe.name]) for recipe in actual.padstacks),
        pins=tuple(replace(pin, padstack=handles[pin.padstack.value]) for pin in actual.pins),
    )
    assert verify(expected, aliased) == ()
    assert verify(aliased, expected) == ()
    wrong = replace(aliased.pins[0], padstack=aliased.padstacks[1].id)
    mutation = replace(aliased, pins=(wrong, *aliased.pins[1:]))
    with pytest.raises(PlainEDAError) as caught:
        verify(expected, mutation)
    assert caught.value.diagnostic.code == "NATIVE_SOURCE_MISMATCH"
