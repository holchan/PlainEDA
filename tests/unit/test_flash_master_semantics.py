"""FLASH master repetition is distinct from independent aperture state."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import NamedFigure, Padstack
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import contact_reader
from plaineda.native.allegro.contacts import decode_pad, plan, related, verify_recipes
from plaineda.native.allegro.observation import Fields, read
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class FlashMasterSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.sources = sources()
        self.units = Units("mm", 4)
        self.observed = read(ROOT / "tests/fixtures/native/contacts.sexp")
        stack = related(
            self.observed.object(self.observed.root).attributes.get("padstacks"), self.observed
        )[0]
        self.native = related(stack.attributes.get("pads"), self.observed)[0]

    def pad(self, **changes):
        fields = dict(self.native.attributes.entries)
        fields.update(
            figureName="FLASH",
            name="PDM_FLASH",
            flash="PDM_FLASH",
            bBox=((D(0), D(0)), (D(6), D(6))),
        )
        fields.update(changes)
        return replace(self.native, attributes=Fields(tuple(sorted(fields.items()))))

    def test_flash_master_repetition_has_one_canonical_owner(self):
        for flash in (None, "", "PDM_FLASH", "pdm_flash"):
            with self.subTest(flash=flash):
                pad = decode_pad(self.pad(flash=flash), self.units, self.sources.masters)
                self.assertEqual(pad.detail, NamedFigure("PDM_FLASH"))
                self.assertIsNone(pad.flash)
                self.assertIsNone(pad.document().get("flash"))
                self.assertEqual((pad.width, pad.height), (D(6), D(6)))
        fields = dict(self.pad().attributes.entries)
        del fields["flash"]
        self.assertIsNone(
            decode_pad(
                replace(self.pad(), attributes=Fields(tuple(sorted(fields.items())))),
                self.units,
                self.sources.masters,
            ).flash
        )

    def test_conflicts_and_missing_or_wrong_role_masters_are_refused(self):
        for pad, code in (
            (self.pad(flash="OTHER"), "NATIVE_PAD_FLASH_REFERENCE_MISMATCH"),
            (self.pad(name="MISSING"), "NATIVE_PAD_MASTER_MISSING"),
            (self.pad(name="PDM_SHAPE"), "NATIVE_PAD_MASTER_MISSING"),
            (self.pad(flash=7), "INVALID_NATIVE_PAD"),
        ):
            with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                decode_pad(pad, self.units, self.sources.masters)
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_scalar_and_shape_apertures_remain_independent(self):
        for shape, name in (("CIRCLE", ""), ("SHAPE", "PDM_SHAPE")):
            for flash in ("TR30_20", "PDM_FLASH"):
                with self.subTest(shape=shape, flash=flash):
                    pad = decode_pad(
                        self.pad(figureName=shape, name=name, flash=flash),
                        self.units,
                        self.sources.masters,
                    )
                    self.assertEqual(pad.flash, flash)
                    self.assertEqual(type(pad).read(pad.document()), pad)

    def test_build_preserves_master_and_rejects_explicit_conflict(self):
        recipe = self.sources.padstacks[0]
        for flash in (None, "PDM_FLASH", "pdm_flash"):
            changed = replace(recipe, pads=(recipe.pads[0], replace(recipe.pads[1], flash=flash)))
            program = "\n".join(plan((changed,), (), self.units, masters=self.sources.masters))
            self.assertIn('?figure \'FLASH ?flash "PDM_FLASH"', program)
        changed = replace(recipe, pads=(recipe.pads[0], replace(recipe.pads[1], flash="OTHER")))
        with self.assertRaises(PlainEDAError) as caught:
            plan((changed,), (), self.units, masters=self.sources.masters)
        self.assertEqual(caught.exception.diagnostic.code, "PAD_FLASH_REFERENCE_CONFLICT")

    @patch("plaineda.native.allegro.pad_outline.verify", return_value=())
    def test_live_recipe_extraction_alias_and_source_only_relocated_fixed_point(self, _outline):
        original = contact_reader.read(self.observed, self.units, EntityId("footprint:flash"))
        key = tuple(self.native.attributes.get(field) for field in ("parent", "layer", "type"))
        objects = tuple(
            replace(self.pad(), locator=item.locator)
            if dict(item.attributes.entries).get("objType") == "pad"
            and tuple(item.attributes.get(field) for field in ("parent", "layer", "type")) == key
            else item
            for item in self.observed.objects
        )
        observed = replace(self.observed, objects=objects)
        decoded = contact_reader.read(
            observed, self.units, EntityId("footprint:flash"), masters=self.sources.masters
        )
        self.assertTrue(
            any(alias.rule == "flash-figure-master-aperture" for alias in decoded.aliases)
        )
        self.assertEqual(len(decoded.padstacks), len(original.padstacks))
        verify_recipes(decoded.padstacks, self.units, observed, self.sources.masters)
        for flash in (None, "PDM_FLASH", "pdm_flash"):
            recipes = tuple(
                replace(
                    recipe,
                    pads=tuple(
                        replace(pad, flash=flash) if pad.shape == "FLASH" else pad
                        for pad in recipe.pads
                    ),
                )
                for recipe in decoded.padstacks
            )
            verify_recipes(recipes, self.units, observed, self.sources.masters)
        for change in ({"flash": "OTHER"}, {"width": D(7)}, {"height": D(7)}):
            recipes = tuple(
                replace(
                    recipe,
                    pads=tuple(
                        replace(pad, **change) if pad.shape == "FLASH" else pad
                        for pad in recipe.pads
                    ),
                )
                for recipe in decoded.padstacks
            )
            with self.subTest(change=change), self.assertRaises(PlainEDAError):
                verify_recipes(recipes, self.units, observed, self.sources.masters)
        self.assertEqual(original.padstacks[1:], decoded.padstacks[1:])
        recipe = self.sources.padstacks[0]
        authored = replace(
            self.sources,
            padstacks=(
                replace(
                    recipe,
                    pads=(
                        recipe.pads[0],
                        replace(
                            decode_pad(self.pad(), self.units, self.sources.masters),
                            selector="FILMMASKBOTTOM",
                            category="MASK",
                        ),
                    ),
                ),
            ),
        )
        with temporary_directory() as root:
            first = authored.write(root / "first", root / "state1")
            second = Sources.resolved(first).write(root / "relocated", root / "state2")
            self.assertEqual(first.semantic_digest, second.semantic_digest)
            self.assertTrue(all(path.suffix == ".toml" for path, _ in second.inputs))
            self.assertEqual(
                tuple(Padstack.read(item.document) for item in second.padstacks),
                Sources.resolved(first).padstacks,
            )

    def test_scalar_thermal_aperture_changes_are_not_normalized_away(self):
        original = contact_reader.read(self.observed, self.units, EntityId("footprint:flash"))
        recipe = original.padstacks[0]
        changed = replace(
            recipe,
            pads=tuple(
                replace(pad, flash="TR30_20") if pad.category == "THERMAL" else pad
                for pad in recipe.pads
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            verify_recipes((changed, *original.padstacks[1:]), self.units, self.observed)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CONTACT_MISMATCH")


if __name__ == "__main__":
    unittest.main()
