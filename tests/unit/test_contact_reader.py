"""Live recipe reading must preserve defaults and react to edits without cached data."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Padstack
from plaineda.native.allegro import contact_reader
from plaineda.native.allegro.contacts import decode_pad, related, selector_name
from plaineda.native.allegro.observation import Fields, Foreign, read


class RecipeReaderTests(unittest.TestCase):
    def setUp(self):
        self.observation = read(ROOT / "tests/fixtures/native/contacts.sexp")
        self.units = Units("mm", 4)
        self.artifact = EntityId("footprint:contacts-fixture")

    def decode(self, observation=None):
        return contact_reader.read(observation or self.observation, self.units, self.artifact)

    def test_public_oracle_has_small_readable_recipes_with_defaults_specials_and_flags(self):
        recipes = self.decode().padstacks
        self.assertEqual([len(recipe.pads) for recipe in recipes], [6, 5, 2, 13])
        self.assertEqual(
            recipes[0].id.value,
            "padstack:c1d88415378c2d5365305e648efb666dc69a835783ea26c51078a764821a7909",
        )
        self.assertEqual(
            (recipes[1].fixed, recipes[1].span_locked, recipes[1].plural_via), (True, True, True)
        )
        for recipe in recipes:
            self.assertEqual(
                Padstack.read(recipe.document()).document(compact=False),
                recipe.document(compact=False),
            )
            self.assertEqual(
                Padstack.read(recipe.document(compact=False)).document(compact=False),
                recipe.document(compact=False),
            )

    def test_live_edits_change_the_read_recipe_even_with_the_identity_frame_present(self):
        objects = []
        for item in self.observation.objects:
            fields = dict(item.attributes.entries)
            if (
                fields.get("objType") == "pad"
                and selector_name(fields["layer"]) == "L2_SIG"
                and fields["type"] == "REGULAR"
                and fields["bBox"]
                == (
                    (D("-0.69999999999999996"), D("-0.69999999999999996")),
                    (D("0.69999999999999996"), D("0.69999999999999996")),
                )
            ):
                fields["bBox"] = ((D("-0.75"), D("-0.75")), (D("0.75"), D("0.75")))
                item = replace(item, attributes=Fields(tuple(sorted(fields.items()))))
            objects.append(item)
        recipes = self.decode(replace(self.observation, objects=tuple(objects))).padstacks
        self.assertEqual(
            next(pad.width for pad in recipes[0].pads if pad.selector == "L2_SIG"), D("1.5")
        )

    def test_inactive_null_offsets_remain_explicit_and_live_edits_are_not_cached(self):
        stacks = related(
            self.observation.object(self.observation.root).attributes.get("padstacks"),
            self.observation,
        )
        null_pad = next(
            pad
            for stack in stacks
            for pad in related(stack.attributes.get("pads"), self.observation)
            if pad.attributes.get("figureName") == "NULL"
        )
        stack = next(
            stack
            for stack in stacks
            if null_pad in related(stack.attributes.get("pads"), self.observation)
        )
        handles = {pad.locator for pad in related(stack.attributes.get("pads"), self.observation)}
        for owner, queries in dict(self.observation.inventory)["pad_queries"]:
            if owner == Foreign(stack.locator):
                handles.update(
                    query[2].representation for query in queries if isinstance(query[2], Foreign)
                )
        copies = {
            item.locator
            for item in self.observation.objects
            if item.locator in handles
            and all(
                item.attributes.get(key) == null_pad.attributes.get(key)
                for key in ("layer", "type", "figureName")
            )
        }
        for offset in ((D("0.2"), D("-0.3")), (D("0.4"), D("-0.1"))):
            observation = replace(
                self.observation,
                objects=tuple(
                    replace(
                        item,
                        attributes=Fields(
                            tuple(
                                sorted((dict(item.attributes.entries) | {"offset": offset}).items())
                            )
                        ),
                    )
                    if item.locator in copies
                    else item
                    for item in self.observation.objects
                ),
            )
            decoded = self.decode(observation)
            explicit = [
                pad
                for recipe in decoded.padstacks
                for pad in recipe.pads
                if pad.shape == "NULL" and pad.offset == Point(*offset)
            ]
            self.assertEqual(len(explicit), 1)
            for recipe in decoded.padstacks:
                self.assertEqual(
                    Padstack.read(recipe.document()).document(compact=False),
                    recipe.document(compact=False),
                )

    def test_legacy_identity_is_stable_and_independent_of_ephemeral_handles(self):
        inventory = tuple(
            (name, value) for name, value in self.observation.inventory if name != "plaineda_state"
        )
        legacy = replace(self.observation, inventory=inventory)
        first = self.decode(legacy)
        handles = {
            item.locator: f"(dbid:renamed-{index})" for index, item in enumerate(legacy.objects)
        }

        def rename(value):
            if isinstance(value, Foreign):
                return Foreign(handles.get(value.representation, value.representation))
            if isinstance(value, tuple):
                return tuple(rename(item) for item in value)
            return value

        changed = replace(
            legacy,
            root=handles[legacy.root],
            objects=tuple(
                replace(
                    item,
                    locator=handles[item.locator],
                    attributes=Fields(
                        tuple((key, rename(value)) for key, value in item.attributes.entries)
                    ),
                    properties=rename(item.properties),
                )
                for item in legacy.objects
            ),
            parameters=tuple(
                (name, Fields(tuple((key, rename(value)) for key, value in fields.entries)))
                for name, fields in legacy.parameters
            ),
            selected=rename(legacy.selected),
            inventory=tuple((name, rename(value)) for name, value in legacy.inventory),
        )
        second = self.decode(changed)
        self.assertEqual(first.padstacks, second.padstacks)
        self.assertNotEqual(first.locators, second.locators)
        self.assertTrue(all(recipe.id.value.startswith("padstack:") for recipe in first.padstacks))

    def test_readonly_library_origin_is_classified_without_becoming_a_dependency(self):
        stack = next(
            item
            for item in self.observation.objects
            if item.attributes.get("objType") == "padstack"
        )
        native_fields = dict(stack.attributes.entries) | {
            "prop": Foreign("origin-property-pointer")
        }
        dictionary = ("name", "LIBRARY_PATH", "readOnly", True, "write", None, "dataType", "STRING")

        def observation(properties, definition=dictionary):
            changed = replace(
                stack,
                attributes=Fields(tuple(sorted(native_fields.items()))),
                properties=properties,
            )
            inventory = dict(self.observation.inventory) | {"property_definitions": (definition,)}
            return replace(
                self.observation,
                objects=tuple(
                    changed if item == stack else item for item in self.observation.objects
                ),
                inventory=tuple(inventory.items()),
            )

        value = (("LIBRARY_PATH", "C:/old-machine/library/old.pad"),)
        decoded = self.decode(observation(value))
        self.assertEqual(decoded.padstacks, self.decode().padstacks)
        identity = next(
            identity for identity, locator in decoded.locators if locator == stack.locator
        )
        self.assertEqual(decoded.administrative_properties, ((identity, "LIBRARY_PATH"),))
        for properties, definition in (
            ((), dictionary),
            (None, dictionary),
            ((("OWNER_DATA", "must be preserved"),), dictionary),
            (
                value,
                ("name", "LIBRARY_PATH", "readOnly", None, "write", True, "dataType", "STRING"),
            ),
        ):
            with (
                self.subTest(properties=properties, definition=definition),
                self.assertRaises(PlainEDAError),
            ):
                self.decode(observation(properties, definition))

    def test_unknown_fields_missing_queries_and_derived_recipes_cannot_be_discarded(self):
        stack = next(
            item
            for item in self.observation.objects
            if item.attributes.get("objType") == "padstack"
        )
        for field, value in (
            ("futureAuthoredControl", True),
            ("derived", "OTHER_STACK"),
            ("drillSize", "NC_TOOL"),
            ("spanLockCount", "1"),
        ):
            changed = replace(
                stack,
                attributes=Fields(
                    tuple(sorted((dict(stack.attributes.entries) | {field: value}).items()))
                ),
            )
            mutated = replace(
                self.observation,
                objects=tuple(
                    changed if item == stack else item for item in self.observation.objects
                ),
            )
            with self.subTest(field=field), self.assertRaises(PlainEDAError):
                self.decode(mutated)
        inventory = dict(self.observation.inventory)
        query = inventory["pad_queries"][0]
        inventory["pad_queries"] = ((query[0], query[1][:-1]), *inventory["pad_queries"][1:])
        with self.assertRaises(PlainEDAError):
            self.decode(replace(self.observation, inventory=tuple(inventory.items())))

    def test_native_thermal_flash_reference_survives_canonical_pad_decoding(self):
        native = next(
            item
            for item in self.observation.objects
            if item.attributes.get("objType") == "pad"
            and item.attributes.get("type") == "THERMAL"
            and item.attributes.get("figureName") == "CIRCLE"
        )
        values = dict(native.attributes.entries)
        values["flash"] = "TR30_20"
        decoded = decode_pad(
            replace(native, attributes=Fields(tuple(sorted(values.items())))), self.units
        )
        self.assertEqual(decoded.flash, "TR30_20")
        recipe = self.decode().padstacks[0]
        self.assertEqual(
            Padstack.read(
                replace(recipe, pads=(decoded,)).document()
            ).pads[0].flash,
            "TR30_20",
        )


if __name__ == "__main__":
    unittest.main()
