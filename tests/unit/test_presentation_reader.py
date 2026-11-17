"""Public native oracles check live ownership, edits, precision and completeness."""

import sys
import unittest
from collections import Counter
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import PadstackRef, Pin, PinText
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import Text
from plaineda.native.allegro import contact_reader, presentation_reader
from plaineda.native.allegro.observation import Fields, Foreign, read
from plaineda.native.allegro.text import plan as text_plan


class PresentationReaderTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.artifact = EntityId("footprint:presentation-oracle")

    def decode(self, observation):
        recipes = contact_reader.read(observation, self.units, self.artifact)
        return presentation_reader.read(observation, self.units, self.artifact, recipes)

    def test_pin_targets_match_by_public_semantics_and_refuse_differing_duplicate_owners(self):
        def pin(identity, index):
            return Pin(
                EntityId(identity),
                index,
                "NUMBERED",
                "1",
                "",
                PadstackRef("PTH"),
                Point(D(0), D(0)),
                D(0),
                False,
                PinText(1, Point(D(0), D(0)), D(0), False, "CENTER"),
            )

        expected = (pin("pin:first", 0), pin("pin:second", 1))
        native = presentation_reader.Presentation(
            (pin("pin:native-a", 0), pin("pin:native-b", 1)),
            (),
            (),
            ((EntityId("pin:native-a"), "native-a"), (EntityId("pin:native-b"), "native-b")),
        )

        matched = presentation_reader.match_pin_owners(expected, native)

        self.assertEqual(
            {identity.value: locator for identity, locator in matched},
            {"pin:first": "native-a", "pin:second": "native-b"},
        )
        with self.assertRaisesRegex(PlainEDAError, "different external owners"):
            presentation_reader.match_pin_owners(
                expected, native, {"pin:first": "first-owner", "pin:second": "second-owner"}
            )

    def test_pin_owner_matching_normalizes_native_name_case_and_equivalent_angles(self):
        authored = Pin(
            EntityId("pin:authored"),
            0,
            "NUMBERED",
            "1",
            "",
            PadstackRef("SMD_1_0x1_2"),
            Point(D(0), D(0)),
            D(-90),
            False,
            PinText(21, Point(D(0), D(1)), D(-270), True, "LEFT"),
        )
        observed = replace(
            authored,
            id=EntityId("pin:native"),
            index=None,
            padstack=PadstackRef("SMD_1_0X1_2"),
            rotation=D(270),
            presentation=replace(authored.presentation, rotation=D(90)),
        )
        native = presentation_reader.Presentation(
            (observed,), (), (), ((observed.id, "dbid:pin"),)
        )

        self.assertEqual(
            presentation_reader.match_pin_owners((authored,), native),
            ((authored.id, "dbid:pin"),),
        )
        with self.assertRaisesRegex(PlainEDAError, "Physical pin semantics differ"):
            presentation_reader.match_pin_owners(
                (authored,), replace(native, pins=(replace(observed, rotation=D(269)),))
            )

    def test_text_targets_match_by_public_semantics_and_emit_no_private_id(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(0))

        def text(identity, index):
            return Text(
                EntityId(identity),
                index,
                "Label",
                Point(D(0), D(0)),
                D(0),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                block.id,
                "LEFT",
                "utf-8",
                1,
            )

        expected = (text("text:first", 0), text("text:second", 1))
        native = presentation_reader.Presentation(
            (),
            (text("text:native-a", 0), text("text:native-b", 1)),
            (block,),
            (
                (EntityId("text:native-a"), "native-a"),
                (EntityId("text:native-b"), "native-b"),
            ),
        )

        matched = presentation_reader.match_text_owners(expected, native, (block,))
        self.assertEqual(len(matched), 2)
        with self.assertRaisesRegex(PlainEDAError, "different external assignments"):
            presentation_reader.match_text_owners(
                expected,
                native,
                (block,),
                {"text:first": "first-owner", "text:second": "second-owner"},
            )

        program = "\n".join(
            text_plan((expected[0],), (block,), self.units, frozenset({"text:first"}))
        )
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn('(setarray pedaEntities "text:first" pedaObject)', program)

    def test_text_owner_matching_uses_block_numbers_and_normalized_rotation(self):
        source_block = TextBlock(
            EntityId("textblock:notes"), 20, D(1), D(2), D("0.1"), D("0.2"), D(3)
        )
        native_block = replace(source_block, id=EntityId("text-block:21"))

        def text(identity, index, value, rotation, owner, x):
            return Text(
                EntityId(identity),
                index,
                value,
                Point(D(x), D(0)),
                D(rotation),
                False,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                owner,
            )

        expected = (
            text("text:authored-a", 0, "A", -90, source_block.id, 0),
            text("text:authored-b", 1, "B", 0, source_block.id, 1),
        )
        observed = (
            replace(
                text("text:native-b", 0, "B", 0, native_block.id, 1), block_number=21
            ),
            replace(
                text("text:native-a", 1, "A", 270, native_block.id, 0), block_number=21
            ),
        )
        native = presentation_reader.Presentation(
            (),
            observed,
            (native_block,),
            (
                (observed[0].id, "dbid:text-b"),
                (observed[1].id, "dbid:text-a"),
            ),
        )

        matched = presentation_reader.match_text_owners(expected, native, (source_block,))
        self.assertEqual(len(matched), 2)
        with self.assertRaisesRegex(PlainEDAError, "Standalone text semantics differ"):
            presentation_reader.match_text_owners(
                expected,
                replace(native, texts=(replace(observed[0], rotation=D(1)), observed[1])),
                (source_block,),
            )

    def test_physical_contacts_preserve_number_ownership_without_synthetic_order(self):
        observation = read(ROOT / "tests/fixtures/native/pin-presentation.sexp")
        live = self.decode(observation)
        self.assertEqual(
            {pin.id.value: pin.number for pin in live.pins},
            {
                "pin:runtime:native:pin-54": "",
                "pin:number:1": "1",
                "pin:number:2": "2",
                "pin:number:3": "3",
            },
        )
        self.assertTrue(all(pin.index is None for pin in live.pins))
        recipe_names = {recipe.name for recipe in contact_reader.read(
            observation, self.units, self.artifact
        ).padstacks}
        self.assertTrue(all(pin.padstack.value in recipe_names for pin in live.pins))
        self.assertFalse(any(pin.padstack.value.startswith("padstack:") for pin in live.pins))
        first_numbered = next(pin for pin in live.pins if pin.number == "1")
        self.assertEqual(first_numbered.rotation, D(270))
        self.assertTrue(first_numbered.presentation.mirrored)
        self.assertEqual(first_numbered.presentation.block, 21)
        self.assertEqual(first_numbered.presentation.offset.y, D(1))
        self.assertEqual(live.texts, ())
        roundtrip = Pin.read_all(
            Table(
                (
                    ("pins", tuple(pin.document() for pin in live.pins)),
                    ("schema", "plaineda/footprint-pins/1"),
                )
            )
        )
        self.assertEqual(
            tuple(pin.document() for pin in roundtrip),
            tuple(pin.document() for pin in live.pins),
        )

    def test_standalone_text_and_unused_blocks_have_readable_shared_sources(self):
        observation = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        live = self.decode(observation)
        self.assertEqual(
            Counter(item.value for item in live.texts),
            Counter(['Value "A"', "Path \\ library", "PlainEDA 2D"]),
        )
        justify = {item.value: item.justify for item in live.texts}
        self.assertEqual(
            justify,
            {'Value "A"': "LEFT", "Path \\ library": "CENTER", "PlainEDA 2D": "RIGHT"},
        )
        self.assertEqual(live.pins, ())
        self.assertEqual(len(live.blocks), 21)
        self.assertEqual(live.blocks[-1].id.value, "textblock:notes")
        text_roundtrip = Text.read_all(
            Table(
                (
                    ("schema", "plaineda/footprint-text/1"),
                    ("texts", tuple(item.document() for item in live.texts)),
                )
            )
        )
        self.assertEqual(
            tuple(item.document() for item in text_roundtrip),
            tuple(item.document() for item in live.texts),
        )
        block_roundtrip = TextBlock.read_all(
            Table(
                (
                    ("display", Table()),
                    ("schema", "plaineda/footprint-parameters/1"),
                    ("text_blocks", tuple(item.document() for item in live.blocks)),
                )
            )
        )
        self.assertEqual(
            tuple(item.document() for item in block_roundtrip),
            tuple(item.document() for item in live.blocks),
        )

    def test_selector_free_text_uses_observed_default_block_without_font_style(self):
        observation = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        native_text = next(
            item for item in observation.objects if item.attributes.get("objType") == "text"
        )
        attributes = dict(native_text.attributes.entries)
        attributes["textBlock"] = "1"
        attributes.pop("textStyle", None)
        changed = replace(
            native_text,
            attributes=Fields(tuple(sorted(attributes.items()))),
        )
        observation = replace(
            observation,
            objects=tuple(
                changed if item.locator == native_text.locator else item
                for item in observation.objects
            ),
        )

        live = self.decode(observation)
        selected = next(item for item in live.texts if item.value == 'Value "A"')

        self.assertEqual(selected.block_number, 1)
        self.assertIsNone(selected.font_style)
        self.assertEqual(selected.source_document().require("text_block"), 1)
        program = "\n".join(
            text_plan((selected,), live.blocks, self.units, styles=live.font_styles)
        )
        self.assertIn('?textBlock "1"', program)
        self.assertNotIn("?textStyle", program)

        false_style = replace(selected, block=None, block_number=None, font_style="UNOWNED")
        with self.assertRaises(PlainEDAError):
            text_plan((false_style,), live.blocks, self.units, styles=live.font_styles)

    def test_no_style_source_matches_text_reopened_with_default_block_one(self):
        block = TextBlock(EntityId("text-block:1"), 0, D(1), D(1), D("0.1"), D(0), D(0))
        source = Text(
            EntityId("text:source"),
            0,
            "No Style",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            None,
        )
        native = replace(
            source,
            id=EntityId("text:native"),
            block=block.id,
            block_number=1,
        )
        presentation = presentation_reader.Presentation(
            (), (native,), (block,), ((native.id, "native:text"),)
        )

        self.assertEqual(
            presentation_reader.match_text_owners((source,), presentation, (block,)),
            ((source.id, "native:text"),),
        )
        with self.assertRaisesRegex(PlainEDAError, "Standalone text semantics differ"):
            presentation_reader.match_text_owners(
                (source,),
                replace(presentation, texts=(replace(native, block_number=2),)),
                (block,),
            )

    def test_multiline_native_text_is_rejected_instead_of_silently_recombined(self):
        observation = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        native_text = next(
            item for item in observation.objects if item.attributes.get("objType") == "text"
        )
        fields = dict(native_text.attributes.entries)
        fields["text"] = "first line\nsecond line"
        changed = replace(
            native_text, attributes=Fields(tuple(sorted(fields.items())))
        )
        observation = replace(
            observation,
            objects=tuple(
                changed if item.locator == native_text.locator else item
                for item in observation.objects
            ),
        )
        with self.assertRaises(PlainEDAError) as failure:
            self.decode(observation)
        self.assertEqual(
            failure.exception.diagnostic.code, "NATIVE_TEXT_LINE_UNAVAILABLE"
        )

    def test_missing_private_block_catalog_uses_stable_native_number_keys(self):
        observation = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        observation = replace(
            observation,
            inventory=tuple(
                (key, value)
                for key, value in observation.inventory
                if key not in {"plaineda_state", "plaineda_state_parts"}
            ),
        )
        first = self.decode(observation)
        other_artifact = EntityId("footprint:another-presentation-oracle")
        second = presentation_reader.read(
            observation,
            self.units,
            other_artifact,
            contact_reader.read(observation, self.units, other_artifact),
        )

        expected = tuple(f"text-block:{number}" for number in range(1, 22))
        self.assertEqual(tuple(block.id.value for block in first.blocks), expected)
        self.assertEqual(tuple(block.id.value for block in second.blocks), expected)

    def test_live_text_edits_are_read_even_when_the_catalog_remains_unchanged(self):
        observation = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        first = next(
            item for item in observation.objects if item.attributes.get("objType") == "text"
        )
        changed = replace(
            first,
            attributes=Fields(
                tuple(
                    sorted(
                        (
                            dict(first.attributes.entries)
                            | {"text": "Edited note", "xy": (D(-3), D(2))}
                        ).items()
                    )
                )
            ),
        )
        edited = replace(
            observation,
            objects=tuple(changed if item == first else item for item in observation.objects),
        )
        live = self.decode(edited)
        edited_text = next(item for item in live.texts if item.value == "Edited note")
        self.assertEqual((edited_text.position.x, edited_text.position.y), (D(-3), D(2)))

    def test_unmodeled_relations_styles_and_unknown_fields_are_not_discarded(self):
        observation = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        first = next(
            item for item in observation.objects if item.attributes.get("objType") == "text"
        )
        for field, value in (
            ("textBlock", "TrueTypeStyle"),
            ("text", "one\ntwo"),
            ("futureControl", True),
            ("parentGroups", (Foreign("native:group"),)),
            ("mirrorType", "GEOMETRY"),
        ):
            changed = replace(
                first,
                attributes=Fields(
                    tuple(sorted((dict(first.attributes.entries) | {field: value}).items()))
                ),
            )
            edited = replace(
                observation,
                objects=tuple(changed if item == first else item for item in observation.objects),
            )
            with self.subTest(field=field), self.assertRaises(PlainEDAError):
                self.decode(edited)

    def test_unmodeled_standalone_text_parent_field_is_not_silently_dropped(self):
        observation = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        first = next(
            item for item in observation.objects if item.attributes.get("objType") == "text"
        )
        attached = replace(
            first,
            attributes=Fields(
                tuple(
                    sorted(
                        (
                            dict(first.attributes.entries)
                            | {"parent": Foreign(observation.root)}
                        ).items()
                    )
                )
            ),
        )
        edited = replace(
            observation,
            objects=tuple(attached if item == first else item for item in observation.objects),
        )

        with self.assertRaises(PlainEDAError) as caught:
            self.decode(edited)

        self.assertEqual(
            caught.exception.diagnostic.code,
            "NATIVE_PRESENTATION_RELATION_UNAVAILABLE",
        )

    def test_missing_attached_number_observation_cannot_pass(self):
        observation = read(ROOT / "tests/fixtures/native/pin-presentation.sexp")
        inventory = dict(observation.inventory)
        inventory["pin_text"] = inventory["pin_text"][:-1]
        with self.assertRaises(PlainEDAError):
            self.decode(replace(observation, inventory=tuple(inventory.items())))


if __name__ == "__main__":
    unittest.main()
