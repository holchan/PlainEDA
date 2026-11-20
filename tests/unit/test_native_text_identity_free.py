"""Standalone text comparison preserves occurrences without native identities."""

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
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import Text
from plaineda.native.allegro.observation import Fields, Foreign, read
from plaineda.native.allegro.skill import ByteString
from plaineda.native.allegro.text import plan as text_plan
from plaineda.native.allegro.text import verify


class NativeTextIdentityFreeTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.observed = read(ROOT / "tests/fixtures/native/text-presentation.sexp")
        self.block = TextBlock(EntityId("block:notes"), 20, D(1), D(2), D("0.1"), D("0.2"), D(3))
        self.first = Text(
            EntityId("source:first"),
            0,
            'Value "A"',
            Point(D(-4), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            self.block.id,
            "LEFT",
        )
        self.expected = (self.first, replace(self.first, id=EntityId("source:second"), index=1))

    def observation(self, count, *, changed=None, repeated=False):
        root = self.observed.object(self.observed.root)
        first = self.observed.object("native:text-0")
        items = [
            replace(first, locator=f"reopened:text-{index}", properties=None)
            for index in range(count)
        ]
        if changed is not None and items:
            fields = dict(items[-1].attributes.entries)
            fields.update(changed)
            items[-1] = replace(items[-1], attributes=Fields(tuple(sorted(fields.items()))))
        references = tuple(Foreign(item.locator) for item in reversed(items))
        if repeated and items:
            references = (Foreign(items[0].locator),) * 2
        fields = dict(root.attributes.entries)
        fields["text"] = references or None
        new_root = replace(root, attributes=Fields(tuple(sorted(fields.items()))))
        return replace(self.observed, objects=(new_root, *items))

    def test_two_identical_texts_match_without_ids_and_keep_multiplicity(self):
        verify(self.expected, (self.block,), self.units, self.observation(2))
        for count in (1, 3):
            with self.subTest(count=count), self.assertRaises(PlainEDAError) as failure:
                verify(self.expected, (self.block,), self.units, self.observation(count))
            self.assertEqual(failure.exception.diagnostic.code, "NATIVE_TEXT_SET_MISMATCH")

    def test_ten_identical_texts_are_not_nine(self):
        expected = tuple(
            replace(self.first, id=EntityId(f"source:{index}"), index=index) for index in range(10)
        )
        verify(expected, (self.block,), self.units, self.observation(10))
        with self.assertRaises(PlainEDAError) as failure:
            verify(expected, (self.block,), self.units, self.observation(9))
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_TEXT_SET_MISMATCH")

    def test_repeated_handle_cannot_forge_two_native_occurrences(self):
        with self.assertRaises(PlainEDAError) as failure:
            verify(self.expected, (self.block,), self.units, self.observation(1, repeated=True))
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_TEXT_SET_MISMATCH")

    def test_changed_content_block_transform_and_layer_fail(self):
        for changed in (
            {"text": "Different"},
            {"textBlock": "20"},
            {"rotation": D(90)},
            {"xy": (D(0), D(0))},
            {"layer": "ETCH/TOP"},
            {"justify": "RIGHT"},
            {"isMirrored": True},
            {"mirrorType": "GEOMETRY"},
        ):
            with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                verify(
                    self.expected, (self.block,), self.units, self.observation(2, changed=changed)
                )

    def test_multiline_text_is_rejected_before_native_materialization(self):
        authored = replace(self.first, value="line one\nline two")
        with self.assertRaises(PlainEDAError) as failure:
            text_plan((authored,), (self.block,), self.units)
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_TEXT_LINE_UNAVAILABLE")

    def test_no_style_source_omits_selectors_and_matches_native_default_block_one(self):
        authored = replace(self.first, block=None, block_number=None)
        program = "\n".join(text_plan((authored,), (self.block,), self.units))
        self.assertIn("make_axlTextOrientation ?rotation", program)
        self.assertNotIn("?textBlock", program)
        self.assertNotIn("?textStyle", program)

        verify(
            (authored,),
            (self.block,),
            self.units,
            self.observation(1, changed={"textBlock": "1", "textStyle": None}),
        )
        with self.assertRaises(PlainEDAError):
            verify(
                (authored,),
                (self.block,),
                self.units,
                self.observation(1, changed={"textBlock": "2", "textStyle": None}),
            )

    def test_legacy_owner_mapping_rejects_swapped_text_presentations(self):
        second = replace(self.expected[1], value="Different")
        expected = (self.first, second)
        observed = self.observation(2, changed={"text": "Different"})
        first_native = observed.object("reopened:text-0")
        second_native = observed.object("reopened:text-1")

        verify(expected, (self.block,), self.units, observed)
        verify(
            expected,
            (self.block,),
            self.units,
            observed,
            {
                self.first.id.value: first_native,
                second.id.value: second_native,
            },
        )
        with self.assertRaises(PlainEDAError):
            verify(
                expected,
                (self.block,),
                self.units,
                observed,
                {
                    self.first.id.value: second_native,
                    second.id.value: first_native,
                },
            )

    def test_non_utf8_text_compares_exact_octets(self):
        expected = replace(self.first, value=r"Label\xAD", encoding="escaped-bytes")
        verify(
            (expected,),
            (self.block,),
            self.units,
            self.observation(1, changed={"text": ByteString(b"Label\xad")}),
        )
        with self.assertRaises(PlainEDAError):
            verify(
                (expected,),
                (self.block,),
                self.units,
                self.observation(1, changed={"text": ByteString(b"Label\xae")}),
            )


if __name__ == "__main__":
    unittest.main()
