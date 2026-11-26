"""Declared FLASH masters bind independent primitive aperture references."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.commands.refactor import prepare
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import CornerFigure, DonutFigure, NamedFigure, Pad, PolygonFigure
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


def aperture_sources(name="PDM_FLASH"):
    base = sources()
    zero = base.padstacks[0].drill.offset
    controls = (
        ("ROUNDED_RECTANGLE", CornerFigure(D("0.5"), ("UR",))),
        ("CHAMFERED_RECTANGLE", CornerFigure(D("0.6"), ("LL",))),
        ("DONUT", DonutFigure(D(3))),
        ("N_SIDED_POLY", PolygonFigure(10)),
    )
    recipes = tuple(
        replace(
            base.padstacks[0],
            id=EntityId("padstack:aperture-" + str(index)),
            name="APERTURE_" + str(index),
            pads=(
                replace(base.padstacks[0].pads[0], flash=name),
                Pad("TOP", "THERMAL", shape, D(8), D(8), zero, detail, name),
                Pad("BOTTOM", "THERMAL", "CIRCLE", D(8), D(8), zero, flash="EXTERNAL"),
            ),
        )
        for index, (shape, detail) in enumerate(controls)
    )
    return replace(base, padstacks=recipes)


class ApertureMasterRenameTests(unittest.TestCase):
    def test_flash_rename_updates_primitive_and_shape_apertures_without_external_rewrites(self):
        for spelling in ("PDM_FLASH", "pdm_flash", "PdM_FlAsH"):
            with self.subTest(spelling=spelling), temporary_directory() as root:
                value = aperture_sources(spelling)
                package = value.write(root / "source", root / "state")
                before = Sources.resolved(package)
                plan, validate = prepare(
                    package.root / "footprint.toml",
                    "pad-master",
                    "PDM_FLASH",
                    "RENAMED",
                    EMPTY_RESOLVER,
                )
                plan.apply(root / "state", validate)
                actual = Sources.resolved(read(package.root / "footprint.toml"))
                for old, new in zip(before.padstacks, actual.padstacks, strict=True):
                    self.assertEqual(
                        new.pads,
                        tuple(
                            replace(pad, flash="RENAMED") if pad.flash == spelling else pad
                            for pad in old.pads
                        ),
                    )
                self.assertEqual(actual.masters[0], before.masters[0])
                self.assertEqual(actual.masters[1].name, "RENAMED")

    def test_redundant_flash_figure_aperture_tracks_its_master(self):
        base = sources()
        recipe = base.padstacks[0]
        pad = next(
            pad
            for pad in recipe.pads
            if isinstance(pad.detail, NamedFigure) and pad.shape == "FLASH"
        )
        value = replace(base, padstacks=(replace(recipe, pads=(replace(pad, flash="PDM_FLASH"),)),))
        with temporary_directory() as root:
            package = value.write(root / "source", root / "state")
            plan, validate = prepare(
                package.root / "footprint.toml",
                "pad-master",
                "PDM_FLASH",
                "RENAMED",
                EMPTY_RESOLVER,
            )
            plan.apply(root / "state", validate)
            actual = Sources.resolved(read(package.root / "footprint.toml"))
            selected = actual.padstacks[0].pads[0]
            self.assertEqual(selected.detail, NamedFigure("RENAMED"))
            self.assertEqual(selected.flash, "RENAMED")

    def test_shape_master_rename_does_not_rebind_an_independent_flash_aperture(self):
        value = aperture_sources()
        with temporary_directory() as root:
            package = value.write(root / "source", root / "state")
            before = Sources.resolved(package)
            plan, validate = prepare(
                package.root / "footprint.toml",
                "pad-master",
                "PDM_SHAPE",
                "RENAMED",
                EMPTY_RESOLVER,
            )
            plan.apply(root / "state", validate)
            actual = Sources.resolved(read(package.root / "footprint.toml"))
            self.assertEqual(
                tuple(pad.flash for recipe in actual.padstacks for pad in recipe.pads),
                tuple(pad.flash for recipe in before.padstacks for pad in recipe.pads),
            )

    def test_renamed_primitive_apertures_relocate_and_reach_source_fixed_points(self):
        with temporary_directory() as root:
            package = aperture_sources().write(root / "source", root / "state")
            plan, validate = prepare(
                package.root / "footprint.toml",
                "pad-master",
                "PDM_FLASH",
                "RENAMED",
                EMPTY_RESOLVER,
            )
            plan.apply(root / "state", validate)
            shutil.move(package.root, root / "relocated")
            actual = Sources.resolved(read(root / "relocated/footprint.toml"))
            self.assertTrue(
                all(
                    p.flash in ("RENAMED", "EXTERNAL")
                    for recipe in actual.padstacks
                    for p in recipe.pads
                )
            )
            first = actual.write(root / "first", root / "state")
            second = Sources.resolved(read(first.root)).write(root / "second", root / "state")

            def files(directory):
                return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*.toml")}

            self.assertEqual(files(first.root), files(second.root))
